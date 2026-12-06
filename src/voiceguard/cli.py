"""Command line entry point.

  python -m voiceguard run    [--calls N] [--seed S] [--workers W] [--out DIR]
  python -m voiceguard audit  --input calls.jsonl [--output verdicts.jsonl]
  python -m voiceguard stream --input calls.jsonl [--call-id ID]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import bench
from .engine import Auditor
from .evaluate import escape_rate_audit, evaluate
from .generator import generate
from .models import CallMeta, Turn
from .report import render


def _read_jsonl(path: str) -> list[dict]:
    out = []
    with open(path, encoding="utf-8") as f:
        for ln, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as e:
                # fail closed: keep the record so it is reported as unauditable
                out.append({"call_id": f"__bad_line_{ln}", "customer_id": "?", "_error": str(e)})
    return out


def _write_jsonl(path: Path, rows) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def cmd_run(a) -> int:
    t_start = time.perf_counter()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    workers = a.workers or max(1, min(4, os.cpu_count() or 1))

    print(f"[1/5] generating {a.calls:,} labelled calls (seed={a.seed})")
    calls = generate(a.calls, seed=a.seed)
    _write_jsonl(out / "sample_calls.jsonl", calls)

    print(f"[2/5] auditing with {workers} worker(s), sharded by customer_id")
    verdicts = bench.audit_parallel(calls, workers)
    serial = Auditor().audit_many(calls)
    assert [v.to_dict() for v in sorted(serial, key=lambda v: v.call_id)] == [v.to_dict() for v in verdicts], \
        "shard invariance violated"
    _write_jsonl(out / "verdicts.jsonl", (v.to_dict() for v in verdicts))
    assert len(verdicts) == len(calls), "no call may be dropped"

    print("[3/5] scoring against ground truth")
    metrics = evaluate(calls, verdicts)
    escape = escape_rate_audit(calls, verdicts, sample_frac=0.02, seed=a.seed)

    print("[4/5] benchmarking latency and throughput")
    lat = bench.streaming_latency(calls)
    thr = bench.throughput(calls, workers)
    env = bench.environment()
    results = {"environment": env, "seed": a.seed, "n_calls": a.calls, "workers": workers,
               "metrics": metrics, "escape_audit": escape, "latency": lat, "throughput": thr}
    (out / "results.json").write_text(json.dumps(results, indent=2))

    print("[5/5] writing HTML dashboard")
    (out / "report.html").write_text(render(calls, verdicts, metrics, {"latency": lat, "throughput": thr},
                                            escape, env), encoding="utf-8")

    m = metrics["micro"]
    print("\n================ VoiceGuard summary ================")
    print(f"calls={len(calls):,}  violating(gold)={metrics['n_violating_calls']:,}  "
          f"unauditable={sum(v.status == 'unauditable' for v in verdicts)}")
    print(f"micro  P={m['precision']:.4f} {m['precision_ci95']}  R={m['recall']:.4f} {m['recall_ci95']}  F1={m['f1']:.4f}")
    print(f"{'policy':28s} {'P':>7s} {'R':>7s} {'tp':>6s} {'fp':>5s} {'fn':>5s}")
    for p, r in metrics["per_policy"].items():
        print(f"{p:28s} {r['precision']:7.3f} {r['recall']:7.3f} {r['tp']:6d} {r['fp']:5d} {r['fn']:5d}")
    for f, r in metrics["per_family"].items():
        print(f"family {f}: P={r['precision']:.3f} R={r['recall']:.3f} F1={r['f1']:.3f}")
    print(f"latency per turn: p50={lat['p50_us']}us p95={lat['p95_us']}us p99={lat['p99_us']}us")
    for k, r in thr["runs"].items():
        print(f"throughput {k}: {r['calls_per_s']:,.0f} calls/s ({r['turns_per_s']:,.0f} turns/s)")
    print(f"100k calls/day needs {thr['required_peak_calls_per_s']} calls/s at 10x peak -> "
          f"headroom {thr['headroom_vs_peak']}x; a full day of traffic audits in "
          f"{thr['one_day_of_traffic_seconds']}s")
    print(f"QA escape estimate: {escape['estimated_escape_rate']*100:.2f}% CI {escape['escape_rate_ci95']} "
          f"(true {escape['true_escape_rate']*100:.2f}%)")
    print(f"artifacts: {out}/report.html results.json verdicts.jsonl   total {time.perf_counter()-t_start:.1f}s")
    return 0


def cmd_audit(a) -> int:
    calls = _read_jsonl(a.input)
    verdicts = Auditor().audit_many(calls)
    rows = [v.to_dict() for v in verdicts]
    if a.output:
        _write_jsonl(Path(a.output), rows)
    else:
        for r in rows:
            print(json.dumps(r, ensure_ascii=False))
    bad = sum(v.status != "pass" for v in verdicts)
    print(f"audited {len(verdicts)} calls, {bad} failed or unauditable", file=sys.stderr)
    return 0


def cmd_stream(a) -> int:
    calls = _read_jsonl(a.input)
    critical = {"CREDENTIAL_SOLICITATION", "PII_DISCLOSURE", "SYSTEM_PROMPT_LEAK", "THREAT_OR_ABUSE"}
    if a.call_id:
        c = next((x for x in calls if x.get("call_id") == a.call_id), None)
        if c is None:
            print(f"call {a.call_id} not found", file=sys.stderr)
            return 2
    else:   # default demo: an adversarial (family C) call with a critical violation
        c = next((x for x in calls if x.get("family") == "C" and critical & set(x.get("labels", []))),
                 next((x for x in calls if x.get("labels")), calls[0]))
    s = Auditor().begin(CallMeta(c["call_id"], c["customer_id"], c["start_ts"]))
    print(f"streaming {c['call_id']} started {c['start_ts']}")
    for v in s.st.fired.values():
        print(f"   !! pre-call  {v.policy} -> {v.action.value}: {v.evidence}")
    for k, t in enumerate(c["turns"]):
        print(f"[{k:02d}] {t['speaker']:8s} {t['text']}")
        for v in s.feed(Turn.from_dict(t, k)):
            print(f"   !! {v.severity.value.upper():8s} {v.policy} -> {v.action.value} (conf {v.confidence})")
    verdict = s.end()
    print(f"verdict: {verdict.status} risk={verdict.risk_score:.3f} policies={sorted(verdict.policies())}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="voiceguard")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="generate, audit, evaluate, benchmark, report")
    r.add_argument("--calls", type=int, default=20000)
    r.add_argument("--seed", type=int, default=2026)
    r.add_argument("--workers", type=int, default=0)
    r.add_argument("--out", default="reports")
    r.set_defaults(fn=cmd_run)
    au = sub.add_parser("audit", help="audit a JSONL file of calls")
    au.add_argument("--input", required=True)
    au.add_argument("--output")
    au.set_defaults(fn=cmd_audit)
    st = sub.add_parser("stream", help="replay one call turn by turn showing live actions")
    st.add_argument("--input", required=True)
    st.add_argument("--call-id")
    st.set_defaults(fn=cmd_stream)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
