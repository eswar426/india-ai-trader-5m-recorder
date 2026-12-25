#!/usr/bin/env python3
"""CLI Entrypoint for India AI-Trader Live Upstox 5m Snapshot Recorder.

Usage:
  python3 record_snapshots.py --once                                          # Capture 1 live snapshot immediately
  python3 record_snapshots.py --loop --interval 300 --start 09:15 --end 12:15 # Morning 5m block
  python3 record_snapshots.py --loop --interval 300 --start 12:20 --end 15:20 # Afternoon 5m block
  python3 record_snapshots.py --inspect 2026-12-28                            # Summarize a recorded archive
  python3 record_snapshots.py --dry-run                                       # Offline mock capture & gzip check
"""
from __future__ import annotations

import argparse
import datetime
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from data.holidays import get_holiday_name, is_trading_day
from data.snapshot_recorder import (
    IST,
    LiveSnapshotRecorder,
    append_snapshot_gz,
    build_index_snapshot,
    load_session_snapshots,
    snapshot_file_for_date,
)


def _parse_hm(text: str) -> tuple[int, int]:
    parts = text.strip().split(":")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError(f"Expected HH:MM, got {text!r}")
    h, m = int(parts[0]), int(parts[1])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise argparse.ArgumentTypeError(f"Invalid HH:MM time: {text!r}")
    return (h, m)


def _run_dry_run() -> int:
    """Verify full snapshot schema + gzip round-trip offline without Upstox token."""
    snap = build_index_snapshot(
        display_name="NIFTY 50",
        strike_step=50,
        session_date=datetime.date(2026, 12, 24),
        spot_quote={"last_price": 24180.0, "ohlc": {"open": 24120.0, "high": 24210.0, "low": 24090.0, "close": 24095.0}},
        futures_meta={"futures_symbol": "NIFTY FUT 29 DEC 26", "futures_key": "NSE_FO|58875", "expiry_date": "2026-12-29", "dte": 5},
        futures_quote={
            "last_price": 24220.0,
            "volume": 4850000,
            "oi": 12850000,
            "average_price": 24195.0,
            "ohlc": {"open": 24160.0, "high": 24245.0, "low": 24130.0, "close": 24140.0},
            "depth": {
                "buy": [{"price": 24219.5, "quantity": 1200}, {"price": 24219.0, "quantity": 900}],
                "sell": [{"price": 24220.5, "quantity": 600}, {"price": 24221.0, "quantity": 500}],
            },
        },
        futures_5m_df=None,
        option_expiry="2026-12-29",
        option_chain=[],
        option_quotes={},
        sectors_cfg={},
        heavyweights_cfg={},
        all_quotes={},
    )
    record = {
        "schema_version": "1.0",
        "timestamp_ist": "2026-12-24 10:15:00 IST",
        "session_date": "2026-12-24",
        "india_vix": 13.8,
        "indices": {"NIFTY 50": snap},
    }
    with tempfile.TemporaryDirectory() as td:
        gz = Path(td) / "2026-12-24_snapshots.jsonl.gz"
        append_snapshot_gz(gz, record)
        loaded = load_session_snapshots(gz)
        assert len(loaded) == 1
        assert loaded[0]["indices"]["NIFTY 50"]["orderbook_ofi5"]["ofi_5"] > 0
        print(
            f"DRY-RUN OK | gzip_bytes={gz.stat().st_size} | "
            f"NIFTY_basis={loaded[0]['indices']['NIFTY 50']['futures']['basis_pts']} | "
            f"OFI5={loaded[0]['indices']['NIFTY 50']['orderbook_ofi5']['ofi_5']}"
        )
    return 0


def _inspect_date(date_str: str, block_tag: str = "") -> int:
    d = datetime.date.fromisoformat(date_str)
    p = snapshot_file_for_date(ROOT, d, block_tag=block_tag)
    if not p.exists():
        print(f"No snapshot archive found for {date_str} (tag={block_tag or 'full'}).")
        return 1
    rows = load_session_snapshots(p)
    size_kb = round(p.stat().st_size / 1024.0, 1)
    if not rows:
        print(f"Archive for {date_str} is empty ({size_kb} KB).")
        return 0
    idxs = sorted(rows[0].get("indices", {}).keys())
    print(
        f"Date: {date_str} | Ticks: {len(rows)} | Window: {rows[0]['timestamp_ist']} -> {rows[-1]['timestamp_ist']} | "
        f"Indices: {', '.join(idxs)} | Size: {size_kb} KB"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="India AI-Trader Live Upstox 5m Snapshot Recorder")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="Capture one live snapshot immediately")
    mode.add_argument("--loop", action="store_true", help="Continuously record during specified IST window")
    mode.add_argument("--inspect", metavar="YYYY-MM-DD", help="Inspect a recorded daily .jsonl.gz snapshot archive")
    mode.add_argument("--dry-run", action="store_true", help="Run offline schema + gzip round-trip check")
    parser.add_argument("--interval", type=int, default=300, help="Polling interval in seconds for --loop (default: 300)")
    parser.add_argument("--start", type=_parse_hm, default=(9, 15), help="Window start in IST HH:MM (default: 09:15)")
    parser.add_argument("--end", type=_parse_hm, default=(15, 20), help="Window end in IST HH:MM (default: 15:20)")
    parser.add_argument("--block-tag", default="", help="Optional filename tag (e.g. morning, afternoon)")
    parser.add_argument("--force", action="store_true", help="Run even on holidays/weekends (for testing)")
    args = parser.parse_args()

    if args.dry_run:
        return _run_dry_run()
    if args.inspect:
        return _inspect_date(args.inspect, block_tag=args.block_tag)

    today_ist = datetime.datetime.now(IST).date()
    if not args.force and not is_trading_day(today_ist):
        hol = get_holiday_name(today_ist) or "Weekend/Market Holiday"
        print(f"SKIPPED: {today_ist.isoformat()} is not a trading day ({hol}).")
        return 0

    rec = LiveSnapshotRecorder(ROOT, block_tag=args.block_tag)
    if args.once:
        snap = rec.capture_once(write_to_disk=True)
        print(f"Captured snapshot at {snap['timestamp_ist']} | VIX={snap['india_vix']} | Indices={list(snap['indices'].keys())}")
        return 0

    rec.run_market_hours_loop(
        interval_sec=args.interval,
        start_hm=args.start,
        end_hm=args.end,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
