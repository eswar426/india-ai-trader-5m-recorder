"""Agent 3 (v2.0): Index-Aware Sectoral Breadth & Heavyweight Alignment Agent.
Uses Banking-specific sectors and top-5 bank constituents for BANK NIFTY, and
full 8-sector + 11-heavyweight NSE weights for NIFTY 50 and SENSEX.
"""
from __future__ import annotations

from typing import Any, Dict, List

from agents.base import AgentReport


class BreadthAgent:
    NAME = "Sectoral Breadth & Heavyweight Agent"

    def analyze(
        self,
        symbol: str,
        sectors_cfg: Dict[str, str],
        heavyweights_cfg: Dict[str, Dict[str, Any]],
        quotes: Dict[str, Dict[str, Any]],
    ) -> AgentReport:
        sector_perf: Dict[str, float] = {}
        for name, ikey in sectors_cfg.items():
            q = quotes.get(ikey)
            if not q:
                continue
            ltp = float(q.get("last_price") or 0)
            net = float(q.get("net_change") or 0)
            prev_close = ltp - net
            pct = (net / prev_close * 100.0) if prev_close else 0.0
            sector_perf[name] = round(pct, 2)

        hw_perf: Dict[str, float] = {}
        weighted_sum = 0.0
        total_weight = 0.0
        hw_up = 0
        hw_down = 0

        for name, meta in heavyweights_cfg.items():
            q = quotes.get(meta["key"])
            if not q:
                continue
            ltp = float(q.get("last_price") or 0)
            net = float(q.get("net_change") or 0)
            prev_close = ltp - net
            pct = (net / prev_close * 100.0) if prev_close else 0.0
            hw_perf[name] = round(pct, 2)
            w = float(meta["weight"])
            weighted_sum += pct * w
            total_weight += w
            if pct > 0.10:
                hw_up += 1
            elif pct < -0.10:
                hw_down += 1

        weighted_avg_pct = (weighted_sum / total_weight) if total_weight else 0.0
        sec_up = sum(1 for v in sector_perf.values() if v > 0.10)
        sec_down = sum(1 for v in sector_perf.values() if v < -0.10)
        total_sec = max(1, len(sector_perf))
        total_hw = max(1, len(hw_perf))

        sec_breadth_score = ((sec_up - sec_down) / total_sec) * 45.0
        hw_breadth_score = ((hw_up - hw_down) / total_hw) * 35.0
        weighted_mom_score = max(-20.0, min(20.0, weighted_avg_pct * 25.0))
        score = max(-100.0, min(100.0, sec_breadth_score + hw_breadth_score + weighted_mom_score))

        bias = "BULLISH" if score >= 20 else ("BEARISH" if score <= -20 else "NEUTRAL")
        confidence = min(90.0, 45.0 + abs(score) * 0.45)

        signals: List[str] = []
        warnings: List[str] = []

        if sector_perf:
            top_sec = max(sector_perf.items(), key=lambda x: x[1])
            bot_sec = min(sector_perf.items(), key=lambda x: x[1])
            signals.append(f"Sectors ({len(sector_perf)}): {sec_up} green / {sec_down} red | Leader: {top_sec[0]} ({top_sec[1]:+.2f}%), Laggard: {bot_sec[0]} ({bot_sec[1]:+.2f}%)")

        if hw_perf:
            signals.append(f"Heavyweights ({len(hw_perf)}): {hw_up} up / {hw_down} down (weighted {weighted_avg_pct:+.2f}%)")

        if "Nifty IT" in sector_perf and "Nifty Bank" in sector_perf:
            bank_pct = sector_perf["Nifty Bank"]
            it_pct = sector_perf["Nifty IT"]
            if (bank_pct > 0.4 and it_pct < -0.4) or (bank_pct < -0.4 and it_pct > 0.4):
                warnings.append(f"Bank ({bank_pct:+.2f}%) vs IT ({it_pct:+.2f}%) divergence — elevated chop risk")

        scope = "Bank-Specific" if "BANK" in symbol.upper() else "Broad Market"
        summary = (
            f"{scope} Breadth {bias} ({score:+.1f}): {sec_up}/{len(sector_perf)} sectors green, "
            f"{hw_up}/{len(hw_perf)} heavyweights green (wtd {weighted_avg_pct:+.2f}%)."
        )

        return AgentReport(
            agent_name=self.NAME,
            symbol=symbol,
            bias=bias,
            score=round(score, 1),
            confidence=round(confidence, 1),
            summary=summary,
            metrics={
                "scope": scope,
                "sectors_green": sec_up,
                "sectors_red": sec_down,
                "heavyweights_green": hw_up,
                "heavyweights_red": hw_down,
                "weighted_hw_pct": round(weighted_avg_pct, 3),
                "sector_perf": sector_perf,
                "heavyweight_perf": hw_perf,
            },
            signals=signals,
            warnings=warnings,
        )
