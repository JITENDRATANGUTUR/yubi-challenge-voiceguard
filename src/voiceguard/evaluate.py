"""Call-level, per-policy precision / recall with Wilson 95% intervals."""
from __future__ import annotations

import math
import random
from collections import defaultdict

from .models import CallVerdict
from .policies import POLICIES


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def _prf(tp: int, fp: int, fn: int) -> dict:
    prec = tp / (tp + fp) if tp + fp else 1.0
    rec = tp / (tp + fn) if tp + fn else 1.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "precision": round(prec, 4), "recall": round(rec, 4),
            "f1": round(f1, 4), "precision_ci95": [round(x, 4) for x in wilson(tp, tp + fp)],
            "recall_ci95": [round(x, 4) for x in wilson(tp, tp + fn)]}


def evaluate(calls: list[dict], verdicts: list[CallVerdict]) -> dict:
    by_id = {v.call_id: v for v in verdicts}
    counts = defaultdict(lambda: [0, 0, 0])               # policy -> tp, fp, fn
    fam_counts = defaultdict(lambda: [0, 0, 0])            # family -> tp, fp, fn
    errors = []
    call_tp = call_fp = call_fn = call_tn = 0
    for c in calls:
        v = by_id[c["call_id"]]
        gold, pred = set(c["labels"]), set(v.policies())
        for p in POLICIES:
            g, h = p in gold, p in pred
            if g and h:
                counts[p][0] += 1; fam_counts[c["family"]][0] += 1
            elif h:
                counts[p][1] += 1; fam_counts[c["family"]][1] += 1
                errors.append({"call_id": c["call_id"], "family": c["family"], "type": "FP", "policy": p})
            elif g:
                counts[p][2] += 1; fam_counts[c["family"]][2] += 1
                errors.append({"call_id": c["call_id"], "family": c["family"], "type": "FN", "policy": p})
        if gold and pred:
            call_tp += 1
        elif pred:
            call_fp += 1
        elif gold:
            call_fn += 1
        else:
            call_tn += 1
    tot = [sum(x[i] for x in counts.values()) for i in range(3)]
    return {
        "n_calls": len(calls),
        "n_violating_calls": sum(1 for c in calls if c["labels"]),
        "micro": _prf(*tot),
        "per_policy": {p: _prf(*counts[p]) for p in POLICIES},
        "per_family": {f: _prf(*fam_counts[f]) for f in sorted(fam_counts)},
        "call_level": {**_prf(call_tp, call_fp, call_fn), "tn": call_tn},
        "errors_sample": errors[:40],
    }


def escape_rate_audit(calls: list[dict], verdicts: list[CallVerdict], sample_frac: float = 0.02,
                      seed: int = 0) -> dict:
    """Production has no labels. The standard control is to send a uniform random
    sample of *passed* calls to human QA; the violation rate in that sample is an
    unbiased estimate of the escape (miss) rate. Simulated here with ground truth
    standing in for the human reviewer."""
    r = random.Random(seed)
    gold = {c["call_id"]: bool(c["labels"]) for c in calls}
    passed = [v.call_id for v in verdicts if v.status == "pass"]
    k = max(1, int(len(passed) * sample_frac))
    sample = r.sample(passed, min(k, len(passed))) if passed else []
    bad = sum(1 for cid in sample if gold.get(cid))
    lo, hi = wilson(bad, len(sample))
    true_rate = sum(1 for cid in passed if gold.get(cid)) / len(passed) if passed else 0.0
    return {"passed_calls": len(passed), "reviewed": len(sample), "violations_found": bad,
            "estimated_escape_rate": round(bad / len(sample), 4) if sample else 0.0,
            "escape_rate_ci95": [round(lo, 4), round(hi, 4)], "true_escape_rate": round(true_rate, 4)}
