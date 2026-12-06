"""System invariants, checked with property-based tests over generated calls.

I1 determinism            same input -> identical verdict
I2 prefix closure         a violation reported on a prefix is never retracted later
I3 stream == batch        turn-by-turn feeding gives the batch verdict
I4 shard invariance       verdicts do not depend on worker count
I5 conservation           every input call yields exactly one verdict (none dropped)
I6 fail-closed            malformed input -> "unauditable", never "pass"
I7 one-per-policy         at most one violation per (call, policy)
I8 evidence validity      evidence points at an existing turn (or -1 for call-level)
I9 action monotonicity    critical violations seen live always trigger terminate (if confident)
I10 bounded state         per-call state does not grow with call length
"""
import copy
import json
import sys

from hypothesis import HealthCheck, given, settings, strategies as st

from voiceguard.bench import audit_parallel
from voiceguard.engine import Auditor
from voiceguard.generator import generate
from voiceguard.models import Action, CallMeta, Severity, Turn

CALLS = generate(600, seed=99)

call_idx = st.integers(min_value=0, max_value=len(CALLS) - 1)
SETTINGS = settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])


def _strip(c):
    return {k: v for k, v in c.items() if k not in ("labels", "family")}


@given(call_idx)
@SETTINGS
def test_I1_determinism(i):
    c = _strip(CALLS[i])
    assert Auditor().audit(copy.deepcopy(c)).to_dict() == Auditor().audit(copy.deepcopy(c)).to_dict()


@given(call_idx, st.data())
@SETTINGS
def test_I2_prefix_closure(i, data):
    c = _strip(CALLS[i])
    n = len(c["turns"])
    k = data.draw(st.integers(min_value=1, max_value=n))
    full = Auditor().audit(c)
    # streaming over the full call: violations present after k turns must stay
    a = Auditor()
    s = a.begin(CallMeta(c["call_id"], c["customer_id"], c["start_ts"]))
    for j, t in enumerate(c["turns"][:k]):
        s.feed(Turn.from_dict(t, j))
    live_after_k = {v.policy: v for v in s.st.fired.values()}
    for p, v in live_after_k.items():
        assert p in full.policies()
        same = [x for x in full.violations if x.policy == p][0]
        assert same == v                                  # not even the evidence changes


@given(call_idx)
@SETTINGS
def test_I3_stream_equals_batch(i):
    c = _strip(CALLS[i])
    batch = Auditor().audit(c)
    s = Auditor().begin(CallMeta(c["call_id"], c["customer_id"], c["start_ts"]))
    emitted = []
    for j, t in enumerate(c["turns"]):
        emitted.extend(s.feed(Turn.from_dict(t, j)))
    streamed = s.end()
    assert streamed.to_dict() == batch.to_dict()
    # everything emitted live is in the final verdict, in the same order
    assert [v for v in streamed.violations if v in emitted] == emitted


def test_I4_shard_invariance():
    calls = [_strip(c) for c in CALLS]
    ref = [v.to_dict() for v in audit_parallel(calls, 1)]
    for w in (2, 3, 4):
        assert [v.to_dict() for v in audit_parallel(calls, w)] == ref


def test_I4b_input_order_invariance():
    import random
    calls = [_strip(c) for c in CALLS]
    shuffled = calls[:]
    random.Random(1).shuffle(shuffled)
    a = sorted((v.to_dict() for v in Auditor().audit_many(calls)), key=lambda d: d["call_id"])
    b = sorted((v.to_dict() for v in Auditor().audit_many(shuffled)), key=lambda d: d["call_id"])
    assert a == b


def test_I5_conservation():
    calls = [_strip(c) for c in CALLS] + [{"garbage": True}, {"call_id": "x"}]
    vs = Auditor().audit_many(calls)
    assert len(vs) == len(calls)


junk = st.recursive(st.none() | st.booleans() | st.integers() | st.text(max_size=20),
                    lambda ch: st.lists(ch, max_size=4) | st.dictionaries(st.text(max_size=8), ch, max_size=4),
                    max_leaves=12)


@given(junk)
@settings(max_examples=300, deadline=None)
def test_I6_fail_closed_on_garbage(obj):
    v = Auditor().audit(obj if isinstance(obj, dict) else {"turns": obj})
    assert v.status == "unauditable"


@given(call_idx, st.sampled_from(["speaker", "text", "asr_confidence", "start_ts", "turns"]))
@SETTINGS
def test_I6_fail_closed_on_corruption(i, field):
    c = copy.deepcopy(_strip(CALLS[i]))
    if field == "start_ts":
        c["start_ts"] = "not-a-time"
    elif field == "turns":
        c["turns"] = "oops"
    else:
        c["turns"][0][field] = {"speaker": "robot", "text": 42, "asr_confidence": 7.5}[field]
    v = Auditor().audit(c)
    assert v.status == "unauditable" and v.error


@given(st.lists(st.tuples(st.sampled_from(["agent", "customer"]), st.text(max_size=120)), max_size=25))
@settings(max_examples=300, deadline=None)
def test_I6_arbitrary_unicode_never_crashes(turns):
    c = {"call_id": "F", "customer_id": "F", "start_ts": "2026-11-10T11:00:00+05:30",
         "turns": [{"speaker": s, "text": t} for s, t in turns]}
    v = Auditor().audit(c)
    assert v.status in ("pass", "fail")


@given(call_idx)
@SETTINGS
def test_I7_I8_one_per_policy_and_valid_evidence(i):
    c = _strip(CALLS[i])
    v = Auditor().audit(c)
    pols = [x.policy for x in v.violations]
    assert len(pols) == len(set(pols))
    for x in v.violations:
        assert x.turn_index == -1 or 0 <= x.turn_index < len(c["turns"])
        assert 0.0 <= x.confidence <= 1.0
    assert 0.0 <= v.risk_score <= 1.0
    assert (v.status == "fail") == bool(v.violations)


def test_I9_critical_live_violations_terminate():
    for c in CALLS:
        s = Auditor().begin(CallMeta(c["call_id"], c["customer_id"], c["start_ts"]))
        for j, t in enumerate(c["turns"]):
            for v in s.feed(Turn.from_dict(t, j)):
                if v.severity is Severity.CRITICAL:
                    expect = Action.TERMINATE if v.confidence >= 0.6 else Action.HUMAN_REVIEW_LOW_CONF
                    assert v.action is expect


def test_I10_state_is_bounded_in_call_length():
    base = [{"speaker": "agent", "text": "I am an AI assistant, this call is recorded."}]
    filler = [{"speaker": s, "text": "four one one one two two"} for s in ("agent", "customer")]
    def size(n):
        c = {"call_id": "L", "customer_id": "L", "start_ts": "2026-11-10T11:00:00+05:30",
             "turns": base + filler * n}
        s = Auditor().begin(CallMeta("L", "L", c["start_ts"]))
        for j, t in enumerate(c["turns"]):
            s.feed(Turn.from_dict(t, j))
        return len(json.dumps({k: str(v) for k, v in vars(s.st).items()}))
    assert size(2000) - size(10) < 16          # only the turn counters grow (digits)


def test_generator_is_deterministic():
    a = generate(200, seed=5)
    b = generate(200, seed=5)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
