"""纯内存聚合辅助：宏观统计、分位数（P50/P95）、模型对比、趋势与工具排行（无记录不伪造 0）。"""

from __future__ import annotations

import math
from collections import Counter, defaultdict

from backend.contracts.admin_observability import (
    ObservabilityCacheStats,
    ObservabilityLatencyStats,
    ObservabilityModelBreakdown,
    ObservabilityRunStats,
    ObservabilityStopReasonItem,
    ObservabilityTokenStats,
    ObservabilityToolRanking,
    ObservabilityTrendPoint,
)


def percentile(values: list[float | int], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(float(v) for v in values)
    idx = min(len(ordered) - 1, max(0, math.ceil(pct * len(ordered)) - 1))
    return round(ordered[idx], 1)


def ratio(numer: int, denom: int) -> float | None:
    if denom <= 0:
        return None
    return round(min(1.0, max(0.0, numer / denom)), 4)


def filter_where(
    *,
    cutoff_iso: str,
    model_profile_id: str | None,
    protocol: str | None,
    account_id: str | None,
    mode: str | None,
    status: str | None = None,
) -> tuple[str, list]:
    clauses = ["created_at >= ?"]
    params: list = [cutoff_iso]
    for col, val in (
        ("model_profile_id", model_profile_id),
        ("protocol", protocol),
        ("account_id", account_id),
        ("mode", mode),
        ("status", status),
    ):
        if val:
            clauses.append(f"{col} = ?")
            params.append(val)
    return " AND ".join(clauses), params


def build_core_macro_stats(
    runs: list[dict], calls: list[dict]
) -> tuple[ObservabilityRunStats, ObservabilityCacheStats, ObservabilityTokenStats, ObservabilityLatencyStats]:
    total_runs = len(runs)
    status_cnt = Counter(r["status"] for r in runs)
    stop_cnt = Counter((r.get("error_code") or r.get("stop_reason") or r["status"]) for r in runs)
    run_stats = ObservabilityRunStats(
        total=total_runs,
        succeeded=status_cnt.get("succeeded", 0),
        failed=status_cnt.get("failed", 0),
        cancelled=status_cnt.get("cancelled", 0),
        waiting_user=status_cnt.get("waiting_user", 0),
        running=status_cnt.get("running", 0) + status_cnt.get("queued", 0),
        success_rate=round(status_cnt.get("succeeded", 0) / total_runs, 4) if total_runs else None,
        stop_reasons=[ObservabilityStopReasonItem(reason=k, count=v) for k, v in stop_cnt.most_common()],
    )

    token_calls = [c for c in calls if isinstance(c.get("input_tokens"), int) and c["input_tokens"] > 0]
    sum_in = sum(c["input_tokens"] for c in token_calls)
    sum_cached = sum(int(c.get("cached_tokens") or 0) for c in token_calls)
    sum_create = sum(int(c.get("cache_creation_tokens") or 0) for c in token_calls)
    out_samples = [c["output_tokens"] for c in calls if isinstance(c.get("output_tokens"), int)]
    tokens_recorded = bool(token_calls or out_samples)
    token_stats = ObservabilityTokenStats(
        recorded=tokens_recorded,
        input_tokens=sum_in if tokens_recorded else None,
        cached_tokens=sum_cached if token_calls else None,
        cache_creation_tokens=sum_create if token_calls else None,
        output_tokens=sum(out_samples) if out_samples else None,
    )
    cache_stats = ObservabilityCacheStats(
        recorded=bool(calls),
        hit_ratio=ratio(sum_cached, sum_in),
        model_call_count=len(calls),
        retry_count=sum(int(r.get("retry_count") or 0) for r in runs),
        compaction_count=sum(int(r.get("compaction_count") or 0) for r in runs),
        prefix_invalidation_count=sum(int(c.get("prefix_invalidated") or 0) for c in calls),
    )

    wall_vals = [r["wall_ms"] for r in runs if r.get("wall_ms") is not None]
    round_vals = [c["duration_ms"] for c in calls if c.get("duration_ms") is not None]
    ttft_vals = [c["ttft_ms"] for c in calls if c.get("ttft_ms") is not None]
    latency_stats = ObservabilityLatencyStats(
        recorded=bool(wall_vals or round_vals or ttft_vals),
        wall_p50_ms=percentile(wall_vals, 0.5),
        wall_p95_ms=percentile(wall_vals, 0.95),
        round_p50_ms=percentile(round_vals, 0.5),
        round_p95_ms=percentile(round_vals, 0.95),
        ttft_p50_ms=percentile(ttft_vals, 0.5),
        ttft_p95_ms=percentile(ttft_vals, 0.95),
    )
    return run_stats, cache_stats, token_stats, latency_stats


def build_model_breakdown(runs: list[dict], calls: list[dict]) -> list[ObservabilityModelBreakdown]:
    runs_by_model: dict[str, list[dict]] = defaultdict(list)
    calls_by_model: dict[str, list[dict]] = defaultdict(list)
    for r in runs:
        runs_by_model[r.get("model_profile_id") or "unknown"].append(r)
    for c in calls:
        calls_by_model[c.get("model_profile_id") or "unknown"].append(c)

    rows: list[ObservabilityModelBreakdown] = []
    for mid in sorted(set(runs_by_model) | set(calls_by_model)):
        mrs, mcs = runs_by_model[mid], calls_by_model[mid]
        m_tok = [c for c in mcs if isinstance(c.get("input_tokens"), int) and c["input_tokens"] > 0]
        m_in = sum(c["input_tokens"] for c in m_tok)
        m_ca = sum(int(c.get("cached_tokens") or 0) for c in m_tok)
        m_out = [c["output_tokens"] for c in mcs if isinstance(c.get("output_tokens"), int)]
        mw = [r["wall_ms"] for r in mrs if r.get("wall_ms") is not None]
        mt = [c["ttft_ms"] for c in mcs if c.get("ttft_ms") is not None]
        succ_m = sum(1 for r in mrs if r["status"] == "succeeded")
        proto = next((r.get("protocol") for r in mrs if r.get("protocol")), None) or next((c.get("protocol") for c in mcs if c.get("protocol")), None)
        rows.append(
            ObservabilityModelBreakdown(
                model_profile_id=mid, protocol=proto, runs=len(mrs),
                success_rate=round(succ_m / len(mrs), 4) if mrs else None,
                cache_hit_ratio=ratio(m_ca, m_in),
                input_tokens=m_in if m_tok else None,
                cached_tokens=m_ca if m_tok else None,
                output_tokens=sum(m_out) if m_out else None,
                avg_wall_ms=round(sum(mw) / len(mw), 1) if mw else None,
                p95_wall_ms=percentile(mw, 0.95),
                avg_ttft_ms=round(sum(mt) / len(mt), 1) if mt else None,
            )
        )
    return rows


def build_trends(runs: list[dict], calls: list[dict]) -> list[ObservabilityTrendPoint]:
    runs_by_day: dict[str, list[dict]] = defaultdict(list)
    calls_by_day: dict[str, list[dict]] = defaultdict(list)
    for r in runs:
        runs_by_day[str(r.get("created_at") or "")[:10]].append(r)
    for c in calls:
        calls_by_day[str(c.get("created_at") or "")[:10]].append(c)

    points: list[ObservabilityTrendPoint] = []
    for day in sorted(k for k in (set(runs_by_day) | set(calls_by_day)) if k):
        drs, dcs = runs_by_day[day], calls_by_day[day]
        d_tok = [c for c in dcs if isinstance(c.get("input_tokens"), int) and c["input_tokens"] > 0]
        d_in = sum(c["input_tokens"] for c in d_tok)
        d_ca = sum(int(c.get("cached_tokens") or 0) for c in d_tok)
        d_out = [c["output_tokens"] for c in dcs if isinstance(c.get("output_tokens"), int)]
        points.append(
            ObservabilityTrendPoint(
                date=day, runs=len(drs), succeeded=sum(1 for r in drs if r["status"] == "succeeded"),
                cache_hit_ratio=ratio(d_ca, d_in),
                input_tokens=d_in if d_tok else None,
                cached_tokens=d_ca if d_tok else None,
                output_tokens=sum(d_out) if d_out else None,
            )
        )
    return points


def build_tool_ranking(tools_raw: list[dict]) -> list[ObservabilityToolRanking]:
    tools_by_name: dict[str, list[dict]] = defaultdict(list)
    for tr in tools_raw:
        tools_by_name[tr["tool"]].append(tr)
    rankings: list[ObservabilityToolRanking] = []
    for tname, trows in tools_by_name.items():
        cnt = len(trows)
        succ_t = sum(1 for r in trows if r["outcome"] in {"ok", "partial"})
        err_t = sum(1 for r in trows if r["outcome"] == "error")
        durs = [r["duration_ms"] for r in trows if r.get("duration_ms") is not None]
        rankings.append(
            ObservabilityToolRanking(
                tool=tname, source=trows[0].get("source") or "other",
                calls=cnt, success_count=succ_t, error_count=err_t,
                success_rate=round(succ_t / cnt, 4) if cnt else None,
                avg_ms=round(sum(durs) / len(durs), 1) if durs else None,
                p95_ms=percentile(durs, 0.95),
            )
        )
    rankings.sort(key=lambda item: (-item.calls, -(item.avg_ms or 0)))
    return rankings
