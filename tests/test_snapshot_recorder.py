#!/usr/bin/env python3
"""Unit tests for India AI-Trader Live Upstox 5m Snapshot Recorder."""
from __future__ import annotations

import datetime
import sys
import tempfile
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from data.snapshot_recorder import (
    append_snapshot_gz,
    build_index_snapshot,
    compute_ofi5_from_depth,
    extract_near_atm_strikes,
    load_session_snapshots,
)


def _mock_option_chain(spot: float = 24200.0) -> list[dict]:
    chain = []
    for k in range(23900, 24550, 50):
        chain.append({
            "strike_price": float(k),
            "expiry": "2026-12-29",
            "call_options": {
                "instrument_key": f"NSE_FO|CE_{k}",
                "market_data": {"ltp": max(5.0, spot - k + 110.0), "oi": 500000 + (k - 23900) * 100, "volume": 120000, "bid_price": 109.5, "ask_price": 110.5},
                "option_greeks": {"iv": 13.5, "delta": 0.52 if k == 24200 else 0.4, "gamma": 0.0012},
            },
            "put_options": {
                "instrument_key": f"NSE_FO|PE_{k}",
                "market_data": {"ltp": max(5.0, k - spot + 105.0), "oi": 600000 + (24500 - k) * 100, "volume": 110000, "bid_price": 104.5, "ask_price": 105.5},
                "option_greeks": {"iv": 14.0, "delta": -0.48 if k == 24200 else -0.4, "gamma": 0.0012},
            },
        })
    return chain


def test_ofi5_depth_math() -> None:
    bull_q = {
        "depth": {
            "buy": [{"price": 24200.0, "quantity": 1000}, {"price": 24199.5, "quantity": 500}],
            "sell": [{"price": 24201.0, "quantity": 500}],
        }
    }
    res = compute_ofi5_from_depth(bull_q)
    assert res["active"] is True
    assert res["ofi_5"] == 0.5  # (1500 - 500) / 2000
    assert res["spread_pts"] == 1.0

    empty = compute_ofi5_from_depth({})
    assert empty["active"] is False and empty["ofi_5"] is None


def test_near_atm_strike_extraction() -> None:
    chain = _mock_option_chain(24200.0)
    window = extract_near_atm_strikes(chain, 24200.0, num_strikes_each_side=5)
    assert len(window) == 11  # ATM +/- 5 strikes
    assert window[0]["strike"] == 23950.0
    assert window[-1]["strike"] == 24450.0
    assert window[5]["strike"] == 24200.0


def test_build_snapshot_and_gzip_multi_append() -> None:
    chain = _mock_option_chain(24200.0)
    opt_quotes = {
        "NSE_FO|CE_24200": {"last_price": 110.0, "average_price": 120.0},
        "NSE_FO|PE_24200": {"last_price": 105.0, "average_price": 115.0},
    }
    fut_df = pd.DataFrame([
        {"timestamp": "2026-12-24 10:15:00", "open": 24230.0, "high": 24250.0, "low": 24220.0, "close": 24242.0, "volume": 85000, "oi": 12850000}
    ])
    all_q = {
        "NSE_EQ|HDFC": {"last_price": 1720.0, "ohlc": {"close": 1700.0}, "net_change": 20.0},
        "NSE_EQ|RELIANCE": {"last_price": 1280.0, "ohlc": {"close": 1290.0}, "net_change": -10.0},
    }
    snap = build_index_snapshot(
        display_name="NIFTY 50",
        strike_step=50,
        session_date=datetime.date(2026, 12, 24),
        spot_quote={"last_price": 24200.0, "ohlc": {"open": 24150.0, "high": 24220.0, "low": 24130.0, "close": 24100.0}},
        futures_meta={"futures_symbol": "NIFTY FUT 29 DEC 26", "futures_key": "NSE_FO|58875", "expiry_date": "2026-12-29", "dte": 5},
        futures_quote={
            "last_price": 24242.0,
            "volume": 5100000,
            "oi": 12850000,
            "average_price": 24210.0,
            "ohlc": {"open": 24190.0, "high": 24255.0, "low": 24170.0, "close": 24145.0},
            "depth": {
                "buy": [{"price": 24241.5, "quantity": 900}],
                "sell": [{"price": 24242.5, "quantity": 300}],
            },
        },
        futures_5m_df=fut_df,
        option_expiry="2026-12-29",
        option_chain=chain,
        option_quotes=opt_quotes,
        sectors_cfg={},
        heavyweights_cfg={"HDFCBANK": {"key": "NSE_EQ|HDFC", "weight": 12.0}, "RELIANCE": {"key": "NSE_EQ|RELIANCE", "weight": 9.5}},
        all_quotes=all_q,
    )

    assert snap["futures"]["basis_pts"] == 42.0
    assert snap["futures"]["last_5m_bar"]["oi"] == 12850000.0
    assert snap["orderbook_ofi5"]["ofi_5"] == 0.5
    assert snap["options_chain"]["dte"] == 5
    assert snap["options_chain"]["straddle_ltp"] == 215.0
    assert snap["options_chain"]["straddle_vwap"] == 235.0
    assert snap["options_chain"]["straddle_status"] == "BELOW_VWAP_DECAY"
    assert len(snap["options_chain"]["near_atm_strikes"]) == 11
    assert snap["breadth_heavyweights"]["heavyweights_green"] == 1
    assert snap["breadth_heavyweights"]["heavyweights_red"] == 1

    # Verify multi-append gzip round-trip
    with tempfile.TemporaryDirectory() as td:
        gz_path = Path(td) / "2026-12-24_snapshots.jsonl.gz"
        append_snapshot_gz(gz_path, {"timestamp_ist": "2026-12-24 10:15:00 IST", "indices": {"NIFTY 50": snap}})
        append_snapshot_gz(gz_path, {"timestamp_ist": "2026-12-24 10:20:00 IST", "indices": {"NIFTY 50": snap}})
        rows = load_session_snapshots(gz_path)
        assert len(rows) == 2
        assert rows[0]["timestamp_ist"] == "2026-12-24 10:15:00 IST"
        assert rows[1]["timestamp_ist"] == "2026-12-24 10:20:00 IST"


if __name__ == "__main__":
    test_ofi5_depth_math()
    test_near_atm_strike_extraction()
    test_build_snapshot_and_gzip_multi_append()
    print("ALL 3 SNAPSHOT RECORDER TESTS PASSED (OFI-5, near-ATM options slice, gzip multi-append).")
