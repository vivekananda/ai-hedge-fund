from datetime import datetime, timedelta
import math
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import fundamentals_yfinance_ingest
from app.backend.routes.stocks import get_db, router as stocks_router
from src.db.connection import Base
from src.db.models import DailyPrice, FundamentalsSnapshot, Stock
from src.db.queries import save_daily_prices, save_fundamentals


def make_stocks_client():
    """Create an isolated FastAPI TestClient backed by an in-memory SQLite DB."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app = FastAPI()
    app.include_router(stocks_router)
    app.dependency_overrides[get_db] = override_get_db

    return TestClient(app), TestingSessionLocal


def test_get_stocks_sanitizes_non_finite_db_floats():
    """GET /stocks returns 200 and coerces NaN/Inf DB values to null instead of failing JSON serialization."""
    client, SessionLocal = make_stocks_client()
    today = datetime.now().strftime("%Y-%m-%d")
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

    with SessionLocal() as db:
        db.add(Stock(symbol="VAML.NS", name="VAML Ltd", sector="Financial Services"))
        db.add(
            FundamentalsSnapshot(
                symbol="VAML.NS",
                as_of_date=today,
                market_cap=125.5,
                pe_ratio=float("inf"),
                pb_ratio=float("-inf"),
                roe_current=float("nan"),
                roe_5yr=12.4,
                roce_current=0.0,
                roce_5yr=18.0,
                debt_to_equity=float("nan"),
                sales_growth_3yr=float("inf"),
            )
        )
        db.add_all(
            [
                DailyPrice(symbol="VAML.NS", date=yesterday, open=10.0, high=11.0, low=9.5, close=10.0, volume=100),
                DailyPrice(symbol="VAML.NS", date=today, open=10.0, high=12.0, low=10.0, close=11.0, volume=200),
            ]
        )
        db.commit()

    response = client.get("/stocks")
    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 1
    stock = payload[0]
    assert stock["symbol"] == "VAML.NS"
    assert stock["performance_1y"] == 10.0
    assert stock["fundamentals"] == {
        "as_of_date": today,
        "market_cap": 125.5,
        "pe_ratio": None,
        "pb_ratio": None,
        "roe": 12.4,
        "roce": 0.0,
        "debt_to_equity": None,
        "sales_growth_3yr": None,
    }


def test_get_stocks_and_prices_skip_non_finite_price_rows():
    """Non-finite DailyPrice rows are ignored in both /stocks metrics and /{symbol}/prices."""
    client, SessionLocal = make_stocks_client()
    d1 = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d")
    d2 = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    d3 = datetime.now().strftime("%Y-%m-%d")

    with SessionLocal() as db:
        db.add(Stock(symbol="TEST.NS", name="Test Corp", sector="Tech"))
        db.add_all(
            [
                DailyPrice(symbol="TEST.NS", date=d1, open=100.0, high=105.0, low=99.0, close=100.0, volume=1000),
                DailyPrice(symbol="TEST.NS", date=d2, open=101.0, high=float("inf"), low=100.0, close=float("inf"), volume=500),
                DailyPrice(symbol="TEST.NS", date=d3, open=110.0, high=112.0, low=108.0, close=110.0, volume=1500),
            ]
        )
        db.commit()

    stocks_resp = client.get("/stocks")
    assert stocks_resp.status_code == 200
    assert stocks_resp.json()[0]["performance_1y"] == 10.0

    prices_resp = client.get("/stocks/TEST.NS/prices")
    assert prices_resp.status_code == 200
    assert [p["date"] for p in prices_resp.json()] == [d1, d3]


def test_db_write_helpers_sanitize_non_finite_values():
    """save_fundamentals coerces non-finite values to None and save_daily_prices skips non-finite rows."""
    _, SessionLocal = make_stocks_client()

    with SessionLocal() as db:
        db.add(Stock(symbol="SAFE.NS", name="Safe Corp", sector="Energy"))
        db.commit()

        snap = save_fundamentals(
            db,
            "SAFE.NS",
            {
                "as_of_date": "2026-06-28",
                "market_cap": 500.0,
                "pe_ratio": float("inf"),
                "pb_ratio": float("nan"),
                "roe_5yr": 15.0,
                "roce_5yr": float("-inf"),
                "debt_to_equity": 0.25,
                "sales_growth_3yr": float("nan"),
                "roe_current": 16.0,
                "roce_current": float("inf"),
            },
        )
        assert snap.pe_ratio is None
        assert snap.pb_ratio is None
        assert snap.roce_5yr is None
        assert snap.sales_growth_3yr is None
        assert snap.roce_current is None
        assert snap.market_cap == 500.0
        assert snap.roe_current == 16.0

        idx = pd.to_datetime(["2026-06-26", "2026-06-27"])
        df = pd.DataFrame(
            {
                "open": [100.0, float("nan")],
                "high": [105.0, 106.0],
                "low": [98.0, 99.0],
                "close": [102.0, 103.0],
                "volume": [1000, 2000],
            },
            index=idx,
        )
        save_daily_prices(db, "SAFE.NS", df)
        saved_prices = db.query(DailyPrice).filter(DailyPrice.symbol == "SAFE.NS").all()
        assert len(saved_prices) == 1
        assert saved_prices[0].date == "2026-06-26"
        assert all(math.isfinite(getattr(saved_prices[0], col)) for col in ("open", "high", "low", "close"))


def test_yfinance_ingest_falls_back_from_inf_trailing_pe(monkeypatch):
    """fetch_single_fundamental falls back to forwardPE if trailingPE is Infinity and strips NaN/Inf."""
    fake_info = {
        "marketCap": 1_000_000_000,
        "trailingPE": float("inf"),
        "forwardPE": 24.5,
        "priceToBook": float("nan"),
        "returnOnEquity": 0.18,
        "returnOnAssets": float("inf"),
        "debtToEquity": 45.0,
        "revenueGrowth": float("-inf"),
    }
    monkeypatch.setattr(
        fundamentals_yfinance_ingest.yf,
        "Ticker",
        lambda symbol: SimpleNamespace(info=fake_info),
    )

    result = fundamentals_yfinance_ingest.fetch_single_fundamental("VAML.NS")
    assert result is not None
    metrics = result["metrics"]
    assert metrics["market_cap"] == 100.0
    assert metrics["pe_ratio"] == 24.5
    assert metrics["pb_ratio"] is None
    assert metrics["roe_current"] == 18.0
    assert metrics["roce_current"] == 18.0
    assert metrics["debt_to_equity"] == 0.45
    assert metrics["sales_growth_3yr"] is None
