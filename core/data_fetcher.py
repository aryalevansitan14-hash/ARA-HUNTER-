"""
core/data_fetcher.py
Fetcher data saham dengan caching agresif untuk hemat API quota.
Mendukung yfinance dan CSV lokal.
"""
import os
import json
import time
import hashlib
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd
import numpy as np

logger = logging.getLogger(__name__)

CACHE_DIR = Path("./data/.cache")
CACHE_DIR.mkdir(parents=True, exist_ok=True)


# ─────────────────────────────────────────────
#  CACHE MANAGER
# ─────────────────────────────────────────────
class CacheManager:
    """
    Simpan data ke disk supaya tidak re-fetch terus.
    Default cache 12 jam — cukup untuk satu sesi trading harian.
    """

    def __init__(self, cache_duration_hours: int = 12):
        self.ttl = timedelta(hours=cache_duration_hours)

    def _path(self, key: str) -> Path:
        h = hashlib.md5(key.encode()).hexdigest()
        return CACHE_DIR / f"{h}.parquet"

    def get(self, key: str) -> Optional[pd.DataFrame]:
        p = self._path(key)
        if not p.exists():
            return None
        mtime = datetime.fromtimestamp(p.stat().st_mtime)
        if datetime.now() - mtime > self.ttl:
            p.unlink()
            return None
        try:
            return pd.read_parquet(p)
        except Exception:
            return None

    def set(self, key: str, df: pd.DataFrame):
        try:
            df.to_parquet(self._path(key))
        except Exception as e:
            logger.warning(f"Cache write failed: {e}")

    def clear_all(self):
        for f in CACHE_DIR.glob("*.parquet"):
            f.unlink()
        logger.info("Cache cleared.")


# ─────────────────────────────────────────────
#  YFINANCE FETCHER
# ─────────────────────────────────────────────
class YFinanceFetcher:
    """
    Fetch OHLCV dari Yahoo Finance dengan:
    - Caching disk (default 12 jam)
    - Batch + delay untuk hindari rate limit
    - Retry logic
    """

    def __init__(self, cache_duration_hours: int = 12,
                 batch_size: int = 10, batch_delay: float = 5.0):
        self.cache = CacheManager(cache_duration_hours)
        self.batch_size = batch_size
        self.batch_delay = batch_delay

    def fetch_single(self, ticker: str, period: str = "3mo") -> Optional[pd.DataFrame]:
        """Fetch satu ticker, pakai cache jika ada."""
        cache_key = f"yf_{ticker}_{period}"
        cached = self.cache.get(cache_key)
        if cached is not None:
            logger.debug(f"Cache hit: {ticker}")
            return cached

        try:
            import yfinance as yf
            t = yf.Ticker(ticker)
            df = t.history(period=period, auto_adjust=True)
            if df.empty:
                logger.warning(f"No data for {ticker}")
                return None
            df = df.rename(columns=str.lower)
            df.index.name = "date"
            df = df.reset_index()
            df["ticker"] = ticker
            self.cache.set(cache_key, df)
            logger.info(f"Fetched {ticker}: {len(df)} rows")
            return df
        except Exception as e:
            logger.error(f"Fetch error {ticker}: {e}")
            return None

    def fetch_batch(self, tickers: List[str], period: str = "3mo") -> Dict[str, pd.DataFrame]:
        """
        Fetch banyak ticker secara batch dengan delay antar batch.
        Ini cara paling aman untuk tidak kena rate limit yfinance.
        """
        results = {}
        for i in range(0, len(tickers), self.batch_size):
            batch = tickers[i: i + self.batch_size]
            logger.info(f"Processing batch {i//self.batch_size + 1}: {batch}")
            for ticker in batch:
                df = self.fetch_single(ticker, period)
                if df is not None:
                    results[ticker] = df
            # Delay antar batch — PENTING untuk hindari block
            if i + self.batch_size < len(tickers):
                logger.debug(f"Batch delay {self.batch_delay}s ...")
                time.sleep(self.batch_delay)
        return results


# ─────────────────────────────────────────────
#  CSV LOKAL FETCHER
# ─────────────────────────────────────────────
class LocalCSVFetcher:
    """
    Pakai file CSV lokal (format: date, open, high, low, close, volume).
    Tidak ada rate limit, cocok untuk backtest / offline.
    """

    def __init__(self, data_path: str = "./data/"):
        self.data_path = Path(data_path)

    def fetch_single(self, ticker: str, period: str = "3mo") -> Optional[pd.DataFrame]:
        for ext in [".csv", ".parquet"]:
            p = self.data_path / f"{ticker}{ext}"
            if p.exists():
                df = pd.read_csv(p) if ext == ".csv" else pd.read_parquet(p)
                df["date"] = pd.to_datetime(df["date"])
                df = df.sort_values("date").tail(63)  # ~3 bulan
                df["ticker"] = ticker
                return df
        logger.warning(f"No local file for {ticker}")
        return None

    def fetch_batch(self, tickers: List[str], period: str = "3mo") -> Dict[str, pd.DataFrame]:
        return {t: df for t in tickers if (df := self.fetch_single(t, period)) is not None}


# ─────────────────────────────────────────────
#  FACTORY
# ─────────────────────────────────────────────
def get_fetcher(config: dict):
    source = config.get("data_source", "yfinance")
    agent_cfg = config.get("agent", {})
    if source == "yfinance":
        return YFinanceFetcher(
            cache_duration_hours=agent_cfg.get("cache_duration_hours", 12),
            batch_size=agent_cfg.get("batch_size", 10),
            batch_delay=agent_cfg.get("batch_delay_seconds", 5),
        )
    elif source == "csv_local":
        return LocalCSVFetcher(config.get("local_data_path", "./data/"))
    else:
        raise ValueError(f"Unknown data_source: {source}")
