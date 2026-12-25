"""Lightweight Live Upstox 5m Snapshot Recorder for India AI-Trader v3.0.

Captures live market-hours snapshots into daily gzip-compressed JSONL files
(`research/live_snapshots/YYYY-MM-DD_snapshots.jsonl.gz`) containing:
  - Futures OHLCV + OI + Basis + latest 5m bar
  - Futures 5-level Order Book Depth & OFI-5 imbalance
  - Options Chain GEX / Gamma Flip / PCR / Max Pain / ATM Straddle VWAP + compact +/-5 ATM strikes
  - Heavyweight constituent & sector breadth

Designed to build a clean, proprietary historical options & order-flow dataset for
out-of-sample validation of S01–S15 (especially S03, S12, S13, S15).
"""
from __future__ import annotations

import datetime
import gzip
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import pandas as pd
import yaml

from agents.breadth_agent import BreadthAgent
from agents.derivatives_agent import DerivativesAgent
from data.futures_resolver import resolve_near_month_future
from data.holidays import get_holiday_name, is_trading_day
from data.upstox_client import UpstoxDataClient
from engines.orderflow_proxy import compute_straddle_vwap_router

IST = ZoneInfo("Asia/Kolkata")
SNAPSHOT_SCHEMA_VERSION = "1.0"


def compute_ofi5_from_depth(quote: Dict[str, Any]) -> Dict[str, Any]:
    """Compute 5-level Order Flow Imbalance (OFI-5) and top-of-book spread from Upstox full quote."""
    depth = quote.get("depth") or {}
    buys = (depth.get("buy") or [])[:5]
    sells = (depth.get("sell") or [])[:5]

    bid_qty = sum(float(lv.get("quantity") or 0.0) for lv in buys)
    ask_qty = sum(float(lv.get("quantity") or 0.0) for lv in sells)
    total = bid_qty + ask_qty

    top_bid = float(buys[0].get("price") or 0.0) if buys else 0.0
    top_ask = float(sells[0].get("price") or 0.0) if sells else 0.0
    spread = round(top_ask - top_bid, 2) if (top_bid > 0 and top_ask > 0) else None
    ofi_5 = round((bid_qty - ask_qty) / total, 4) if total > 0 else None

    return {
        "active": bool(total > 0),
        "ofi_5": ofi_5,
        "bid_qty_5": int(bid_qty),
        "ask_qty_5": int(ask_qty),
        "top_bid": round(top_bid, 2) if top_bid > 0 else None,
        "top_ask": round(top_ask, 2) if top_ask > 0 else None,
        "spread_pts": spread,
    }


def extract_near_atm_strikes(
    chain: List[Dict[str, Any]],
    spot_ltp: float,
    num_strikes_each_side: int = 5,
) -> List[Dict[str, Any]]:
    """Extract a compact +/-N strike window around ATM for lightweight options replay."""
    if not chain or spot_ltp <= 0:
        return []
    ordered = sorted(chain, key=lambda r: float(r.get("strike_price") or 0.0))
    atm_idx = min(range(len(ordered)), key=lambda i: abs(float(ordered[i].get("strike_price") or 0.0) - spot_ltp))
    lo = max(0, atm_idx - num_strikes_each_side)
    hi = min(len(ordered), atm_idx + num_strikes_each_side + 1)

    compact: List[Dict[str, Any]] = []
    for row in ordered[lo:hi]:
        ce = row.get("call_options") or {}
        pe = row.get("put_options") or {}
        ce_md = ce.get("market_data") or {}
        pe_md = pe.get("market_data") or {}
        ce_gk = ce.get("option_greeks") or {}
        pe_gk = pe.get("option_greeks") or {}
        compact.append({
            "strike": float(row.get("strike_price") or 0.0),
            "ce_ltp": ce_md.get("ltp"),
            "ce_oi": ce_md.get("oi"),
            "ce_vol": ce_md.get("volume"),
            "ce_iv": ce_gk.get("iv"),
            "ce_delta": ce_gk.get("delta"),
            "ce_gamma": ce_gk.get("gamma"),
            "pe_ltp": pe_md.get("ltp"),
            "pe_oi": pe_md.get("oi"),
            "pe_vol": pe_md.get("volume"),
            "pe_iv": pe_gk.get("iv"),
            "pe_delta": pe_gk.get("delta"),
            "pe_gamma": pe_gk.get("gamma"),
        })
    return compact


def build_index_snapshot(
    *,
    display_name: str,
    strike_step: int,
    session_date: datetime.date,
    spot_quote: Dict[str, Any],
    futures_meta: Dict[str, Any],
    futures_quote: Dict[str, Any],
    futures_5m_df: Optional[pd.DataFrame],
    option_expiry: Optional[str],
    option_chain: List[Dict[str, Any]],
    option_quotes: Dict[str, Dict[str, Any]],
    sectors_cfg: Dict[str, str],
    heavyweights_cfg: Dict[str, Dict[str, Any]],
    all_quotes: Dict[str, Dict[str, Any]],
    max_option_spread_pct: float = 1.5,
) -> Dict[str, Any]:
    """Assemble one compact, replay-ready index snapshot from live Upstox feeds."""
    spot_ltp = float(spot_quote.get("last_price") or 0.0)
    spot_ohlc = spot_quote.get("ohlc") or {}
    prev_close = float(spot_ohlc.get("close") or 0.0)
    spot_chg_pct = round(((spot_ltp - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0

    # Futures OHLCV + OI + latest 5m bar
    fut_ltp = float(futures_quote.get("last_price") or 0.0)
    fut_ohlc = futures_quote.get("ohlc") or {}
    basis_pts = round(fut_ltp - spot_ltp, 2) if (fut_ltp > 0 and spot_ltp > 0) else None

    last_5m_bar: Optional[Dict[str, Any]] = None
    if futures_5m_df is not None and not futures_5m_df.empty:
        r = futures_5m_df.iloc[-1]
        last_5m_bar = {
            "ts": str(r.get("timestamp", "")),
            "o": round(float(r.get("open", 0.0)), 2),
            "h": round(float(r.get("high", 0.0)), 2),
            "l": round(float(r.get("low", 0.0)), 2),
            "c": round(float(r.get("close", 0.0)), 2),
            "v": float(r.get("volume", 0.0)),
            "oi": float(r.get("oi", 0.0)) if "oi" in r and pd.notna(r.get("oi")) else None,
        }

    # Orderbook OFI-5 on futures quote (fallback to spot quote if futures unavailable)
    ofi5 = compute_ofi5_from_depth(futures_quote if futures_quote else spot_quote)

    # Options chain GEX, PCR, Max Pain, Gamma Flip, and S12 ATM Straddle VWAP
    deriv_rep = DerivativesAgent().analyze(
        symbol=display_name,
        expiry=option_expiry or "",
        chain=option_chain or [],
        strike_step=strike_step,
        max_option_spread_pct=max_option_spread_pct,
    )
    dm = deriv_rep.metrics or {}
    straddle = compute_straddle_vwap_router(option_chain or [], spot_ltp, strike_step=strike_step, quotes=option_quotes or {})

    exp_str = dm.get("expiry") or option_expiry
    dte_val: Optional[int] = None
    if exp_str:
        try:
            dte_val = max(0, (datetime.date.fromisoformat(str(exp_str)[:10]) - session_date).days)
        except Exception:
            dte_val = dm.get("dte")

    net_gex_cr = dm.get("net_gex_cr")
    gamma_regime = "NEUTRAL"
    if net_gex_cr is not None:
        gamma_regime = "POSITIVE_GAMMA_MEAN_REVERT" if float(net_gex_cr) > 0 else "NEGATIVE_GAMMA_TREND_EXPAND"

    # Heavyweight & Sector Breadth
    breadth_rep = BreadthAgent().analyze(
        symbol=display_name,
        quotes=all_quotes or {},
        sectors_cfg=sectors_cfg or {},
        heavyweights_cfg=heavyweights_cfg or {},
    )
    bm = breadth_rep.metrics or {}
    hw_rows = bm.get("heavyweights") or bm.get("top_heavyweights") or []

    return {
        "spot": {
            "ltp": round(spot_ltp, 2),
            "open": round(float(spot_ohlc.get("open") or 0.0), 2),
            "high": round(float(spot_ohlc.get("high") or 0.0), 2),
            "low": round(float(spot_ohlc.get("low") or 0.0), 2),
            "prev_close": round(prev_close, 2),
            "chg_pct": spot_chg_pct,
        },
        "futures": {
            "symbol": futures_meta.get("futures_symbol"),
            "key": futures_meta.get("futures_key"),
            "expiry": futures_meta.get("expiry_date"),
            "dte": futures_meta.get("dte"),
            "ltp": round(fut_ltp, 2) if fut_ltp > 0 else None,
            "open": round(float(fut_ohlc.get("open") or 0.0), 2) if fut_ohlc.get("open") else None,
            "high": round(float(fut_ohlc.get("high") or 0.0), 2) if fut_ohlc.get("high") else None,
            "low": round(float(fut_ohlc.get("low") or 0.0), 2) if fut_ohlc.get("low") else None,
            "volume": futures_quote.get("volume"),
            "oi": futures_quote.get("oi"),
            "oi_day_high": futures_quote.get("oi_day_high"),
            "oi_day_low": futures_quote.get("oi_day_low"),
            "average_price": futures_quote.get("average_price"),
            "basis_pts": basis_pts,
            "last_5m_bar": last_5m_bar,
        },
        "orderbook_ofi5": ofi5,
        "options_chain": {
            "expiry": exp_str,
            "dte": dte_val,
            "atm_strike": straddle.get("atm_strike"),
            "pcr": dm.get("pcr"),
            "max_pain": dm.get("max_pain"),
            "call_wall": int(deriv_rep.key_levels["call_wall"]) if "call_wall" in (deriv_rep.key_levels or {}) else None,
            "put_wall": int(deriv_rep.key_levels["put_wall"]) if "put_wall" in (deriv_rep.key_levels or {}) else None,
            "net_gex_cr": net_gex_cr,
            "gamma_flip": dm.get("gamma_flip"),
            "pos_gex_wall": dm.get("pos_gex_wall"),
            "neg_gex_wall": dm.get("neg_gex_wall"),
            "gamma_regime": gamma_regime,
            "straddle_ltp": straddle.get("straddle_ltp"),
            "straddle_vwap": straddle.get("straddle_vwap"),
            "straddle_status": straddle.get("status"),
            "near_atm_strikes": extract_near_atm_strikes(option_chain or [], spot_ltp, num_strikes_each_side=5),
        },
        "breadth_heavyweights": {
            "sectors_green": bm.get("sectors_green", 0),
            "sectors_red": bm.get("sectors_red", 0),
            "heavyweights_green": bm.get("heavyweights_green", 0),
            "heavyweights_red": bm.get("heavyweights_red", 0),
            "weighted_hw_pct": bm.get("weighted_hw_pct", 0.0),
            "heavyweight_perf": bm.get("heavyweight_perf") or {},
            "sector_perf": bm.get("sector_perf") or {},
        },
    }


def snapshot_file_for_date(base_dir: Path, session_date: datetime.date, block_tag: str = "") -> Path:
    out_dir = Path(base_dir) / "research" / "live_snapshots"
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = f"_{block_tag.strip()}" if block_tag and block_tag.strip() else ""
    return out_dir / f"{session_date.isoformat()}{suffix}_snapshots.jsonl.gz"


def append_snapshot_gz(path: Path, record: Dict[str, Any]) -> Path:
    """Append one JSON snapshot line to a daily gzip-compressed JSONL file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, separators=(",", ":"), default=lambda o: o.item() if hasattr(o, "item") else str(o))
    with gzip.open(path, "at", encoding="utf-8") as fh:
        fh.write(line + "\n")
    return path


def load_session_snapshots(path: Path) -> List[Dict[str, Any]]:
    """Read all snapshots from a daily .jsonl.gz file (supports concatenated gzip appends)."""
    if not path.exists():
        return []
    rows: List[Dict[str, Any]] = []
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for ln in fh:
            ln = ln.strip()
            if not ln:
                continue
            try:
                rows.append(json.loads(ln))
            except Exception:
                continue
    return rows


class LiveSnapshotRecorder:
    """Lightweight Upstox live market-hours snapshot recorder."""

    def __init__(self, base_dir: Optional[Path] = None, block_tag: str = ""):
        self.base_dir = Path(base_dir) if base_dir else Path(__file__).resolve().parent.parent
        self.block_tag = block_tag
        self.config = yaml.safe_load((self.base_dir / "config.yaml").read_text())
        self.client = UpstoxDataClient(self.base_dir)
        self._fut_meta_cache: Dict[str, Dict[str, Any]] = {}
        self._fut_cache_date: Optional[datetime.date] = None

    def _get_futures_meta(self, now_ist: datetime.datetime) -> Dict[str, Dict[str, Any]]:
        if self._fut_cache_date != now_ist.date() or not self._fut_meta_cache:
            self._fut_meta_cache = {
                code: resolve_near_month_future(meta["display_name"], self.base_dir, as_of_dt=now_ist)
                for code, meta in self.config["indices"].items()
            }
            self._fut_cache_date = now_ist.date()
        return self._fut_meta_cache

    def _fetch_all_quotes(self, fut_keys: List[str]) -> Dict[str, Dict[str, Any]]:
        keys: List[str] = [self.config["volatility_index"]["instrument_key"]]
        for meta in self.config["indices"].values():
            keys.append(meta["instrument_key"])
        keys.extend([k for k in fut_keys if k])
        keys.extend(self.config["sectors"].values())
        for meta in self.config["heavyweights"].values():
            keys.append(meta["key"])
        for meta in self.config.get("banknifty_heavyweights", {}).values():
            keys.append(meta["key"])
        return self.client.get_quotes(list(dict.fromkeys(keys)))

    def capture_once(self, write_to_disk: bool = True) -> Dict[str, Any]:
        """Capture one full snapshot across NIFTY 50, BANK NIFTY, SENSEX, and India VIX."""
        now_ist = self.client.now_ist().astimezone(IST)
        session_date = now_ist.date()
        fut_meta_map = self._get_futures_meta(now_ist)
        fut_keys = [m.get("futures_key") for m in fut_meta_map.values() if m.get("futures_key")]
        quotes = self._fetch_all_quotes(fut_keys)
        vix_ltp = float(quotes.get(self.config["volatility_index"]["instrument_key"], {}).get("last_price") or 0.0)
        max_spread = float(self.config.get("risk_rules", {}).get("max_option_spread_pct", 1.5))

        def _one_index(code: str, meta: Dict[str, Any]) -> tuple[str, Dict[str, Any]]:
            display_name = meta["display_name"]
            spot_key = meta["instrument_key"]
            fut_meta = fut_meta_map[code]
            fut_key = fut_meta.get("futures_key")

            with ThreadPoolExecutor(max_workers=2) as sub:
                f_oc = sub.submit(self.client.get_option_chain, spot_key)
                f_fut5m = sub.submit(self.client.get_recent_5m_or_1m, fut_key) if fut_key else None
                expiry, chain = f_oc.result()
                fut_5m_df = f_fut5m.result() if f_fut5m else pd.DataFrame()

            opt_quotes: Dict[str, Dict[str, Any]] = {}
            spot_ltp = float(quotes.get(spot_key, {}).get("last_price") or 0.0)
            if chain and spot_ltp > 0:
                atm_row = min(chain, key=lambda r: abs(float(r.get("strike_price", 0)) - spot_ltp))
                ce_k = (atm_row.get("call_options") or {}).get("instrument_key")
                pe_k = (atm_row.get("put_options") or {}).get("instrument_key")
                atm_keys = [k for k in (ce_k, pe_k) if k]
                if atm_keys:
                    try:
                        opt_quotes = self.client.get_quotes(atm_keys)
                    except Exception:
                        opt_quotes = {}

            sec_cfg = self.config.get("banknifty_sectors", self.config["sectors"]) if code == "BANKNIFTY" else self.config["sectors"]
            hw_cfg = self.config.get("banknifty_heavyweights", self.config["heavyweights"]) if code == "BANKNIFTY" else self.config["heavyweights"]

            snap = build_index_snapshot(
                display_name=display_name,
                strike_step=int(meta["strike_step"]),
                session_date=session_date,
                spot_quote=quotes.get(spot_key, {}),
                futures_meta=fut_meta,
                futures_quote=quotes.get(fut_key, {}) if fut_key else {},
                futures_5m_df=fut_5m_df,
                option_expiry=expiry,
                option_chain=chain or [],
                option_quotes=opt_quotes,
                sectors_cfg=sec_cfg,
                heavyweights_cfg=hw_cfg,
                all_quotes=quotes,
                max_option_spread_pct=max_spread,
            )
            return display_name, snap

        indices_payload: Dict[str, Dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = [pool.submit(_one_index, code, meta) for code, meta in self.config["indices"].items()]
            for f in futs:
                name, payload = f.result()
                indices_payload[name] = payload

        record = {
            "schema_version": SNAPSHOT_SCHEMA_VERSION,
            "timestamp_ist": now_ist.strftime("%Y-%m-%d %H:%M:%S IST"),
            "session_date": session_date.isoformat(),
            "india_vix": round(vix_ltp, 2),
            "indices": indices_payload,
        }

        if write_to_disk:
            out_path = snapshot_file_for_date(self.base_dir, session_date, block_tag=self.block_tag)
            append_snapshot_gz(out_path, record)
            record["_saved_path"] = str(out_path)
        return record

    def run_market_hours_loop(
        self,
        interval_sec: int = 300,
        start_hm: tuple[int, int] = (9, 15),
        end_hm: tuple[int, int] = (15, 20),
        max_ticks: Optional[int] = None,
    ) -> int:
        """Continuously capture snapshots during NSE/BSE market hours; auto-skips holidays."""
        now_ist = datetime.datetime.now(IST)
        if not is_trading_day(now_ist.date()):
            hol = get_holiday_name(now_ist.date()) or "Weekend/Market Holiday"
            print(f"SKIPPED: {now_ist.date().isoformat()} is not a trading day ({hol}).")
            return 0

        ticks = 0
        backoff = 10
        while True:
            now_ist = datetime.datetime.now(IST)
            hm = (now_ist.hour, now_ist.minute)
            if hm > end_hm:
                print(f"Market hours complete ({now_ist.strftime('%H:%M:%S IST')}). Recorded {ticks} snapshots.")
                break
            if hm < start_hm:
                target = now_ist.replace(hour=start_hm[0], minute=start_hm[1], second=5, microsecond=0)
                wait_s = max(5.0, (target - now_ist).total_seconds())
                print(f"Pre-open wait ({now_ist.strftime('%H:%M:%S IST')}): sleeping {int(wait_s)}s until 09:15 IST...")
                time.sleep(min(wait_s, 60.0))
                continue

            t0 = time.time()
            try:
                rec = self.capture_once(write_to_disk=True)
                ticks += 1
                backoff = 10
                n_spot = rec["indices"].get("NIFTY 50", {}).get("spot", {}).get("ltp")
                n_gex = rec["indices"].get("NIFTY 50", {}).get("options_chain", {}).get("net_gex_cr")
                n_ofi = rec["indices"].get("NIFTY 50", {}).get("orderbook_ofi5", {}).get("ofi_5")
                print(
                    f"[{rec['timestamp_ist']}] Tick #{ticks} saved | "
                    f"NIFTY={n_spot} | NetGEX={n_gex} Cr | OFI-5={n_ofi} | VIX={rec['india_vix']}"
                )
                if max_ticks is not None and ticks >= max_ticks:
                    break
                elapsed = time.time() - t0
                time.sleep(max(1.0, interval_sec - elapsed))
            except KeyboardInterrupt:
                print(f"Stopped by user after {ticks} snapshots.")
                break
            except Exception as exc:
                print(f"[{datetime.datetime.now(IST).strftime('%H:%M:%S IST')}] WARN: capture failed ({exc}); retrying in {backoff}s")
                time.sleep(backoff)
                backoff = min(backoff * 2, 120)
        return ticks
