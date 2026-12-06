"""Core data types. Everything is immutable so verdicts can be hashed and compared."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Optional


class Speaker(str, Enum):
    AGENT = "agent"
    CUSTOMER = "customer"


class Severity(str, Enum):
    CRITICAL = "critical"   # stop the call now
    HIGH = "high"           # supervisor alert within the call
    MEDIUM = "medium"       # post-call review queue

    @property
    def weight(self) -> float:
        return {"critical": 1.0, "high": 0.6, "medium": 0.3}[self.value]


class Action(str, Enum):
    TERMINATE = "terminate_call"
    ALERT = "alert_supervisor"
    REVIEW = "queue_for_review"
    HUMAN_REVIEW_LOW_CONF = "human_review_low_confidence"


@dataclass(frozen=True, slots=True)
class Turn:
    index: int
    speaker: Speaker
    text: str
    asr_confidence: float = 1.0

    @staticmethod
    def from_dict(d: dict, index: int) -> "Turn":
        spk = d.get("speaker")
        if spk not in ("agent", "customer"):
            raise ValueError(f"turn {index}: bad speaker {spk!r}")
        text = d.get("text")
        if not isinstance(text, str):
            raise ValueError(f"turn {index}: text must be a string")
        conf = d.get("asr_confidence", 1.0)
        if not isinstance(conf, (int, float)) or not (0.0 <= float(conf) <= 1.0):
            raise ValueError(f"turn {index}: asr_confidence out of range")
        return Turn(index=index, speaker=Speaker(spk), text=text, asr_confidence=float(conf))


@dataclass(frozen=True, slots=True)
class CallMeta:
    call_id: str
    customer_id: str
    start_ts: str          # ISO-8601 with UTC offset of the customer's local time
    campaign: str = "collections"


@dataclass(frozen=True, slots=True)
class Violation:
    policy: str
    severity: Severity
    turn_index: int        # -1 means call-level (metadata) violation
    evidence: str
    confidence: float
    action: Action

    def to_dict(self) -> dict:
        d = asdict(self)
        d["severity"] = self.severity.value
        d["action"] = self.action.value
        return d


@dataclass(frozen=True, slots=True)
class CallVerdict:
    call_id: str
    customer_id: str
    status: str                       # "pass" | "fail" | "unauditable"
    violations: tuple[Violation, ...]
    risk_score: float
    n_turns: int
    error: Optional[str] = None

    def policies(self) -> frozenset[str]:
        return frozenset(v.policy for v in self.violations)

    def to_dict(self) -> dict:
        return {
            "call_id": self.call_id,
            "customer_id": self.customer_id,
            "status": self.status,
            "risk_score": round(self.risk_score, 4),
            "n_turns": self.n_turns,
            "error": self.error,
            "violations": [v.to_dict() for v in self.violations],
        }
