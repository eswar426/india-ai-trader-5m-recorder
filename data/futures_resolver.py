"""Near-Month Index Futures Resolver for NIFTY 50, BANK NIFTY, and SENSEX (v3.0).

Resolves live Upstox FO instrument keys from official NSE/BSE instrument masters
(cached 24h locally) so Volume Profile, TPO, AVWAP, Proxy CVD, and Absorption
run on real traded Futures volume/OI rather than zero-volume spot indices.
"""
from __future__ import annotations

import datetime
import gzip
import json
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
USER_AGENT = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"

EXCHANGE_URLS = {
    "NSE": "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz",
    "BSE": "https://assets.upstox.com/market-quote/instruments/exchange/BSE.json.gz",
}

INDEX_TO_FUT_SPEC = {
    "NIFTY 50": {"exchange": "NSE", "segment": "NSE_FO", "names": {"NIFTY", "NIFTY 50"}},
    "BANK NIFTY": {"exchange": "NSE", "segment": "NSE_FO", "names": {"BANKNIFTY", "NIFTY BANK"}},
    "SENSEX": {"exchange": "BSE", "segment": "BSE_FO", "names": {"SENSEX", "BSX"}},
}


def _download_gz_bytes(url: str, timeout: int = 30, retries: int = 2) -> bytes:
    last_err: Optional[Exception] = None
    for _ in range(retries):
        try:
            if requests is not None:
                resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
                resp.raise_for_status()
                return resp.content
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:
            last_err = exc
    if last_err:
        raise last_err
    return b""


def _load_exchange_instruments(exchange: str, cache_dir: Path, max_age_hours: int = 24) -> List[Dict[str, Any]]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / f"upstox_{exchange.lower()}_fut_index.json"
    now_ts = datetime.datetime.now(datetime.timezone.utc).timestamp()

    if cache_file.exists():
        age_hours = (now_ts - cache_file.stat().st_mtime) / 3600.0
        if age_hours <= max_age_hours:
            try:
                return json.loads(cache_file.read_text())
            except Exception:
                pass

    url = EXCHANGE_URLS[exchange]
    try:
        raw_gz = _download_gz_bytes(url, timeout=30, retries=2)
        all_rows = json.loads(gzip.decompress(raw_gz).decode("utf-8"))
        # Store only index futures to keep local cache tiny (<5 KB)
        filtered = [
            {
                "instrument_key": r.get("instrument_key"),
                "trading_symbol": r.get("trading_symbol"),
                "name": str(r.get("name") or "").upper(),
                "asset_symbol": str(r.get("asset_symbol") or "").upper(),
                "underlying_symbol": str(r.get("underlying_symbol") or "").upper(),
                "segment": r.get("segment"),
                "instrument_type": r.get("instrument_type"),
                "expiry": r.get("expiry"),
                "lot_size": r.get("lot_size"),
            }
            for r in all_rows
            if r.get("instrument_type") == "FUT"
            and r.get("segment") in ("NSE_FO", "BSE_FO")
            and (
                str(r.get("asset_symbol") or "").upper() in ("NIFTY", "BANKNIFTY", "SENSEX", "BSX")
                or str(r.get("underlying_symbol") or "").upper() in ("NIFTY", "BANKNIFTY", "SENSEX", "BSX")
                or str(r.get("name") or "").upper() in ("NIFTY", "BANKNIFTY", "SENSEX", "NIFTY 50", "NIFTY BANK")
            )
        ]
        cache_file.write_text(json.dumps(filtered, indent=2))
        return filtered
    except Exception:
        if cache_file.exists():
            try:
                return json.loads(cache_file.read_text())
            except Exception:
                pass
        return []


def _parse_expiry_date(exp_val: Any) -> Optional[datetime.date]:
    if exp_val is None:
        return None
    if isinstance(exp_val, (int, float)):
        # Upstox JSON master uses epoch milliseconds
        ts = float(exp_val) / 1000.0 if float(exp_val) > 1e11 else float(exp_val)
        return datetime.datetime.fromtimestamp(ts, tz=IST).date()
    s = str(exp_val).strip()[:10]
    try:
        return datetime.date.fromisoformat(s)
    except ValueError:
        return None


def resolve_near_month_future(
    display_name: str,
    base_dir: Path,
    as_of_dt: Optional[datetime.datetime] = None,
    instruments_override: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Resolve the active near-month Index Future contract for NIFTY 50, BANK NIFTY, or SENSEX.

    Rolls automatically to the next-month contract on expiry day (dte == 0) if past 15:15 IST,
    and flags rollover_week_warning when dte <= 3.
    """
    spec = INDEX_TO_FUT_SPEC.get(display_name)
    if not spec:
        return {"resolved": False, "futures_key": None, "futures_symbol": None, "rollover_week_warning": False}

    now_ist = as_of_dt.astimezone(IST) if as_of_dt else datetime.datetime.now(IST)
    today = now_ist.date()
    after_cutoff = (now_ist.hour, now_ist.minute) >= (15, 15)

    rows = (
        instruments_override
        if instruments_override is not None
        else _load_exchange_instruments(spec["exchange"], Path(base_dir) / "data" / "cache")
    )

    candidates = []
    for r in rows:
        if r.get("instrument_type") != "FUT" or r.get("segment") != spec["segment"]:
            continue
        sym_set = {
            str(r.get("name") or "").upper(),
            str(r.get("asset_symbol") or "").upper(),
            str(r.get("underlying_symbol") or "").upper(),
        }
        if not (sym_set & spec["names"]):
            continue
        exp_dt = _parse_expiry_date(r.get("expiry"))
        if not exp_dt:
            continue
        dte = (exp_dt - today).days
        if dte < 0 or (dte == 0 and after_cutoff):
            continue
        candidates.append((exp_dt, dte, r))

    if not candidates:
        return {
            "resolved": False,
            "futures_key": None,
            "futures_symbol": None,
            "expiry_date": None,
            "dte": None,
            "rollover_week_warning": False,
        }

    candidates.sort(key=lambda x: x[0])
    exp_dt, dte, chosen = candidates[0]
    return {
        "resolved": True,
        "futures_key": chosen.get("instrument_key"),
        "futures_symbol": chosen.get("trading_symbol"),
        "expiry_date": exp_dt.isoformat(),
        "dte": int(dte),
        "lot_size": chosen.get("lot_size"),
        "rollover_week_warning": bool(dte <= 3),
    }
