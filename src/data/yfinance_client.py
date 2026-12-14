import datetime
import random
import sys
import threading
import time
from typing import Callable, TypeVar

import pandas as pd
import yfinance as yf

DEFAULT_YFINANCE_REQUEST_DELAY = 0.25
DEFAULT_YFINANCE_JITTER = 0.05
DEFAULT_YFINANCE_MAX_RETRIES = 3
DEFAULT_YFINANCE_BACKOFF_BASE = 15.0

T = TypeVar("T")


class YFinanceRateLimiter:
    """Thread-safe pacing gate enforcing a minimum delay between yfinance requests."""

    def __init__(
        self,
        min_interval: float = DEFAULT_YFINANCE_REQUEST_DELAY,
        jitter: float = DEFAULT_YFINANCE_JITTER,
    ):
        self.min_interval = max(0.0, float(min_interval))
        self.jitter = max(0.0, float(jitter))
        self._lock = threading.Lock()
        self._next_allowed_time = 0.0

    def wait(self, min_interval: float | None = None) -> None:
        """Sleep until the next global request slot is available."""
        interval = self.min_interval if min_interval is None else max(0.0, float(min_interval))
        if interval <= 0:
            return

        with self._lock:
            now = time.monotonic()
            sleep_for = max(0.0, self._next_allowed_time - now)
            jitter_offset = random.uniform(0.0, self.jitter) if self.jitter > 0 else 0.0
            self._next_allowed_time = max(now, self._next_allowed_time) + interval + jitter_offset

        if sleep_for > 0:
            time.sleep(sleep_for)

    def penalize(self, cooldown: float) -> None:
        """Push back the next allowed request slot across all threads after a 429."""
        if cooldown <= 0:
            return
        with self._lock:
            target = time.monotonic() + cooldown
            if target > self._next_allowed_time:
                self._next_allowed_time = target


_default_rate_limiter = YFinanceRateLimiter()


def is_rate_limit_error(exc: Exception) -> bool:
    """Return True if an exception indicates Yahoo Finance rate limiting."""
    if type(exc).__name__ == "YFRateLimitError":
        return True
    msg = str(exc).lower()
    return "too many requests" in msg or "rate limit" in msg or "429" in msg


def run_with_yfinance_rate_limit(
    fn: Callable[[], T],
    *,
    rate_limiter: YFinanceRateLimiter | None = None,
    request_delay: float | None = None,
    max_retries: int = DEFAULT_YFINANCE_MAX_RETRIES,
    backoff_base: float = DEFAULT_YFINANCE_BACKOFF_BASE,
) -> T:
    """Execute a yfinance call with global pacing and exponential backoff on rate limits."""
    limiter = rate_limiter or _default_rate_limiter
    for attempt in range(max_retries + 1):
        limiter.wait(min_interval=request_delay)
        try:
            return fn()
        except Exception as exc:
            if not is_rate_limit_error(exc) or attempt >= max_retries:
                raise
            backoff = backoff_base * (2 ** attempt)
            limiter.penalize(backoff)
            print(
                f"yfinance rate limited ({exc}). Backing off {backoff:.1f}s "
                f"(retry {attempt + 1}/{max_retries})...",
                file=sys.stderr,
            )
            time.sleep(backoff)


def clean_ticker(ticker: str) -> str:
    """Ensure the ticker has the correct .NS suffix for Indian markets."""
    t = ticker.strip().upper()
    if not t.endswith(".NS") and not t.endswith(".BO"):
        # Default to National Stock Exchange (.NS)
        return f"{t}.NS"
    return t

def fetch_yfinance_prices(
    ticker: str,
    start_date: str,
    end_date: str,
    rate_limiter: YFinanceRateLimiter | None = None,
    request_delay: float | None = None,
    max_retries: int = DEFAULT_YFINANCE_MAX_RETRIES,
) -> pd.DataFrame:
    """
    Fetch historical daily OHLCV prices from Yahoo Finance for a given Indian ticker.
    Returns a DataFrame with columns: ['open', 'high', 'low', 'close', 'volume', 'time']
    indexed by Date.
    """
    formatted_ticker = clean_ticker(ticker)
    
    # yfinance date parameters: YYYY-MM-DD
    # Add one day to end_date because yfinance history is exclusive of end date
    end_dt = datetime.datetime.strptime(end_date, "%Y-%m-%d")
    adjusted_end_date = (end_dt + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    
    def _fetch_history() -> pd.DataFrame:
        ticker_obj = yf.Ticker(formatted_ticker)
        return ticker_obj.history(start=start_date, end=adjusted_end_date, interval="1d")

    df = run_with_yfinance_rate_limit(
        _fetch_history,
        rate_limiter=rate_limiter,
        request_delay=request_delay,
        max_retries=max_retries,
    )
    
    if df.empty:
        return pd.DataFrame()
        
    # Reset index to clean up and map column names
    df = df.reset_index()
    df["Date"] = pd.to_datetime(df["Date"]).dt.tz_localize(None)
    df["time"] = df["Date"].dt.strftime("%Y-%m-%d")
    
    df = df.rename(columns={
        "Open": "open",
        "High": "high",
        "Low": "low",
        "Close": "close",
        "Volume": "volume"
    })
    
    # Select only required columns
    df = df[["Date", "open", "high", "low", "close", "volume", "time"]].set_index("Date")
    return df
