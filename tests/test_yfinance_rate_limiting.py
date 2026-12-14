from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

import fundamentals_yfinance_ingest
from src.data.yfinance_client import (
    YFinanceRateLimiter,
    fetch_yfinance_prices,
    run_with_yfinance_rate_limit,
)
from src.tools.api import search_line_items


def test_rate_limiter_enforces_spacing_between_requests():
    """Sequential calls through YFinanceRateLimiter sleep to maintain min_interval."""
    limiter = YFinanceRateLimiter(min_interval=0.5, jitter=0.0)
    monotonic_times = iter([100.0, 100.1, 100.55])

    with patch("src.data.yfinance_client.time.monotonic", side_effect=monotonic_times), patch(
        "src.data.yfinance_client.time.sleep"
    ) as mock_sleep:
        limiter.wait()
        limiter.wait()
        limiter.wait()

    assert mock_sleep.call_count == 2
    assert round(mock_sleep.call_args_list[0].args[0], 2) == 0.40
    assert round(mock_sleep.call_args_list[1].args[0], 2) == 0.45


def test_run_with_yfinance_rate_limit_retries_on_rate_limit_error():
    """Rate-limit errors trigger backoff and retry until the call succeeds."""
    limiter = YFinanceRateLimiter(min_interval=0.2, jitter=0.0)
    attempts = {"count": 0}

    def flaky_call():
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise Exception("Too Many Requests. Rate limited. Try after a while.")
        return {"marketCap": 1_000_000_000}

    with patch("src.data.yfinance_client.time.sleep") as mock_sleep:
        result = run_with_yfinance_rate_limit(
            flaky_call,
            rate_limiter=limiter,
            max_retries=3,
            backoff_base=5.0,
        )

    assert result == {"marketCap": 1_000_000_000}
    assert attempts["count"] == 3
    sleep_durations = [c.args[0] for c in mock_sleep.call_args_list]
    assert 5.0 in sleep_durations
    assert 10.0 in sleep_durations


def test_fetch_yfinance_prices_uses_rate_limiter(monkeypatch):
    """fetch_yfinance_prices routes calls through the provided rate limiter."""
    limiter = YFinanceRateLimiter(min_interval=0.25, jitter=0.0)
    waited = []
    monkeypatch.setattr(limiter, "wait", lambda min_interval=None: waited.append(min_interval))

    sample_df = pd.DataFrame(
        {
            "Open": [100.0],
            "High": [105.0],
            "Low": [99.0],
            "Close": [104.0],
            "Volume": [1000],
        },
        index=pd.to_datetime(["2026-12-11"]),
    )
    sample_df.index.name = "Date"

    monkeypatch.setattr(
        "src.data.yfinance_client.yf.Ticker",
        lambda symbol: SimpleNamespace(history=lambda **kwargs: sample_df),
    )

    df = fetch_yfinance_prices(
        "TCS.NS",
        "2026-12-10",
        "2026-12-12",
        rate_limiter=limiter,
        request_delay=0.25,
    )
    assert len(df) == 1
    assert waited == [0.25]


def test_fetch_single_fundamental_retries_rate_limit(monkeypatch):
    """fetch_single_fundamental recovers from transient Yahoo rate-limit exceptions."""
    limiter = YFinanceRateLimiter(min_interval=0.0, jitter=0.0)
    calls = {"count": 0}

    class FlakyTicker:
        @property
        def info(self):
            calls["count"] += 1
            if calls["count"] == 1:
                raise Exception("Too Many Requests. Rate limited. Try after a while.")
            return {"marketCap": 2_000_000_000, "trailingPE": 20.0}

    monkeypatch.setattr(fundamentals_yfinance_ingest.yf, "Ticker", lambda symbol: FlakyTicker())

    with patch("src.data.yfinance_client.time.sleep"):
        result = fundamentals_yfinance_ingest.fetch_single_fundamental(
            "EMBASSY.NS",
            rate_limiter=limiter,
            request_delay=0.0,
        )

    assert result is not None
    assert calls["count"] == 2
    assert result["metrics"]["market_cap"] == 200.0
    assert result["metrics"]["pe_ratio"] == 20.0


def test_search_line_items_handles_missing_statement_column(monkeypatch):
    """search_line_items does not raise KeyError when cashflow has an older date than financials."""
    cols_4yr = pd.to_datetime(["2025-03-31", "2024-03-31", "2023-03-31", "2022-03-31"])
    cols_3yr = pd.to_datetime(["2025-03-31", "2024-03-31", "2023-03-31"])

    cashflow = pd.DataFrame(
        [[100.0, 90.0, 80.0, 70.0]],
        index=["Free Cash Flow"],
        columns=cols_4yr,
    )
    financials = pd.DataFrame(
        [[500.0, 450.0, 400.0], [1000.0, 900.0, 800.0]],
        index=["Net Income", "Total Revenue"],
        columns=cols_3yr,
    )
    balance_sheet = pd.DataFrame(
        [[300.0, 280.0, 260.0], [100.0, 90.0, 80.0], [1e6, 1e6, 1e6]],
        index=["Current Assets", "Current Liabilities", "Ordinary Shares Number"],
        columns=cols_3yr,
    )

    monkeypatch.delenv("FINANCIAL_DATASETS_API_KEY", raising=False)
    monkeypatch.setattr(
        "src.tools.api.yf.Ticker",
        lambda symbol: SimpleNamespace(
            cashflow=cashflow,
            financials=financials,
            balance_sheet=balance_sheet,
            info={"sharesOutstanding": 1e6},
        ),
    )

    with patch("src.tools.api.run_with_yfinance_rate_limit", side_effect=lambda fn, **kw: fn()):
        items = search_line_items("ASIANPAINT.NS", ["free_cash_flow", "net_income"], "2026-12-13", limit=4)

    assert len(items) == 4
    assert items[3].report_period == "2022-03-31"
    assert items[3].free_cash_flow == 70.0
    assert items[3].net_income == 0.0
