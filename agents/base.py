"""Shared data contracts for all India AI-Trader research and signal agents (v2.3 — Phase 4).
Adds Two-Half Auditable Seam (`SignalSeamRecord`) with SHA-256 fingerprinting between
Half 1 (Research & 2-Round Debate) and Half 2 (Deterministic Strategy & Risk Gate).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List


@dataclass
class AgentReport:
    agent_name: str
    symbol: str
    bias: str  # BULLISH | BEARISH | NEUTRAL
    score: float  # -100.0 (max bearish) to +100.0 (max bullish)
    confidence: float  # 0.0 to 100.0
    summary: str
    metrics: Dict[str, Any] = field(default_factory=dict)
    key_levels: Dict[str, float] = field(default_factory=dict)
    signals: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DebateResult:
    symbol: str
    bull_score: float
    bear_score: float
    net_conviction: float  # Final Round 2 net conviction (-100 to +100)
    winner: str  # BULL | BEAR | CONTESTED
    bull_arguments: List[str]
    bear_arguments: List[str]
    trap_risks: List[str]
    synthesis: str
    # Phase 4 extensions (defaults preserve backward compatibility)
    weight_profile: str = "DEFAULT_BALANCED"
    weights_used: Dict[str, float] = field(default_factory=dict)
    round1_net: float = 0.0
    round2_rebuttals: List[str] = field(default_factory=list)
    dissent_ratio: float = 0.0
    dissent_flag: str = "LOW_DISSENT"  # LOW_DISSENT | MODERATE_DISSENT | HIGH_DISSENT

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SignalSeamRecord:
    """Immutable auditable boundary between Half 1 (Research/Debate) and Half 2 (Strategy/Risk)."""
    symbol: str
    timestamp_ist: str
    mode: str
    weight_profile: str
    weights_used: Dict[str, float]
    analyst_scores: Dict[str, float]
    round1_net: float
    round2_net: float
    debate_winner: str
    dissent_flag: str
    trap_count: int
    seam_hash: str = ""

    def __post_init__(self) -> None:
        if not self.seam_hash:
            canonical = json.dumps(
                {
                    "symbol": self.symbol,
                    "timestamp_ist": self.timestamp_ist,
                    "mode": self.mode,
                    "weight_profile": self.weight_profile,
                    "weights_used": self.weights_used,
                    "analyst_scores": self.analyst_scores,
                    "round1_net": self.round1_net,
                    "round2_net": self.round2_net,
                    "debate_winner": self.debate_winner,
                    "dissent_flag": self.dissent_flag,
                    "trap_count": self.trap_count,
                },
                sort_keys=True,
            )
            self.seam_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TradeBlueprint:
    symbol: str
    strategy_name: str
    regime: str
    direction: str  # LONG | SHORT | NO_TRADE
    trigger_condition: str
    entry_zone: str
    entry_ref: float
    stop_loss: float
    target_1: float
    target_2: float
    target_3: float
    risk_points: float
    reward_t1_points: float
    reward_t2_points: float
    rr_t1: float
    rr_t2: float
    optimal_time_window: str
    avoid_time_window: str
    option_suggestion: Dict[str, Any] = field(default_factory=dict)
    alternative_flip_plan: str = ""
    rationale: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class RiskVerdict:
    symbol: str
    status: str  # APPROVED | CONDITIONAL | VETOED
    adjusted_size_pct: int  # 0, 25, 50, 75, 100 (% of standard paper-trade unit)
    checks_passed: List[str]
    checks_failed: List[str]
    risk_notes: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
