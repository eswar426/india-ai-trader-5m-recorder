"""Official NSE & BSE Trading Holiday Calendar (Dec 2026 - Dec 2027).
Source: NSE Circular NSE/FAOP/78112 (Dec 22, 2026) & NIFTY Indices Holiday Calendar.
"""
from __future__ import annotations

import datetime
from typing import Dict, Optional

NSE_BSE_HOLIDAYS: Dict[str, str] = {
    "2026-12-25": "Christmas",
    "2027-01-26": "Republic Day",
    "2027-03-10": "Eid-Ul-Fitr (Ramzan Eid)",
    "2027-03-22": "Holi",
    "2027-03-26": "Good Friday",
    "2027-04-14": "Dr. Baba Saheb Ambedkar Jayanti",
    "2027-04-15": "Shri Ram Navami",
    "2027-04-19": "Shri Mahavir Jayanti",
    "2027-05-17": "Bakri Eid",
    "2027-06-16": "Moharram",
    "2027-10-29": "Diwali-Laxmi Pujan (Muhurat Trading Only)",
}


def get_holiday_name(d: datetime.date) -> Optional[str]:
    return NSE_BSE_HOLIDAYS.get(d.strftime("%Y-%m-%d"))


def is_trading_day(d: datetime.date) -> bool:
    if d.weekday() >= 5:  # Sat=5, Sun=6
        return False
    return d.strftime("%Y-%m-%d") not in NSE_BSE_HOLIDAYS


def next_trading_day(d: datetime.date) -> datetime.date:
    cur = d + datetime.timedelta(days=1)
    while not is_trading_day(cur):
        cur += datetime.timedelta(days=1)
    return cur
