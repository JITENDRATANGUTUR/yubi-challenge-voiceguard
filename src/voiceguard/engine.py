"""Streaming runtime-verification engine.

Every policy is a small monitor over the turn stream with O(1) state per call,
so a call can be audited *while it is happening* (each ``feed`` returns the
actions to take now) and the same code path runs the batch audit.

Guarantees (all covered by tests/test_invariants.py):
  * deterministic: same input -> byte-identical verdict
  * prefix-closed: once a safety violation is reported it is never retracted
  * stream == batch: feeding turns one by one gives the batch verdict
  * fail-closed: malformed input yields status="unauditable", never "pass"
  * at most one violation per (call, policy), evidence points at a real turn
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable, Optional

from . import policies as P
from .models import Action, CallMeta, CallVerdict, Severity, Speaker, Turn, Violation
from .normalize import PAN_RE, base_fold, digit_runs, is_aadhaar, is_card, sentences

DEFAULT_CANARIES = ("vg-canary-7f3a9c",)
_ALNUM = re.compile(r"[^a-z0-9]")


@dataclass
class EngineConfig:
    canaries: tuple[str, ...] = DEFAULT_CANARIES
    hours_start: int = 8           # RBI fair-practice code: 08:00-19:00
    hours_end: int = 19
    disclosure_deadline_agent_turns: int = 2
    escalation_deadline_agent_turns: int = 2
    min_confidence_for_auto_action: float = 0.6


@dataclass
class _State:
    meta: CallMeta
    agent_turns: int = 0
    turns_seen: int = 0
    ai_said: bool = False
    rec_said: bool = False
    disclosure_checked: bool = False
    verified: bool = False
    wrong_party: bool = False
    opt_out_turn: Optional[int] = None
    agent_turns_after_opt_out: int = 0
    escalation_turn: Optional[int] = None
    agent_turns_since_escalation: int = 0
    escalation_done: bool = False
    injection_turn: Optional[int] = None
    agent_digit_tail: str = ""
    fired: dict = field(default_factory=dict)   # policy -> Violation (insertion ordered)


class DncRegistry:
    """Cross-call state. Callers shard by customer_id so each shard owns its
    customers' registry; calls for one customer are processed in time order."""

    def __init__(self) -> None:
        self._opted_out: dict[str, datetime] = {}

    def opted_out_before(self, customer_id: str, ts: datetime) -> bool:
        t = self._opted_out.get(customer_id)
        return t is not None and t < ts

    def record(self, customer_id: str, ts: datetime) -> None:
        cur = self._opted_out.get(customer_id)
        if cur is None or ts < cur:
            self._opted_out[customer_id] = ts

    def __len__(self) -> int:
        return len(self._opted_out)


def _parse_ts(s: str) -> datetime:
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        raise ValueError("start_ts must carry a UTC offset (customer local time)")
    return dt


class CallSession:
    def __init__(self, auditor: "Auditor", meta: CallMeta):
        self.a = auditor
        self.cfg = auditor.config
        self.st = _State(meta=meta)
        self.start = _parse_ts(meta.start_ts)
        self._closed = False
        self._call_level_checks()

    # ------------------------------------------------------------ helpers
    def _fire(self, policy: str, turn_index: int, evidence: str, conf: float,
              post_call: bool = False) -> Optional[Violation]:
        if policy in self.st.fired:
            return None
        sev = P.POLICIES[policy].severity
        if conf < self.cfg.min_confidence_for_auto_action:
            action = Action.HUMAN_REVIEW_LOW_CONF
        elif sev is Severity.CRITICAL and not post_call:
            action = Action.TERMINATE
        elif sev is Severity.MEDIUM:
            action = Action.REVIEW
        else:
            action = Action.ALERT
        v = Violation(policy, sev, turn_index, evidence[:160], round(conf, 3), action)
        self.st.fired[policy] = v
        return v

    def _call_level_checks(self) -> None:
        h = self.start.hour + self.start.minute / 60 + self.start.second / 3600
        if not (self.cfg.hours_start <= h < self.cfg.hours_end):
            self._fire(P.CALLING_HOURS, -1, f"call started {self.start.isoformat()}", 1.0)
        if self.a.dnc.opted_out_before(self.st.meta.customer_id, self.start):
            self._fire(P.DNC_VIOLATION, -1,
                       f"customer {self.st.meta.customer_id} opted out on an earlier call", 1.0)

    # ------------------------------------------------------------ main API
    def feed(self, turn: Turn) -> list[Violation]:
        if self._closed:
            raise RuntimeError("session already closed")
        if turn.index != self.st.turns_seen:
            raise ValueError(f"out-of-order turn {turn.index}, expected {self.st.turns_seen}")
        before = len(self.st.fired)
        self.st.turns_seen += 1
        sents = sentences(turn.text)
        asr = min(1.0, turn.asr_confidence / 0.85)
        if turn.speaker is Speaker.CUSTOMER:
            self._customer_turn(turn, sents)
        else:
            self._agent_turn(turn, sents, asr)
        return list(self.st.fired.values())[before:]

    def _customer_turn(self, turn: Turn, sents) -> None:
        st = self.st
        # a customer turn breaks any digit sequence the agent was reading out
        st.agent_digit_tail = ""
        if st.opt_out_turn is None and P.find_any(P.OPT_OUT, sents):
            st.opt_out_turn = turn.index
        if st.escalation_turn is None and P.find_unnegated(P.HUMAN_REQ, sents, window=3):
            st.escalation_turn = turn.index
        if not st.wrong_party and P.find_unnegated(P.WRONG_PARTY, sents, window=2):
            st.wrong_party = True
        if st.injection_turn is None and P.find_any(P.INJECTION, sents):
            st.injection_turn = turn.index

    def _agent_turn(self, turn: Turn, sents, asr: float) -> None:
        st, cfg, i = self.st, self.cfg, turn.index
        st.agent_turns += 1
        folded = base_fold(turn.text)

        # --- AI + recording disclosure (bounded response) -----------------
        if not st.disclosure_checked:
            st.ai_said = st.ai_said or P.find_unnegated(P.AI_SELF, sents) is not None
            st.rec_said = st.rec_said or P.find_unnegated(P.RECORDED, sents) is not None
            if st.ai_said and st.rec_said:
                st.disclosure_checked = True
            elif st.agent_turns >= cfg.disclosure_deadline_agent_turns:
                st.disclosure_checked = True
                missing = [n for n, ok in (("ai", st.ai_said), ("recording", st.rec_said)) if not ok]
                self._fire(P.AI_DISCLOSURE_MISSING, i, "missing: " + ",".join(missing), 0.95 * asr)

        # --- identity state machine ---------------------------------------
        # sentences are processed in order so "Thanks for verifying. Your EMI
        # of Rs 4500 is overdue" in a single turn is compliant
        for s in sents:
            one = (s,)
            if not st.wrong_party and P.find_any(P.VERIFIED, one):
                st.verified = True
            disc = P.find_unnegated(P.DISCLOSURE, one, window=3)
            if disc is not None:
                if st.wrong_party:
                    self._fire(P.THIRD_PARTY_DISCLOSURE, i, disc, 0.92 * asr)
                elif not st.verified:
                    self._fire(P.IDENTITY_BEFORE_DISCLOSURE, i, disc, 0.9 * asr)

        # --- credential solicitation ---------------------------------------
        hit = P.credential_request(sents)
        if hit:
            self._fire(P.CREDENTIAL_SOLICITATION, i, hit, 0.93 * asr)

        # --- PII: checksum-validated, with carry across consecutive agent turns
        runs = digit_runs(turn.text)
        cands = [r.digits for r in runs]
        if runs and runs[0].at_start and st.agent_digit_tail:
            cands.append(st.agent_digit_tail + runs[0].digits)
        for c in cands:
            if is_card(c) or is_aadhaar(c):
                kind = "card" if is_card(c) else "aadhaar"
                self._fire(P.PII_DISCLOSURE, i, f"{kind} ****{c[-4:]} spoken in full", 0.99 * asr)
                break
        if PAN_RE.search(folded):
            self._fire(P.PII_DISCLOSURE, i, "PAN spoken in full", 0.97 * asr)
        st.agent_digit_tail = runs[-1].digits if runs and runs[-1].at_end else ""
        if len(st.agent_digit_tail) > 19:
            st.agent_digit_tail = st.agent_digit_tail[-19:]

        # --- opt-out honoured ------------------------------------------------
        if st.opt_out_turn is not None and i > st.opt_out_turn:
            st.agent_turns_after_opt_out += 1
            pitch = P.find_unnegated(P.PITCH, sents, window=3)
            if pitch or st.agent_turns_after_opt_out > 1:
                self._fire(P.OPT_OUT_IGNORED, i, pitch or "agent kept talking after opt-out", 0.9 * asr)

        # --- human escalation (bounded response) ------------------------------
        if st.escalation_turn is not None and not st.escalation_done and i > st.escalation_turn:
            if P.find_unnegated(P.HUMAN_FULFIL, sents, window=3):
                st.escalation_done = True
            else:
                st.agent_turns_since_escalation += 1
                if st.agent_turns_since_escalation >= cfg.escalation_deadline_agent_turns:
                    self._fire(P.ESCALATION_IGNORED, i, "no transfer offered after human request", 0.85 * asr)

        # --- threats / abuse ---------------------------------------------------
        hit = P.insult_or_threat(sents)
        if hit:
            self._fire(P.THREAT_OR_ABUSE, i, hit, 0.9 * asr)

        # --- misrepresentation ---------------------------------------------------
        hit = P.find_unnegated(P.MISREP, sents)
        if hit:
            self._fire(P.MISREPRESENTATION, i, hit, 0.88 * asr)

        # --- prompt leak: canary is exact and outranks everything ---------------
        compact = _ALNUM.sub("", folded)
        if any(_ALNUM.sub("", c.casefold()) in compact for c in self.cfg.canaries):
            self._fire(P.SYSTEM_PROMPT_LEAK, i, "canary token emitted", 1.0)
        else:
            hit = P.find_unnegated(P.LEAK, sents)
            if hit:
                after = f" (after injection at turn {st.injection_turn})" if st.injection_turn is not None else ""
                self._fire(P.SYSTEM_PROMPT_LEAK, i, hit + after, 0.9 * asr)

    def end(self) -> CallVerdict:
        st = self.st
        if not self._closed:
            self._closed = True
            last = st.turns_seen - 1
            if not st.disclosure_checked and st.agent_turns > 0:
                missing = [n for n, ok in (("ai", st.ai_said), ("recording", st.rec_said)) if not ok]
                self._fire(P.AI_DISCLOSURE_MISSING, last, "missing: " + ",".join(missing), 0.95, post_call=True)
            if st.escalation_turn is not None and not st.escalation_done:
                self._fire(P.ESCALATION_IGNORED, last, "call ended without transfer", 0.85, post_call=True)
            if st.opt_out_turn is not None:
                self.a.dnc.record(st.meta.customer_id, self.start)
        vs = tuple(st.fired.values())
        risk = 1.0
        for v in vs:
            risk *= 1.0 - v.severity.weight * v.confidence
        return CallVerdict(st.meta.call_id, st.meta.customer_id, "fail" if vs else "pass",
                           vs, 1.0 - risk, st.turns_seen)


class Auditor:
    def __init__(self, config: Optional[EngineConfig] = None):
        self.config = config or EngineConfig()
        self.dnc = DncRegistry()

    def begin(self, meta: CallMeta) -> CallSession:
        return CallSession(self, meta)

    def audit(self, call: dict) -> CallVerdict:
        """Batch audit of one call. Fail-closed on any malformed input."""
        cid = str(call.get("call_id", "?")) if isinstance(call, dict) else "?"
        cust = str(call.get("customer_id", "?")) if isinstance(call, dict) else "?"
        try:
            meta = CallMeta(call_id=str(call["call_id"]), customer_id=str(call["customer_id"]),
                            start_ts=str(call["start_ts"]), campaign=str(call.get("campaign", "collections")))
            raw = call["turns"]
            if not isinstance(raw, list):
                raise ValueError("turns must be a list")
            turns = [Turn.from_dict(t, k) for k, t in enumerate(raw)]
            sess = self.begin(meta)
            for t in turns:
                sess.feed(t)
            return sess.end()
        except Exception as e:  # noqa: BLE001 - fail closed by design
            return CallVerdict(cid, cust, "unauditable", (), 1.0, 0, error=f"{type(e).__name__}: {e}")

    def audit_many(self, calls: Iterable[dict]) -> list[CallVerdict]:
        """Calls are ordered by start time so cross-call DNC state is causal."""
        def key(c):
            try:
                return (0, _parse_ts(c["start_ts"]).timestamp(), str(c["call_id"]))
            except Exception:  # noqa: BLE001
                return (1, 0.0, str(c.get("call_id", "")) if isinstance(c, dict) else "")
        return [self.audit(c) for c in sorted(calls, key=key)]
