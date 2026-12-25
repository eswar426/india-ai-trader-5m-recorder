"""Practical Proxy Order-Flow, ATM Straddle VWAP & Heavyweight SMT Engine (v3.0).

Built specifically for Upstox V3 retail API feeds (5-level depth + Futures 1m/5m
OHLCV/OI + Option Chain) without requiring NSE Tick-by-Tick (TBT) feeds:
- Proxy CVD & Swing-Pivot Divergence (L04)
- Passive Absorption / Effort-vs-Result Anomaly (L05)
- Synthetic Stacked Imbalance Proxy (L06)
- Futures OI-Price Quadrant (L08)
- ATM Straddle VWAP Regime Router (S12)
- Inter-Market & Heavyweight SMT Divergence (S13)
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd


def compute_bar_delta_proxy(df: pd.DataFrame) -> pd.Series:
    """Compute bar-level volume delta proxy: (2*C - H - L) / (H - L) * Volume."""
    if df is None or df.empty or "volume" not in df.columns:
        return pd.Series(dtype=float)
    rng = (df["high"] - df["low"]).replace(0, np.nan)
    ratio = ((2.0 * df["close"] - df["high"] - df["low"]) / rng).fillna(0.0).clip(-1.0, 1.0)
    vol = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0)
    return (ratio * vol).round(1)


def analyze_orderflow_proxy(
    df_fut_5m: pd.DataFrame,
    ofi_5_val: Optional[float] = None,
    ofi_active: bool = False,
    key_level_prices: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """Compute Proxy CVD, Absorption (Effort/Result), Stacked Imbalance, and Futures OI Quadrant."""
    empty_res = {
        "cvd_proxy": {"value": 0.0, "divergence_flag": "NONE", "method": "OHLCV_5M_PROXY"},
        "absorption": {"effort_result_ratio": 0.0, "detected_at_level": None},
        "stacked_imbalance": {"detected": False, "direction": None, "origin_zone": None},
        "ofi_5": {"active": ofi_active, "value": round(float(ofi_5_val), 3) if ofi_5_val is not None else None},
        "oi_quadrant": "NEUTRAL",
    }
    if df_fut_5m is None or df_fut_5m.empty or len(df_fut_5m) < 3:
        return empty_res

    df = df_fut_5m.copy().reset_index(drop=True)
    deltas = compute_bar_delta_proxy(df)
    cvd = deltas.cumsum()
    cvd_val = round(float(cvd.iloc[-1]), 1)

    # Swing-pivot CVD divergence over last 12 bars vs prior half
    div_flag = "NONE"
    if len(df) >= 8:
        half = len(df) // 2
        p1_hi, p2_hi = float(df["high"].iloc[:half].max()), float(df["high"].iloc[half:].max())
        c1_hi, c2_hi = float(cvd.iloc[:half].max()), float(cvd.iloc[half:].max())
        p1_lo, p2_lo = float(df["low"].iloc[:half].min()), float(df["low"].iloc[half:].min())
        c1_lo, c2_lo = float(cvd.iloc[:half].min()), float(cvd.iloc[half:].min())
        if p2_hi > p1_hi and c2_hi < c1_hi:
            div_flag = "BEARISH_DIV"
        elif p2_lo < p1_lo and c2_lo > c1_lo:
            div_flag = "BULLISH_DIV"

    # Passive Absorption (Effort vs Result on latest bar)
    vols = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0)
    ranges = (df["high"] - df["low"]).clip(lower=0.05)
    avg_vol = float(vols.tail(20).mean()) if float(vols.tail(20).mean()) > 0 else 1.0
    avg_rng = float(ranges.tail(14).mean()) if float(ranges.tail(14).mean()) > 0 else 1.0
    vol_ratio = float(vols.iloc[-1]) / avg_vol
    rng_ratio = float(ranges.iloc[-1]) / avg_rng
    effort_result = round(vol_ratio / max(rng_ratio, 0.15), 2)

    detected_level = None
    if vol_ratio >= 2.0 and rng_ratio <= 0.65:
        last_close = float(df["close"].iloc[-1])
        detected_level = "INTRADAY_ZONE"
        if key_level_prices:
            tol = max(avg_rng * 0.75, last_close * 0.0015)
            for lvl_name, lvl_px in key_level_prices.items():
                if lvl_px is not None and abs(last_close - float(lvl_px)) <= tol:
                    detected_level = lvl_name
                    break

    # Synthetic Stacked Imbalance: 3 consecutive strong directional bars with high delta ratio
    stacked_detected = False
    stacked_dir = None
    stacked_zone = None
    if len(df) >= 3:
        tail3 = df.tail(3)
        d3 = deltas.tail(3)
        v3 = vols.tail(3).replace(0, np.nan)
        ratios3 = (d3 / v3).fillna(0.0)
        if (ratios3 >= 0.55).all() and float(tail3["close"].iloc[-1]) > float(tail3["open"].iloc[0]):
            stacked_detected = True
            stacked_dir = "BUY_STACK"
            stacked_zone = [round(float(tail3["low"].min()), 2), round(float(tail3["high"].max()), 2)]
        elif (ratios3 <= -0.55).all() and float(tail3["close"].iloc[-1]) < float(tail3["open"].iloc[0]):
            stacked_detected = True
            stacked_dir = "SELL_STACK"
            stacked_zone = [round(float(tail3["low"].min()), 2), round(float(tail3["high"].max()), 2)]

    # Futures OI-Price Quadrant
    oi_quad = "NEUTRAL"
    if "oi" in df.columns:
        oi_s = pd.to_numeric(df["oi"], errors="coerce").fillna(0.0)
        if len(oi_s) >= 2 and float(oi_s.iloc[0]) > 0:
            dp = float(df["close"].iloc[-1] - df["close"].iloc[0])
            doi = float(oi_s.iloc[-1] - oi_s.iloc[0])
            if dp > 0 and doi > 0:
                oi_quad = "LONG_BUILDUP"
            elif dp > 0 and doi < 0:
                oi_quad = "SHORT_COVERING"
            elif dp < 0 and doi > 0:
                oi_quad = "SHORT_BUILDUP"
            elif dp < 0 and doi < 0:
                oi_quad = "LONG_UNWINDING"

    return {
        "cvd_proxy": {"value": cvd_val, "divergence_flag": div_flag, "method": "OHLCV_5M_PROXY"},
        "absorption": {"effort_result_ratio": effort_result, "detected_at_level": detected_level},
        "stacked_imbalance": {
            "detected": stacked_detected,
            "direction": stacked_dir,
            "origin_zone": stacked_zone,
        },
        "ofi_5": {"active": ofi_active, "value": round(float(ofi_5_val), 3) if ofi_5_val is not None else None},
        "oi_quadrant": oi_quad,
    }


def compute_straddle_vwap_router(
    option_chain: List[Dict[str, Any]],
    spot_ltp: float,
    strike_step: int = 50,
    quotes: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Compute S12 ATM Straddle Premium vs Session-Anchored Straddle VWAP proxy."""
    if not option_chain or spot_ltp <= 0:
        return {
            "atm_strike": None,
            "straddle_ltp": None,
            "straddle_vwap": None,
            "status": "UNAVAILABLE",
            "atm_shift_count": 0,
        }

    atm_strike = int(round(spot_ltp / strike_step) * strike_step)
    row = min(option_chain, key=lambda r: abs(float(r.get("strike_price", 0)) - atm_strike))
    strike = int(float(row.get("strike_price", atm_strike)))
    ce = row.get("call_options", {}) or {}
    pe = row.get("put_options", {}) or {}
    ce_md = ce.get("market_data", {}) or {}
    pe_md = pe.get("market_data", {}) or {}

    ce_ltp = float(ce_md.get("ltp") or 0.0)
    pe_ltp = float(pe_md.get("ltp") or 0.0)
    straddle_ltp = round(ce_ltp + pe_ltp, 2) if (ce_ltp > 0 and pe_ltp > 0) else None

    # Use live quote average_price (session ATP / VWAP proxy) when available, else close_price proxy
    ce_key = ce.get("instrument_key")
    pe_key = pe.get("instrument_key")
    ce_vwap = 0.0
    pe_vwap = 0.0
    if quotes and ce_key in quotes and pe_key in quotes:
        ce_vwap = float(quotes[ce_key].get("average_price") or 0.0)
        pe_vwap = float(quotes[pe_key].get("average_price") or 0.0)
    if ce_vwap <= 0 or pe_vwap <= 0:
        ce_vwap = float(ce_md.get("close_price") or ce_ltp)
        pe_vwap = float(pe_md.get("close_price") or pe_ltp)

    straddle_vwap = round(ce_vwap + pe_vwap, 2) if (ce_vwap > 0 and pe_vwap > 0) else None
    status = "NEUTRAL"
    if straddle_ltp is not None and straddle_vwap is not None:
        if straddle_ltp < straddle_vwap * 0.995:
            status = "BELOW_VWAP_DECAY"
        elif straddle_ltp > straddle_vwap * 1.005:
            status = "ABOVE_VWAP_EXPANSION"
        else:
            status = "AT_VWAP_CONTESTED"

    return {
        "atm_strike": strike,
        "straddle_ltp": straddle_ltp,
        "straddle_vwap": straddle_vwap,
        "status": status,
        "atm_shift_count": 0,
    }


def detect_heavyweight_smt(
    index_chg_pct: float,
    heavyweight_rows: List[Dict[str, Any]],
    index_orb_status: str,
    peer_index_orb_status: Optional[str] = None,
) -> Dict[str, str]:
    """Detect S13 Inter-Market SMT (NIFTY vs BANK NIFTY) & Heavyweight Leader-Laggard Traps."""
    smt_peer = "ALIGNED"
    if peer_index_orb_status:
        if index_orb_status == "BELOW_ORL" and peer_index_orb_status in ("INSIDE_ORB", "ABOVE_ORH"):
            smt_peer = "PEER_STRONGER_DIVERGENCE"
        elif index_orb_status == "ABOVE_ORH" and peer_index_orb_status in ("INSIDE_ORB", "BELOW_ORL"):
            smt_peer = "PEER_WEAKER_DIVERGENCE"

    smt_hw = "ALIGNED"
    top_leaders = [h for h in heavyweight_rows if h.get("symbol") in ("HDFCBANK", "RELIANCE", "ICICIBANK")]
    if top_leaders:
        neg_leaders = sum(1 for h in top_leaders if float(h.get("chg_pct", 0.0)) < -0.15)
        pos_leaders = sum(1 for h in top_leaders if float(h.get("chg_pct", 0.0)) > 0.15)
        if index_chg_pct > 0.15 and neg_leaders >= 2:
            smt_hw = "HEAVYWEIGHT_BEARISH_TRAP"
        elif index_chg_pct < -0.15 and pos_leaders >= 2:
            smt_hw = "HEAVYWEIGHT_BULLISH_TRAP"
        elif index_chg_pct < -0.15 and neg_leaders >= 2:
            smt_hw = "ALIGNED_BEARISH"
        elif index_chg_pct > 0.15 and pos_leaders >= 2:
            smt_hw = "ALIGNED_BULLISH"

    return {
        "smt_index_vs_peer": smt_peer,
        "smt_index_vs_heavyweights": smt_hw,
    }
