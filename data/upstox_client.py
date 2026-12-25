"""Shared Read-Only Upstox Data API Client for all India AI-Trader agents.
Strictly data-only: contains ZERO order placement, modification, or execution methods.
"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import pandas as pd
import requests

BASE_URL = "https://api.upstox.com/v2"
USER_AGENT = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


class UpstoxDataClient:
    """Thread-safe, caching, read-only Upstox Data API v2 client."""

    def __init__(self, base_dir: Optional[Path] = None):
        self.base_dir = Path(base_dir) if base_dir else Path(__file__).resolve().parent.parent
        self.token = self._load_token()
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        })
        self.cache_file = self.base_dir / "data" / ".expiry_cache.json"
        self._quote_cache: Dict[str, Any] = {}

    def _load_token(self) -> str:
        tok = os.environ.get("UPSTOX_ACCESS_TOKEN", "").strip()
        if tok:
            return tok
        env_path = self.base_dir / ".env"
        if env_path.exists():
            for line in env_path.read_text().splitlines():
                line = line.strip()
                if line.startswith("UPSTOX_ACCESS_TOKEN="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
        raise RuntimeError("UPSTOX_ACCESS_TOKEN not found in environment or .env")

    @staticmethod
    def now_ist() -> datetime.datetime:
        return datetime.datetime.now(IST)

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None, timeout: int = 15) -> Dict[str, Any]:
        url = f"{BASE_URL}{path}"
        resp = self.session.get(url, params=params, timeout=timeout)
        if resp.status_code != 200:
            raise RuntimeError(f"Upstox API HTTP {resp.status_code} on {path}: {resp.text[:250]}")
        return resp.json()

    def get_quotes(self, instrument_keys: List[str]) -> Dict[str, Dict[str, Any]]:
        """Fetch live/latest full market quotes for up to 500 instruments in one call."""
        if not instrument_keys:
            return {}
        data = self._get("/market-quote/quotes", params={"instrument_key": ",".join(instrument_keys)})
        raw = data.get("data", {})
        # Index by instrument_token for reliable lookup
        indexed: Dict[str, Dict[str, Any]] = {}
        for _, v in raw.items():
            tok = v.get("instrument_token")
            if tok:
                indexed[tok] = v
        self._quote_cache.update(indexed)
        return indexed

    def get_daily_candles(self, instrument_key: str, lookback_days: int = 365) -> pd.DataFrame:
        """Fetch historical daily OHLCV candles sorted oldest -> newest."""
        today = self.now_ist().date()
        to_date = today.strftime("%Y-%m-%d")
        from_date = (today - datetime.timedelta(days=lookback_days)).strftime("%Y-%m-%d")
        encoded = quote(instrument_key, safe="")
        data = self._get(f"/historical-candle/{encoded}/day/{to_date}/{from_date}")
        candles = data.get("data", {}).get("candles", [])
        return self._candles_to_df(candles)

    def get_intraday_candles(self, instrument_key: str, interval: str = "1minute") -> pd.DataFrame:
        """Fetch today's intraday candles ('1minute' or '30minute') sorted oldest -> newest."""
        encoded = quote(instrument_key, safe="")
        try:
            data = self._get(f"/historical-candle/intraday/{encoded}/{interval}")
            candles = data.get("data", {}).get("candles", [])
            return self._candles_to_df(candles)
        except Exception:
            return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume", "oi"])

    def get_historical_5m_candles(self, instrument_key: str, eval_date_str: str) -> pd.DataFrame:
        """Fetch historical 1m candles for `eval_date_str` (using +/-1d window for Upstox v2)
        and resample to exact 5-minute regular-session bars (09:15–15:29 IST)."""
        try:
            eval_dt = datetime.date.fromisoformat(eval_date_str)
        except Exception:
            return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume", "oi"])

        from_date = (eval_dt - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        to_date = (eval_dt + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        encoded = quote(instrument_key, safe="")
        df1m = pd.DataFrame()
        try:
            data = self._get(f"/historical-candle/{encoded}/1minute/{to_date}/{from_date}")
            df1m = self._candles_to_df(data.get("data", {}).get("candles", []))
        except Exception:
            df1m = pd.DataFrame()

        # Fallback to today's intraday endpoint if evaluating today after 15:30 IST
        if df1m.empty and eval_date_str == self.now_ist().date().strftime("%Y-%m-%d"):
            df1m = self.get_intraday_candles(instrument_key, "1minute")

        if df1m.empty:
            return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume", "oi"])

        ts_series = pd.to_datetime(df1m["timestamp"])
        day_mask = ts_series.dt.strftime("%Y-%m-%d") == eval_date_str
        hm = ts_series.dt.hour * 60 + ts_series.dt.minute
        sess_mask = (hm >= 9 * 60 + 15) & (hm <= 15 * 60 + 29)
        day_df = df1m[day_mask & sess_mask].copy()
        if day_df.empty:
            return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume", "oi"])

        res = day_df.set_index("timestamp").resample("5min", label="left", closed="left").agg({
            "open": "first",
            "high": "max",
            "low": "min",
            "close": "last",
            "volume": "sum",
            "oi": "last",
        }).dropna(subset=["open", "close"])
        return res.reset_index()

    def get_recent_5m_or_1m(self, instrument_key: str) -> pd.DataFrame:
        """Return 5-minute resampled intraday candles if intraday data is available."""
        df1m = self.get_intraday_candles(instrument_key, "1minute")
        if df1m.empty:
            return df1m
        df = df1m.set_index("timestamp")
        res = df.resample("5min", label="left", closed="left").agg({
            "open": "first",
            "high": "max",
            "low": "min",
            "close": "last",
            "volume": "sum",
            "oi": "last",
        }).dropna(subset=["open", "close"])
        return res.reset_index()

    @staticmethod
    def _candles_to_df(candles: List[List[Any]]) -> pd.DataFrame:
        if not candles:
            return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume", "oi"])
        # Upstox returns newest first; reverse to chronological
        rows = list(reversed(candles))
        df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume", "oi"])
        df["timestamp"] = pd.to_datetime(df["timestamp"])
        for col in ["open", "high", "low", "close", "volume", "oi"]:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        return df.reset_index(drop=True)

    def discover_nearest_expiry(self, instrument_key: str, min_strikes: int = 30) -> Optional[str]:
        """Auto-discover the nearest active option expiry date (>= min_strikes) and cache daily."""
        today_str = self.now_ist().date().strftime("%Y-%m-%d")
        cache: Dict[str, Any] = {}
        if self.cache_file.exists():
            try:
                cache = json.loads(self.cache_file.read_text())
            except Exception:
                cache = {}

        if cache.get("_date") == today_str and instrument_key in cache:
            return cache[instrument_key]

        today = self.now_ist().date()
        chosen: Optional[str] = None
        for delta in range(0, 15):
            cand = (today + datetime.timedelta(days=delta)).strftime("%Y-%m-%d")
            try:
                resp = self._get("/option/chain", params={"instrument_key": instrument_key, "expiry_date": cand}, timeout=10)
                rows = resp.get("data", [])
                if len(rows) >= min_strikes:
                    chosen = cand
                    break
            except Exception:
                continue

        if chosen:
            if cache.get("_date") != today_str:
                cache = {"_date": today_str}
            cache[instrument_key] = chosen
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            self.cache_file.write_text(json.dumps(cache, indent=2))
        return chosen

    def get_option_chain(self, instrument_key: str, expiry_date: Optional[str] = None) -> Tuple[Optional[str], List[Dict[str, Any]]]:
        """Fetch live option chain for the nearest (or given) expiry."""
        exp = expiry_date or self.discover_nearest_expiry(instrument_key)
        if not exp:
            return None, []
        resp = self._get("/option/chain", params={"instrument_key": instrument_key, "expiry_date": exp}, timeout=15)
        return exp, resp.get("data", [])
