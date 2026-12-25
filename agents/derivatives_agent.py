"""Agent 2 (v2.1 — Phase 2A): Options, Derivatives Flow & Dealer GEX Agent.

Upgrades over v2.0:
- Live Dealer Gamma Exposure (GEX in ₹ Cr per 1% move) across near-ATM strikes using Upstox gamma × OI_shares.
- Automated Gamma Flip level estimation, Positive/Negative GEX walls, and Long-Gamma vs Short-Gamma regime classification.
- Option Bid-Ask Spread % liquidity filter (default max 1.5%) on ATM & ITM reference strikes.
- Preserves exact DTE tracking and 0-DTE / Expiry-Eve Gamma & Pinning warnings.
"""
from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional

from agents.base import AgentReport

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def _calc_spread_pct(bid: float, ask: float, ltp: float) -> Optional[float]:
    if bid > 0 and ask >= bid:
        mid = (bid + ask) / 2.0
        if mid > 0:
            return round(((ask - bid) / mid) * 100.0, 2)
    return None


def _estimate_gamma_flip(near_strikes: List[Dict[str, Any]], spot: float) -> Optional[float]:
    """Estimate Gamma Flip strike where cumulative net GEX (or local per-strike net GEX) crosses zero.

    Uses signed per-strike net GEX sorted by strike and locates the zero-crossing closest to spot.
    """
    ordered = sorted(near_strikes, key=lambda x: x["strike"])
    if len(ordered) < 2:
        return None

    # First check cumulative net GEX zero-crossing (standard dealer profile)
    cum = 0.0
    cum_points: List[tuple[float, float]] = []
    for s in ordered:
        cum += s["net_gex_cr"]
        cum_points.append((s["strike"], cum))

    crossings: List[float] = []
    for (k1, v1), (k2, v2) in zip(cum_points, cum_points[1:]):
        if v1 == 0:
            crossings.append(k1)
        elif (v1 < 0 < v2) or (v1 > 0 > v2):
            frac = abs(v1) / (abs(v1) + abs(v2))
            crossings.append(round(k1 + frac * (k2 - k1), 1))

    if crossings:
        return min(crossings, key=lambda k: abs(k - spot))

    # Fallback: per-strike net GEX sign change closest to spot
    local_crossings: List[float] = []
    for s1, s2 in zip(ordered, ordered[1:]):
        v1, v2 = s1["net_gex_cr"], s2["net_gex_cr"]
        if (v1 < 0 < v2) or (v1 > 0 > v2):
            frac = abs(v1) / (abs(v1) + abs(v2))
            local_crossings.append(round(s1["strike"] + frac * (s2["strike"] - s1["strike"]), 1))
    if local_crossings:
        return min(local_crossings, key=lambda k: abs(k - spot))
    return None


class DerivativesAgent:
    NAME = "Derivatives, Option Chain & GEX Agent"

    def analyze(
        self,
        symbol: str,
        expiry: Optional[str],
        chain: List[Dict[str, Any]],
        strike_step: int = 50,
        max_option_spread_pct: float = 1.5,
    ) -> AgentReport:
        if not chain or not expiry:
            return AgentReport(
                agent_name=self.NAME,
                symbol=symbol,
                bias="NEUTRAL",
                score=0.0,
                confidence=25.0,
                summary=f"No active option chain data returned for {symbol}.",
            )

        spot = float(chain[0].get("underlying_spot_price") or 0.0)
        if spot <= 0:
            return AgentReport(
                agent_name=self.NAME,
                symbol=symbol,
                bias="NEUTRAL",
                score=0.0,
                confidence=25.0,
                summary=f"Invalid spot price in {symbol} option chain.",
            )

        now_ist = datetime.datetime.now(IST)
        exp_date = datetime.date.fromisoformat(expiry)
        dte = (exp_date - now_ist.date()).days
        is_expiry_day = (dte == 0)
        is_expiry_eve = (dte == 1 and now_ist.hour >= 15)

        tot_ce_oi = 0.0
        tot_pe_oi = 0.0
        tot_ce_chg = 0.0
        tot_pe_chg = 0.0
        strikes_data: List[Dict[str, Any]] = []

        # Upstox `oi` is already in underlying share units (verified on live NIFTY/SENSEX/BANKNIFTY masters)
        gex_scale = (spot * spot * 0.01) / 1e7  # converts (gamma * oi_shares) -> ₹ Cr per 1% spot move

        for row in chain:
            k = float(row.get("strike_price") or 0)
            cm = row.get("call_options", {}).get("market_data", {}) or {}
            cg = row.get("call_options", {}).get("option_greeks", {}) or {}
            pm = row.get("put_options", {}).get("market_data", {}) or {}
            pg = row.get("put_options", {}).get("option_greeks", {}) or {}

            ce_oi = float(cm.get("oi") or 0)
            pe_oi = float(pm.get("oi") or 0)
            ce_prev = float(cm.get("prev_oi") or 0)
            pe_prev = float(pm.get("prev_oi") or 0)
            ce_chg = ce_oi - ce_prev
            pe_chg = pe_oi - pe_prev

            ce_gamma = float(cg.get("gamma") or 0)
            pe_gamma = float(pg.get("gamma") or 0)
            call_gex_cr = gex_scale * ce_gamma * ce_oi
            put_gex_cr = -gex_scale * pe_gamma * pe_oi
            net_gex_cr = call_gex_cr + put_gex_cr

            ce_ltp = float(cm.get("ltp") or 0)
            pe_ltp = float(pm.get("ltp") or 0)
            ce_bid = float(cm.get("bid_price") or 0)
            ce_ask = float(cm.get("ask_price") or 0)
            pe_bid = float(pm.get("bid_price") or 0)
            pe_ask = float(pm.get("ask_price") or 0)

            tot_ce_oi += ce_oi
            tot_pe_oi += pe_oi
            tot_ce_chg += ce_chg
            tot_pe_chg += pe_chg

            strikes_data.append({
                "strike": k,
                "ce_ltp": ce_ltp,
                "pe_ltp": pe_ltp,
                "ce_oi": ce_oi,
                "pe_oi": pe_oi,
                "ce_chg": ce_chg,
                "pe_chg": pe_chg,
                "ce_delta": float(cg.get("delta") or 0),
                "pe_delta": float(pg.get("delta") or 0),
                "ce_gamma": ce_gamma,
                "pe_gamma": pe_gamma,
                "ce_iv": float(cg.get("iv") or 0),
                "pe_iv": float(pg.get("iv") or 0),
                "ce_theta": float(cg.get("theta") or 0),
                "pe_theta": float(pg.get("theta") or 0),
                "ce_spread_pct": _calc_spread_pct(ce_bid, ce_ask, ce_ltp),
                "pe_spread_pct": _calc_spread_pct(pe_bid, pe_ask, pe_ltp),
                "call_gex_cr": call_gex_cr,
                "put_gex_cr": put_gex_cr,
                "net_gex_cr": net_gex_cr,
            })

        pcr = tot_pe_oi / max(1.0, tot_ce_oi)
        near = [s for s in strikes_data if abs(s["strike"] - spot) <= strike_step * 12] or strikes_data

        ce_candidates = [s for s in near if s["strike"] >= spot - strike_step]
        pe_candidates = [s for s in near if s["strike"] <= spot + strike_step]
        ce_wall = max(ce_candidates or near, key=lambda x: x["ce_oi"])
        pe_wall = max(pe_candidates or near, key=lambda x: x["pe_oi"])

        # Dealer GEX aggregation (near-ATM ±12 strikes)
        net_gex_cr = round(sum(s["net_gex_cr"] for s in near), 1)
        call_gex_total_cr = round(sum(s["call_gex_cr"] for s in near), 1)
        put_gex_total_cr = round(sum(s["put_gex_cr"] for s in near), 1)
        gamma_regime = "LONG_GAMMA_PINNING" if net_gex_cr >= 0 else "SHORT_GAMMA_AMPLIFYING"
        gamma_flip = _estimate_gamma_flip(near, spot)
        pos_gex_wall = max(near, key=lambda x: x["net_gex_cr"])
        neg_gex_wall = min(near, key=lambda x: x["net_gex_cr"])

        atm = min(near, key=lambda x: abs(x["strike"] - spot))
        straddle = atm["ce_ltp"] + atm["pe_ltp"]
        implied_move_pct = (straddle / spot * 100.0) if spot else 0.0
        atm_iv = (atm["ce_iv"] + atm["pe_iv"]) / 2.0

        def pain_at(px: float) -> float:
            total = 0.0
            for s in near:
                if px > s["strike"]:
                    total += (px - s["strike"]) * s["ce_oi"]
                elif px < s["strike"]:
                    total += (s["strike"] - px) * s["pe_oi"]
            return total

        max_pain = min(near, key=lambda s: pain_at(s["strike"]))["strike"]

        # On 0-DTE / expiry eve, step 2 strikes ITM for Delta >= 0.60
        itm_steps = 2 if (is_expiry_day or is_expiry_eve) else 1
        itm_ce = min(near, key=lambda x: abs(x["strike"] - (atm["strike"] - strike_step * itm_steps)))
        itm_pe = min(near, key=lambda x: abs(x["strike"] - (atm["strike"] + strike_step * itm_steps)))

        ce_sp = itm_ce["ce_spread_pct"]
        pe_sp = itm_pe["pe_spread_pct"]
        ce_spread_ok = True if ce_sp is None else (ce_sp <= max_option_spread_pct)
        pe_spread_ok = True if pe_sp is None else (pe_sp <= max_option_spread_pct)

        score = 0.0
        signals: List[str] = []
        warnings: List[str] = []

        if pcr >= 1.15:
            score += 30
            signals.append(f"Bullish PCR ({pcr:.2f}) — Put writers dominating support")
        elif pcr >= 0.95:
            score += 12
            signals.append(f"Balanced-bullish PCR ({pcr:.2f})")
        elif pcr <= 0.72:
            score -= 30
            signals.append(f"Bearish PCR ({pcr:.2f}) — Heavy Call-writing ceiling")
        elif pcr <= 0.85:
            score -= 15
            signals.append(f"Mildly bearish PCR ({pcr:.2f})")

        if pcr < 0.60:
            warnings.append(f"Extreme low PCR ({pcr:.2f}) — short-covering squeeze risk")
        elif pcr > 1.45:
            warnings.append(f"Overheated PCR ({pcr:.2f}) — mean-reversion flush risk")

        if tot_pe_chg > tot_ce_chg * 1.25 and tot_pe_chg > 0:
            score += 30
        elif tot_ce_chg > tot_pe_chg * 1.25 and tot_ce_chg > 0:
            score -= 30
        elif tot_ce_chg < 0 and tot_pe_chg > 0:
            score += 35
        elif tot_pe_chg < 0 and tot_ce_chg > 0:
            score -= 35

        if max_pain > spot + strike_step:
            score += 10
        elif max_pain < spot - strike_step:
            score -= 10

        # Dealer GEX context signals
        flip_txt = f" | Gamma Flip {gamma_flip:,.1f}" if gamma_flip is not None else ""
        if gamma_regime == "LONG_GAMMA_PINNING":
            signals.append(
                f"Dealer Net GEX {net_gex_cr:+,.1f} Cr ({gamma_regime}{flip_txt}) — "
                f"dealers dampen volatility; pin magnet near {int(pos_gex_wall['strike'])}"
            )
        else:
            signals.append(
                f"Dealer Net GEX {net_gex_cr:+,.1f} Cr ({gamma_regime}{flip_txt}) — "
                f"dealers hedge with trend; breakout moves can accelerate toward {int(neg_gex_wall['strike'])}"
            )

        if not ce_spread_ok:
            warnings.append(
                f"Wide ITM CE ({int(itm_ce['strike'])}) bid-ask spread {ce_sp:.2f}% > {max_option_spread_pct}% cap"
            )
        if not pe_spread_ok:
            warnings.append(
                f"Wide ITM PE ({int(itm_pe['strike'])}) bid-ask spread {pe_sp:.2f}% > {max_option_spread_pct}% cap"
            )

        if is_expiry_day:
            warnings.append(
                f"0-DTE EXPIRY DAY ({expiry}): Extreme theta decay — avoid OTM buys after 13:30 IST; "
                f"watch Max Pain pin at {int(max_pain)}"
            )
        elif is_expiry_eve:
            warnings.append(
                f"EXPIRY TOMORROW ({expiry}): Expect accelerated theta decay and Max Pain gravity near {int(max_pain)}"
            )

        score = max(-100.0, min(100.0, score))
        bias = "BULLISH" if score >= 20 else ("BEARISH" if score <= -20 else "NEUTRAL")
        confidence = min(90.0, 48.0 + abs(score) * 0.42)

        summary = (
            f"{symbol} ({expiry}, DTE={dte}) PCR {pcr:.2f} | Max Pain {int(max_pain)} | "
            f"Net GEX {net_gex_cr:+,.1f} Cr ({gamma_regime}{flip_txt}) | "
            f"Call Wall {int(ce_wall['strike'])} ({ce_wall['ce_oi']/1e5:.1f}L) / "
            f"Put Wall {int(pe_wall['strike'])} ({pe_wall['pe_oi']/1e5:.1f}L) | "
            f"ATM Straddle ₹{straddle:.1f} (±{implied_move_pct:.2f}%)."
        )

        key_levels: Dict[str, float] = {
            "call_wall": float(ce_wall["strike"]),
            "put_wall": float(pe_wall["strike"]),
            "max_pain": float(max_pain),
            "pos_gex_wall": float(pos_gex_wall["strike"]),
            "neg_gex_wall": float(neg_gex_wall["strike"]),
            "straddle_upper": round(spot + straddle, 2),
            "straddle_lower": round(spot - straddle, 2),
        }
        if gamma_flip is not None:
            key_levels["gamma_flip"] = float(gamma_flip)

        return AgentReport(
            agent_name=self.NAME,
            symbol=symbol,
            bias=bias,
            score=round(score, 1),
            confidence=round(confidence, 1),
            summary=summary,
            metrics={
                "expiry": expiry,
                "dte": dte,
                "is_expiry_day": is_expiry_day,
                "is_expiry_eve": is_expiry_eve,
                "spot": round(spot, 2),
                "pcr": round(pcr, 3),
                "tot_ce_oi_lakh": round(tot_ce_oi / 1e5, 2),
                "tot_pe_oi_lakh": round(tot_pe_oi / 1e5, 2),
                "ce_oi_chg_lakh": round(tot_ce_chg / 1e5, 2),
                "pe_oi_chg_lakh": round(tot_pe_chg / 1e5, 2),
                "max_pain": int(max_pain),
                "net_gex_cr": net_gex_cr,
                "call_gex_cr": call_gex_total_cr,
                "put_gex_cr": put_gex_total_cr,
                "gamma_regime": gamma_regime,
                "gamma_flip": gamma_flip,
                "pos_gex_wall": int(pos_gex_wall["strike"]),
                "neg_gex_wall": int(neg_gex_wall["strike"]),
                "atm_strike": int(atm["strike"]),
                "atm_straddle": round(straddle, 2),
                "atm_ce_spread_pct": atm["ce_spread_pct"],
                "atm_pe_spread_pct": atm["pe_spread_pct"],
                "implied_move_pct": round(implied_move_pct, 2),
                "atm_iv": round(atm_iv, 2),
                "max_option_spread_pct": max_option_spread_pct,
                "itm_ce": {
                    "strike": int(itm_ce["strike"]),
                    "type": "CE",
                    "expiry": expiry,
                    "ltp": round(itm_ce["ce_ltp"], 2),
                    "delta": round(itm_ce["ce_delta"], 2),
                    "gamma": round(itm_ce["ce_gamma"], 5),
                    "iv": round(itm_ce["ce_iv"], 2),
                    "oi_lakh": round(itm_ce["ce_oi"] / 1e5, 1),
                    "spread_pct": ce_sp,
                    "spread_ok": ce_spread_ok,
                },
                "itm_pe": {
                    "strike": int(itm_pe["strike"]),
                    "type": "PE",
                    "expiry": expiry,
                    "ltp": round(itm_pe["pe_ltp"], 2),
                    "delta": round(itm_pe["pe_delta"], 2),
                    "gamma": round(itm_pe["pe_gamma"], 5),
                    "iv": round(itm_pe["pe_iv"], 2),
                    "oi_lakh": round(itm_pe["pe_oi"] / 1e5, 1),
                    "spread_pct": pe_sp,
                    "spread_ok": pe_spread_ok,
                },
            },
            key_levels=key_levels,
            signals=signals,
            warnings=warnings,
        )
