"""Throughput and per-turn latency benchmarks.

Sharding: calls are partitioned by crc32(customer_id) so every customer's calls
land on one worker in time order. That keeps the cross-call DNC registry
correct without any shared state, and makes results independent of the
worker count (tested).
"""
from __future__ import annotations

import os
import platform
import statistics
import time
import zlib
from multiprocessing import get_context

from . import normalize as N
from .engine import Auditor
from .models import CallMeta, CallVerdict, Turn


def shard_of(customer_id: str, n: int) -> int:
    return zlib.crc32(customer_id.encode()) % n


def _worker(shard: list[dict]) -> list[CallVerdict]:
    return Auditor().audit_many(shard)


def audit_parallel(calls: list[dict], workers: int) -> list[CallVerdict]:
    if workers <= 1:
        out = Auditor().audit_many(calls)
    else:
        shards: list[list[dict]] = [[] for _ in range(workers)]
        for c in calls:
            shards[shard_of(str(c.get("customer_id", "")), workers)].append(c)
        with get_context("fork").Pool(workers) as pool:
            parts = pool.map(_worker, shards)
        out = [v for p in parts for v in p]
    return sorted(out, key=lambda v: v.call_id)


def _pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    k = min(len(xs) - 1, max(0, int(round(q * (len(xs) - 1)))))
    return xs[k]


def _clear_caches() -> None:
    for f in (N.base_fold, N.words_view, N.sentences, N.digit_runs):
        f.cache_clear()


def streaming_latency(calls: list[dict], max_calls: int = 3000, cold: bool = True) -> dict:
    """Time each `feed(turn)` call, i.e. the latency a live call would see
    between an utterance being transcribed and the guard's decision."""
    a = Auditor()
    lat_us: list[float] = []
    for c in calls[:max_calls]:
        s = a.begin(CallMeta(c["call_id"], c["customer_id"], c["start_ts"]))
        for k, t in enumerate(c["turns"]):
            turn = Turn.from_dict(t, k)
            if cold:
                _clear_caches()   # measure the uncached path, not memo hits
            t0 = time.perf_counter_ns()
            s.feed(turn)
            lat_us.append((time.perf_counter_ns() - t0) / 1000)
        s.end()
    return {"turns_measured": len(lat_us), "cache": "cold" if cold else "warm",
            "p50_us": round(_pct(lat_us, 0.50), 1), "p95_us": round(_pct(lat_us, 0.95), 1),
            "p99_us": round(_pct(lat_us, 0.99), 1), "max_us": round(max(lat_us), 1),
            "mean_us": round(statistics.fmean(lat_us), 1)}


def throughput(calls: list[dict], workers: int) -> dict:
    n_turns = sum(len(c["turns"]) for c in calls)
    res = {}
    for w in sorted({1, workers}):
        t0 = time.perf_counter()
        audit_parallel(calls, w)
        dt = time.perf_counter() - t0
        res[f"workers_{w}"] = {"seconds": round(dt, 3), "calls_per_s": round(len(calls) / dt, 1),
                               "turns_per_s": round(n_turns / dt, 1)}
    best = max(v["calls_per_s"] for v in res.values())
    daily_target = 100_000
    peak_factor = 10   # assume 10x the average rate at the busiest minute
    need = daily_target / 86_400 * peak_factor
    return {"calls": len(calls), "turns": n_turns, "runs": res,
            "target_calls_per_day": daily_target,
            "required_peak_calls_per_s": round(need, 2),
            "headroom_vs_peak": round(best / need, 1),
            "one_day_of_traffic_seconds": round(daily_target / best, 1)}


def environment() -> dict:
    return {"python": platform.python_version(), "platform": platform.platform(),
            "cpu_count": os.cpu_count(), "machine": platform.machine()}
