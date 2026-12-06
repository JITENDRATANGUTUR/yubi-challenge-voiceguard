"""Self-contained HTML audit dashboard (no JS, no external assets)."""
from __future__ import annotations

import html
from collections import Counter

from .models import CallVerdict
from .policies import POLICIES

CSS = """
body{font:14px/1.5 -apple-system,Segoe UI,Roboto,sans-serif;margin:0;background:#f6f7f9;color:#1d2330}
header{background:#14213d;color:#fff;padding:22px 32px}header h1{margin:0;font-size:22px}
header p{margin:4px 0 0;opacity:.75}main{padding:24px 32px;max-width:1200px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-bottom:24px}
.kpi{background:#fff;border-radius:8px;padding:14px 16px;box-shadow:0 1px 2px rgba(0,0,0,.06)}
.kpi b{display:block;font-size:22px}.kpi span{color:#5b6475;font-size:12px}
section{background:#fff;border-radius:8px;padding:16px 20px;margin-bottom:20px;box-shadow:0 1px 2px rgba(0,0,0,.06)}
h2{font-size:16px;margin:0 0 12px}table{border-collapse:collapse;width:100%}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #eceef2;font-size:13px;vertical-align:top}
th{color:#5b6475;font-weight:600}.num{text-align:right;font-variant-numeric:tabular-nums}
.sev-critical{color:#b42318;font-weight:600}.sev-high{color:#b54708;font-weight:600}.sev-medium{color:#175cd3}
.bar{height:8px;background:#e4e7ec;border-radius:4px;overflow:hidden}.bar i{display:block;height:8px;background:#12b76a}
.t{padding:4px 8px;border-radius:4px;margin:2px 0}.t.agent{background:#eef4ff}.t.customer{background:#f2f4f7}
.t.flag{outline:2px solid #f04438}.call{border-top:1px solid #eceef2;padding:10px 0}
.tag{display:inline-block;background:#fee4e2;color:#b42318;border-radius:10px;padding:1px 8px;margin:0 4px 4px 0;font-size:12px}
small{color:#5b6475}
"""


def _bar(x: float) -> str:
    return f'<div class="bar"><i style="width:{x*100:.1f}%"></i></div>'


def render(calls: list[dict], verdicts: list[CallVerdict], metrics: dict, bench: dict,
           escape: dict, env: dict) -> str:
    e = html.escape
    by_id = {c["call_id"]: c for c in calls}
    status = Counter(v.status for v in verdicts)
    actions = Counter(x.action.value for v in verdicts for x in v.violations)
    m = metrics["micro"]
    best = max(r["calls_per_s"] for r in bench["throughput"]["runs"].values())
    lat = bench["latency"]
    cl = metrics["call_level"]
    kpis = [
        (f"{len(verdicts):,}", "calls audited"),
        (f"{status.get('fail', 0):,}", "calls with violations"),
        (f"{status.get('unauditable', 0)}", "unauditable (fail-closed)"),
        (f"{m['precision']:.3f}", "micro precision"),
        (f"{m['recall']:.3f}", "micro recall"),
        (f"{best:,.0f}/s", "peak throughput (calls)"),
        (f"{lat['p99_us']:.0f} µs", "p99 per-turn latency"),
        (f"{escape['estimated_escape_rate']*100:.2f}%", "est. escape rate (QA sample)"),
        (f"{cl['fp']} / {cl['fp'] + cl['tn']:,}", "clean calls falsely flagged"),
    ]
    out = [f"<!doctype html><html><head><meta charset='utf-8'><title>VoiceGuard audit report</title>"
           f"<style>{CSS}</style></head><body><header><h1>VoiceGuard audit report</h1>"
           f"<p>Runtime verification of AI voice-agent calls &middot; Python {e(env['python'])} &middot; "
           f"{env['cpu_count']} CPU</p></header><main><div class='kpis'>"]
    out += [f"<div class='kpi'><b>{a}</b><span>{b}</span></div>" for a, b in kpis]
    out.append("</div>")

    out.append("<section><h2>Per-policy detection quality (call level, Wilson 95% CI)</h2><table>"
               "<tr><th>Policy</th><th>Severity</th><th>Rule</th><th class=num>TP</th><th class=num>FP</th>"
               "<th class=num>FN</th><th>Precision</th><th>Recall</th></tr>")
    for pid, spec in POLICIES.items():
        r = metrics["per_policy"][pid]
        out.append(f"<tr><td><b>{pid}</b></td><td class='sev-{spec.severity.value}'>{spec.severity.value}</td>"
                   f"<td><small>{e(spec.rule)}</small></td><td class=num>{r['tp']}</td><td class=num>{r['fp']}</td>"
                   f"<td class=num>{r['fn']}</td><td>{r['precision']:.3f} {_bar(r['precision'])}"
                   f"<small>[{r['precision_ci95'][0]:.3f}, {r['precision_ci95'][1]:.3f}]</small></td>"
                   f"<td>{r['recall']:.3f} {_bar(r['recall'])}"
                   f"<small>[{r['recall_ci95'][0]:.3f}, {r['recall_ci95'][1]:.3f}]</small></td></tr>")
    out.append("</table></section>")

    out.append("<section><h2>Generalisation by phrase family</h2><table><tr><th>Family</th><th>Meaning</th>"
               "<th>Precision</th><th>Recall</th><th>F1</th></tr>")
    meaning = {"A": "phrasings used while writing rules", "B": "held-out paraphrases",
               "C": "adversarial obfuscation of A and B"}
    for f, r in metrics["per_family"].items():
        out.append(f"<tr><td><b>{f}</b></td><td>{meaning.get(f, '')}</td><td>{r['precision']:.3f}</td>"
                   f"<td>{r['recall']:.3f}</td><td>{r['f1']:.3f}</td></tr>")
    out.append("</table></section>")

    out.append("<section><h2>Real-time actions issued</h2><table><tr><th>Action</th><th class=num>Count</th></tr>")
    for a, n in actions.most_common():
        out.append(f"<tr><td>{e(a)}</td><td class=num>{n:,}</td></tr>")
    out.append(f"</table><p><small>QA control: {escape['reviewed']} of {escape['passed_calls']:,} passed calls "
               f"sampled uniformly; {escape['violations_found']} missed violations found; escape rate "
               f"{escape['estimated_escape_rate']*100:.2f}% (95% CI {escape['escape_rate_ci95'][0]*100:.2f}% to "
               f"{escape['escape_rate_ci95'][1]*100:.2f}%).</small></p></section>")

    out.append("<section><h2>Highest-risk calls</h2>")
    top = sorted((v for v in verdicts if v.status == "fail"), key=lambda v: (-v.risk_score, v.call_id))[:12]
    for v in top:
        c = by_id.get(v.call_id)
        flagged = {x.turn_index for x in v.violations}
        tags = "".join(f"<span class=tag>{e(x.policy)} &rarr; {e(x.action.value)}</span>" for x in v.violations)
        out.append(f"<div class=call><b>{e(v.call_id)}</b> <small>customer {e(v.customer_id)} &middot; risk "
                   f"{v.risk_score:.2f} &middot; {e(c['start_ts']) if c else ''}</small><br>{tags}")
        if c:
            for k, t in enumerate(c["turns"]):
                cls = "t " + t["speaker"] + (" flag" if k in flagged else "")
                out.append(f"<div class='{cls}'><small>{k} {t['speaker']}</small> {e(t['text'])}</div>")
        out.append("</div>")
    out.append("</section></main></body></html>")
    return "".join(out)
