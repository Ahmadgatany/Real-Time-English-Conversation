"""Store latency exports and produce deduplicated, provenance-aware comparisons."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

ROOT = Path(__file__).resolve().parents[2]
BASELINE_PATH = ROOT / "benchmarks" / "latency" / "baseline.json"
RUNS_PATH = ROOT / "benchmarks" / "latency" / "runs"

METRICS = {
    "end_of_speech_to_first_text_ms": "TTFT: end of speech to first assistant text (browser clock)",
    "backend_end_of_speech_to_first_gemini_audio_ms": "First Gemini audio (backend clock)",
    "backend_end_of_speech_to_first_audio_sent_ms": "First audio sent by backend (backend clock)",
    "frontend_end_of_speech_to_first_audio_ms": "First audio received by browser (browser clock)",
    "frontend_end_of_speech_to_playback_start_ms": "Playback start (browser clock)",
    "frontend_playback_complete_ms": "Playback complete (browser clock)",
    "backend_audio_generation_complete_ms": "Audio generation complete (backend clock)",
    "backend_first_gemini_audio_to_generation_complete_ms": "First Gemini audio to generation complete (backend clock)",
    "backend_gemini_first_chunk_to_first_send_ms": "Gemini first chunk to backend first send (backend clock)",
    "backend_last_audio_send_to_generation_complete_ms": "Last backend send to generation complete (backend clock)",
    "gemini_audio_chunk_interval_ms": "Gemini audio chunk interval (backend clock)",
    "backend_audio_chunk_interval_ms": "Backend audio chunk interval (backend clock)",
    "frontend_audio_chunk_interval_ms": "Frontend audio chunk interval (browser clock)",
}
TURN_INTERVALS = {
    "gemini_audio_chunk_interval_ms": "backend_gemini_audio_chunk_intervals_ms",
    "backend_audio_chunk_interval_ms": "backend_audio_chunk_intervals_ms",
    "frontend_audio_chunk_interval_ms": "frontend_audio_chunk_intervals_ms",
}
BASELINE_KEYS = {
    "end_of_speech_to_first_text_ms": "ttft",
    "backend_end_of_speech_to_first_gemini_audio_ms": "first_audio_from_gemini",
    "frontend_end_of_speech_to_first_audio_ms": "first_audio_from_gemini",
    "frontend_end_of_speech_to_playback_start_ms": "playback_start",
    "frontend_playback_complete_ms": "playback_complete",
}
STATISTICS = ("average", "minimum", "maximum", "p50", "p95")
CLOCK_NOTE = "Backend durations use the backend monotonic clock; frontend durations use the browser performance clock. Clock values are never subtracted across domains."
LEGACY_NOTE = "Historical measurements are legacy reference data with unverified event, clock, and collection provenance. No improvement claim is calculated from them."
SESSION_NOTE = "Turns within one session are not equivalent to independent sessions."
UNKNOWN = "unknown"


def _canonical_uuid(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return str(UUID(value))
    except (ValueError, AttributeError):
        return None


def _normalize_json(value: Any) -> Any:
    """Normalize object order and numeric representation for stable content hashes."""
    if isinstance(value, dict):
        return {str(key): _normalize_json(value[key]) for key in sorted(value, key=str)}
    if isinstance(value, list):
        return [_normalize_json(item) for item in value]
    if isinstance(value, float):
        if not math.isfinite(value):
            return str(value)
        rounded = round(value, 6)
        return int(rounded) if rounded.is_integer() else rounded
    return value


def hash_turns(turns: list[dict[str, Any]]) -> str:
    canonical = json.dumps(_normalize_json(turns), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _metadata_for_export(
    metadata: dict[str, Any] | None,
    turns: list[dict[str, Any]],
    timestamp: str,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result = dict(metadata) if isinstance(metadata, dict) else {}
    if overrides:
        result.update(overrides)
    result["transport"] = result.get("transport") or UNKNOWN
    result["transport_mode"] = result.get("transport_mode") or result.get("streamingMode") or result.get("transport") or UNKNOWN
    result["provider"] = result.get("provider") or UNKNOWN
    result["model"] = result.get("model") or UNKNOWN
    result["browser"] = result.get("browser") or UNKNOWN
    result["browser_version"] = result.get("browser_version") or UNKNOWN
    result["operating_system"] = result.get("operating_system") or result.get("os") or UNKNOWN
    result["device"] = result.get("device") or UNKNOWN
    result["session_id"] = result.get("session_id") or result.get("sessionId") or UNKNOWN
    capture_id = result.get("capture_id") or result.get("captureId")
    result["capture_id"] = _canonical_uuid(capture_id) or UNKNOWN
    export_id = result.get("export_id") or result.get("exportId")
    result["export_id"] = _canonical_uuid(export_id) or UNKNOWN
    result["independent_sessions"] = result.get("independent_sessions", result.get("independentSessions", UNKNOWN))
    result["completed_turns"] = len(turns)
    result["test_datetime"] = result.get("test_datetime") or result.get("testDateTime") or timestamp
    result["audio_configuration"] = (
        result.get("audio_configuration")
        or result.get("latencyConfig")
        or result.get("audioConfiguration")
        or UNKNOWN
    )
    return result


def summarize(values: list[float]) -> dict[str, float | int] | None:
    clean = sorted(float(value) for value in values if math.isfinite(float(value)))
    if not clean:
        return None

    def percentile(p: float) -> float:
        return clean[max(0, math.ceil(p * len(clean)) - 1)]

    return {
        "count": len(clean),
        "average": round(sum(clean) / len(clean), 2),
        "minimum": round(clean[0], 2),
        "maximum": round(clean[-1], 2),
        "p50": round(percentile(0.50), 2),
        "p95": round(percentile(0.95), 2),
    }


def summarize_turns(turns: list[dict[str, Any]]) -> dict[str, dict[str, Any] | None]:
    statistics: dict[str, dict[str, Any] | None] = {}
    for metric in METRICS:
        if metric in TURN_INTERVALS:
            interval_key = TURN_INTERVALS[metric]
            values = [
                value
                for turn in turns
                for value in turn.get(interval_key, [])
                if isinstance(value, (int, float)) and math.isfinite(float(value))
            ]
        else:
            values = [
                turn[metric]
                for turn in turns
                if isinstance(turn.get(metric), (int, float))
                and math.isfinite(float(turn[metric]))
            ]
        statistics[metric] = summarize(values)
    return statistics


def _capture_key(run: dict[str, Any]) -> tuple[str | None, str]:
    metadata = run.get("metadata", {})
    capture_id = metadata.get("capture_id") if isinstance(metadata, dict) else None
    canonical_id = _canonical_uuid(capture_id)
    if canonical_id:
        return f"capture:{canonical_id}", "capture_id"
    digest = run.get("turns_sha256")
    return (f"legacy_turns:{digest}", "turns_hash_legacy_fallback") if digest else (None, "unidentified")


def _mark_duplicates(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    first_by_key: dict[str, dict[str, Any]] = {}
    ids_by_hash: dict[str, set[str]] = {}
    for run in sorted(runs, key=lambda item: item["run_id"]):
        key, method = _capture_key(run)
        run["dedup_method"] = method
        run["duplicate_of"] = None
        run["is_duplicate"] = False
        run["identical_turn_content_independent_capture"] = False
        digest = run.get("turns_sha256")
        metadata = run.get("metadata", {})
        canonical_id = _canonical_uuid(metadata.get("capture_id")) if isinstance(metadata, dict) else None
        if digest and canonical_id:
            ids_by_hash.setdefault(digest, set()).add(canonical_id)
        if key is None:
            continue
        if key in first_by_key:
            run["duplicate_of"] = first_by_key[key]["run_id"]
            run["is_duplicate"] = True
        else:
            first_by_key[key] = run
    independent_ids_by_hash = {digest: ids for digest, ids in ids_by_hash.items() if len(ids) > 1}
    for run in runs:
        digest = run.get("turns_sha256")
        metadata = run.get("metadata", {})
        canonical_id = _canonical_uuid(metadata.get("capture_id")) if isinstance(metadata, dict) else None
        if canonical_id and digest in independent_ids_by_hash:
            run["identical_turn_content_independent_capture"] = True
    return runs


def discover_runs(runs_path: Path) -> list[dict[str, Any]]:
    """Read prior raw runs without changing them; calculate hashes in memory."""
    runs: list[dict[str, Any]] = []
    if not runs_path.exists():
        return runs
    for path in sorted(runs_path.glob("run-*.json")):
        saved = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(saved, dict) or not isinstance(saved.get("metric_statistics"), dict):
            # The file exists but does not match the required saved-run shape.
            raise ValueError(f"Saved run has no aggregated metric statistics: {path}")  # noqa: TRY004
        turns = saved.get("turns")
        turns = turns if isinstance(turns, list) and all(isinstance(turn, dict) for turn in turns) else None
        metadata = saved.get("metadata", {})
        metadata = metadata if isinstance(metadata, dict) else {}
        metadata = dict(metadata)
        metadata["capture_id"] = _canonical_uuid(metadata.get("capture_id") or metadata.get("captureId")) or UNKNOWN
        metadata["export_id"] = _canonical_uuid(metadata.get("export_id") or metadata.get("exportId")) or UNKNOWN
        stored_hash = saved.get("turns_sha256")
        computed_hash = hash_turns(turns) if turns is not None else None
        runs.append({
            "run_id": str(saved.get("run_id", path.stem.removeprefix("run-"))),
            "sample_count": int(saved.get("completed_turns", len(turns or []))),
            "metrics": saved["metric_statistics"],
            "metadata": metadata,
            "path": path.name,
            "turns_sha256": computed_hash or stored_hash,
            "turns_hash_status": (
                "verified" if stored_hash and computed_hash == stored_hash else
                "stored_hash_mismatch_recomputed" if stored_hash and computed_hash else
                "computed_from_legacy_turns" if computed_hash else "unavailable"
            ),
            "turn_count": len(turns) if turns is not None else int(saved.get("completed_turns", 0)),
        })
    return sorted(runs, key=lambda run: run["run_id"])


def _metric_comparison(
    current: dict[str, Any] | None,
    reference: dict[str, Any] | None,
) -> dict[str, Any]:
    current = current or {}
    reference = reference or {}
    changes = {
        statistic: (
            round((current[statistic] - reference[statistic]) / reference[statistic] * 100, 2)
            if isinstance(current.get(statistic), (int, float))
            and isinstance(reference.get(statistic), (int, float))
            and reference[statistic] != 0
            else None
        )
        for statistic in STATISTICS
    }
    return {"reference": reference or None, "current": current or None, "percentage_change": changes}


def _comparison_compatibility(previous: dict[str, Any], latest: dict[str, Any], metric: str) -> str:
    previous_metadata = previous.get("metadata", {})
    latest_metadata = latest.get("metadata", {})
    previous_metadata = previous_metadata if isinstance(previous_metadata, dict) else {}
    latest_metadata = latest_metadata if isinstance(latest_metadata, dict) else {}
    required = ("provider", "model", "transport_mode")
    if metric.startswith("frontend_"):
        required += ("browser", "browser_version", "operating_system")
    for key in required:
        old = previous_metadata.get(key)
        new = latest_metadata.get(key)
        # Older schemas use aliases; accept those without manufacturing values.
        if key == "transport_mode":
            old = old or previous_metadata.get("streamingMode") or previous_metadata.get("transport")
            new = new or latest_metadata.get("streamingMode") or latest_metadata.get("transport")
        if old in (None, "", UNKNOWN) or new in (None, "", UNKNOWN):
            return "metadata_unverified"
        if old != new:
            return "incompatible_metadata"
    return "same_metric_definition"


def _baseline_metric(baseline: dict[str, Any], metric: str) -> dict[str, Any]:
    key = BASELINE_KEYS.get(metric)
    if not key:
        return {"sample_count": baseline.get("completed_turns", 0), "statistics": None, "value": None}
    value = baseline.get("metrics_ms", {}).get(key, {})
    statistics = value.get("statistics") or {}
    return {
        "sample_count": statistics.get("count", baseline.get("completed_turns", 0)),
        "statistics": statistics or None,
        "value": value.get("value"),
    }


def _all_with_latest(prior_runs: list[dict[str, Any]], latest_run: dict[str, Any]) -> list[dict[str, Any]]:
    latest = dict(latest_run)
    latest.setdefault("sample_count", latest.get("turn_count", 0))
    latest.setdefault("turn_count", latest.get("sample_count", 0))
    latest.setdefault("path", "latest export")
    latest.setdefault("turns_sha256", latest.get("turns_sha256"))
    return _mark_duplicates([dict(run) for run in prior_runs] + [latest])


def _report_runs(
    baseline: dict[str, Any],
    prior_runs: list[dict[str, Any]],
    latest_run: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    all_runs = _all_with_latest(prior_runs, latest_run)
    latest_id = latest_run["run_id"]
    unique = [run for run in all_runs if not run["is_duplicate"]]
    previous = next((run for run in reversed(unique) if run["run_id"] != latest_id), None)
    baseline_row = {
        "label": "Legacy historical baseline",
        "run_id": baseline.get("baseline_id", "historical-baseline"),
        "sample_count": int(baseline.get("completed_turns", 0)),
        "independent_sessions": UNKNOWN,
        "metadata": {"provenance": "legacy; measurement event and clock unverified"},
        "metrics": {
            metric: {
                "count": _baseline_metric(baseline, metric)["sample_count"],
                **(_baseline_metric(baseline, metric)["statistics"] or {}),
                "value": _baseline_metric(baseline, metric)["value"],
            }
            if _baseline_metric(baseline, metric)["statistics"] or _baseline_metric(baseline, metric)["value"] is not None
            else None
            for metric in METRICS
        },
    }
    rows = [baseline_row]
    for run in all_runs:
        if run["run_id"] == latest_id:
            label = (
                f"Latest capture (duplicate export of {run['duplicate_of']})"
                if run["is_duplicate"] else "Latest capture"
            )
        elif run["is_duplicate"]:
            label = f"Duplicate export of {run['duplicate_of']}"
        elif previous and run["run_id"] == previous["run_id"]:
            label = "Previous unique capture"
        else:
            label = f"Saved capture {run['run_id']}"
        metadata = dict(run.get("metadata", {}))
        metadata["turns_sha256"] = run.get("turns_sha256") or UNKNOWN
        rows.append({
            "label": label, "run_id": run["run_id"], "path": run.get("path"),
            "sample_count": run.get("sample_count", 0), "turn_count": run.get("turn_count", 0),
            "independent_sessions": metadata.get("independent_sessions", UNKNOWN),
            "metadata": metadata, "metrics": run["metrics"],
            "is_duplicate": run["is_duplicate"], "duplicate_of": run["duplicate_of"],
            "dedup_method": run["dedup_method"],
            "identical_turn_content_independent_capture": run["identical_turn_content_independent_capture"],
            "turns_hash_status": run.get("turns_hash_status", "verified" if run.get("turns_sha256") else "unavailable"),
        })
    unique_captures = len(unique)
    totals = {
        "total_exported_files": len(all_runs),
        "unique_captures": unique_captures,
        "duplicate_exports": len(all_runs) - unique_captures,
        "duplicate_exports_by_capture_id": sum(1 for run in all_runs if run["is_duplicate"] and run["dedup_method"] == "capture_id"),
        "duplicate_exports_by_legacy_hash": sum(1 for run in all_runs if run["is_duplicate"] and run["dedup_method"] == "turns_hash_legacy_fallback"),
        "independent_captures_with_identical_turn_content": sum(1 for run in unique if run["identical_turn_content_independent_capture"]),
        "legacy_hash_fallback_files": sum(1 for run in all_runs if run["dedup_method"] == "turns_hash_legacy_fallback"),
        "legacy_hash_fallback_captures": sum(1 for run in unique if run["dedup_method"] == "turns_hash_legacy_fallback"),
        "total_completed_turns_exported": sum(run.get("turn_count", 0) for run in all_runs),
        "unique_completed_turns": sum(run.get("turn_count", 0) for run in unique),
        "known_independent_sessions": sum(
            int(run["metadata"].get("independent_sessions", 0))
            for run in unique
            if isinstance(run.get("metadata", {}).get("independent_sessions"), int)
        ),
        "captures_with_unknown_session_count": sum(
            1 for run in unique
            if not isinstance(run.get("metadata", {}).get("independent_sessions"), int)
        ),
    }
    return rows, {"all_runs": all_runs, "unique_runs": unique, "previous": previous, "totals": totals}


def create_comparison_summary(
    baseline: dict[str, Any],
    prior_runs: list[dict[str, Any]],
    latest_run: dict[str, Any],
    timestamp: str,
) -> dict[str, Any]:
    rows, capture_info = _report_runs(baseline, prior_runs, latest_run)
    previous = capture_info["previous"]
    comparisons: dict[str, Any] = {"historical_baseline": {}, "previous_unique_capture": {}}
    for metric in METRICS:
        current = latest_run["metrics"].get(metric)
        historical = _baseline_metric(baseline, metric)
        has_distribution = bool(historical["statistics"])
        has_point = historical["value"] is not None
        # No historical event/clock provenance is documented, including playback completion.
        comparisons["historical_baseline"][metric] = {
            "status": "legacy_distribution_unverified" if has_distribution else "point_reference_unverified" if has_point else "unavailable",
            "provenance": "unverified",
            "point_reference_ms": historical["value"] if not has_distribution else None,
            "distribution": historical["statistics"] if has_distribution else None,
            "percentage_change": {key: None for key in STATISTICS},
            "comparison_note": "Displayed as legacy reference only; event and clock compatibility are unverified.",
        }
        compatibility = _comparison_compatibility(previous, latest_run, metric) if previous else "unavailable"
        previous_comparison = _metric_comparison(current, previous["metrics"].get(metric)) if previous else None
        comparisons["previous_unique_capture"][metric] = (
            {"status": compatibility, **previous_comparison}
            if compatibility == "same_metric_definition" and previous_comparison and previous_comparison["reference"] and previous_comparison["current"]
            else {"status": compatibility, "percentage_change": {key: None for key in STATISTICS}}
        )
    return {
        "schema_version": 2,
        "generated_at": timestamp,
        "baseline_id": baseline.get("baseline_id"),
        "latest_run_id": latest_run["run_id"],
        "totals": capture_info["totals"],
        "runs": rows,
        "comparisons": comparisons,
        "clock_note": CLOCK_NOTE,
        "baseline_note": LEGACY_NOTE,
        "session_note": SESSION_NOTE,
        "percentile_method": "nearest rank (ceil(p * n))",
    }


def _fmt(value: Any) -> str:
    return f"{value:.2f}" if isinstance(value, (int, float)) else "unavailable"


def _format_changes(changes: dict[str, Any] | None) -> str:
    if not changes:
        return "unavailable"
    parts = [
        f"{label} {changes.get(key):+.2f}%"
        for key, label in (("average", "avg"), ("minimum", "min"), ("maximum", "max"), ("p50", "P50"), ("p95", "P95"))
        if isinstance(changes.get(key), (int, float))
    ]
    return "; ".join(parts) if parts else "unavailable"


def _metadata_line(metadata: dict[str, Any]) -> str:
    fields = (
        ("transport", "transport"), ("transport_mode", "transport mode"), ("provider", "provider"), ("model", "model"),
        ("browser", "browser"), ("browser_version", "browser version"),
        ("operating_system", "OS"), ("device", "device"), ("session_id", "session"),
        ("capture_id", "capture"), ("independent_sessions", "independent sessions"),
        ("export_id", "export"),
        ("test_datetime", "test time"), ("audio_configuration", "audio config"),
    )
    return "; ".join(f"{label}: {metadata.get(key, UNKNOWN)}" for key, label in fields)


def render_report(summary: dict[str, Any]) -> str:
    lines = [
        "# Latency benchmark comparison", "", f"Generated: `{summary['generated_at']}`", "",
        "## Capture inventory", "",
        f"- Total exported files: {summary['totals']['total_exported_files']}",
        f"- Unique captures: {summary['totals']['unique_captures']}",
        f"- Duplicate exports: {summary['totals']['duplicate_exports']}",
        f"- Duplicate exports by capture ID: {summary['totals']['duplicate_exports_by_capture_id']}",
        f"- Duplicate exports by legacy turn hash: {summary['totals']['duplicate_exports_by_legacy_hash']}",
        f"- Independent captures with identical turn content: {summary['totals']['independent_captures_with_identical_turn_content']}",
        f"- Legacy files using hash fallback: {summary['totals']['legacy_hash_fallback_files']}",
        f"- Completed turns across all files: {summary['totals']['total_completed_turns_exported']}",
        f"- Completed turns in unique captures: {summary['totals']['unique_completed_turns']}",
        f"- Known independent sessions: {summary['totals']['known_independent_sessions']}",
        f"- Captures with unknown session count: {summary['totals']['captures_with_unknown_session_count']}", "",
        CLOCK_NOTE, LEGACY_NOTE, SESSION_NOTE,
        "Historical values below are references only. No historical percentage reduction is calculated.",
        "Optimized-run changes compare independent captures with the same named metric; they are descriptive and do not establish statistical significance.",
        "P50/P95 use nearest-rank percentiles. Chunk interval sample counts are chunks, while other metric sample counts are turns.", "",
        "## Captures", "", "| Capture | File | Turns | Identity method | Turn hash integrity | Same content as independent capture | Independent sessions | Metadata |", "|---|---|---:|---|---|---|---:|---|",
    ]
    for run in summary["runs"]:
        if run["run_id"] == summary["baseline_id"]:
            continue
        lines.append(
            f"| {run['label']} (`{run['run_id']}`) | {run.get('path') or 'legacy baseline'} | "
            f"{run.get('turn_count', run['sample_count'])} | {run.get('dedup_method', 'legacy_baseline')} | "
            f"{run.get('turns_hash_status', 'unavailable')} | {run.get('identical_turn_content_independent_capture', False)} | "
            f"{run.get('independent_sessions', UNKNOWN)} | "
            f"{_metadata_line(run.get('metadata', {}))} |"
        )
    lines.extend(["", "## Metric distributions", ""])
    for metric, label in METRICS.items():
        lines.extend([
            f"### {label}", "",
            "| Capture | Turn count | Metric samples | Legacy reference | Average | Min | Max | P50 | P95 | Historical compatibility | Change vs previous unique capture |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|",
        ])
        for run in summary["runs"]:
            stats = run["metrics"].get(metric)
            baseline = run["run_id"] == summary["baseline_id"]
            if stats is None:
                values = ["unavailable"] * 8
            else:
                values = [
                    str(run.get("turn_count", run["sample_count"])),
                    str(stats.get("count", "unavailable")),
                    _fmt(stats.get("value")) if baseline else "unavailable",
                    _fmt(stats.get("average")), _fmt(stats.get("minimum")), _fmt(stats.get("maximum")),
                    _fmt(stats.get("p50")), _fmt(stats.get("p95")),
                ]
            history = summary["comparisons"]["historical_baseline"][metric]
            compatibility = "legacy unverified reference" if baseline else f"not comparable ({history['status']})"
            changes = summary["comparisons"]["previous_unique_capture"][metric]
            change_text = (
                _format_changes(changes.get("percentage_change"))
                if run["run_id"] == summary["latest_run_id"] and changes.get("status") == "same_metric_definition"
                else changes.get("status", "unavailable") if run["run_id"] == summary["latest_run_id"]
                else "unavailable"
            )
            lines.append(
                f"| {run['label']} (`{run['run_id']}`) | {values[0]} | {values[1]} | {values[2]} | {values[3]} | "
                f"{values[4]} | {values[5]} | {values[6]} | {values[7]} | {compatibility} | {change_text} |"
            )
        lines.append("")
    lines.extend([
        "## Historical references", "",
        "Historical scalar values are shown only as point references; they are not treated as averages or P50 values.",
        "Legacy playback-completion statistics are preserved with their original count, average, min, max, P50, and P95, but have unverified measurement provenance.",
        "", "## Aggregate JSON", "", "The matching JSON summary contains the same totals, capture metadata, duplicate relationships, metric statistics, and comparison statuses. Raw run files remain unchanged.", "",
    ])
    return "\n".join(lines)


def create_run(
    export: dict[str, Any], baseline: dict[str, Any], timestamp: str,
    prior_runs: list[dict[str, Any]] | None = None,
    metadata_overrides: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    turns = export.get("completed_turns")
    if not isinstance(turns, list) or not turns or not all(isinstance(turn, dict) for turn in turns):
        raise ValueError("Export must contain at least one completed turn")
    statistics = summarize_turns(turns)
    metadata = _metadata_for_export(export.get("metadata"), turns, timestamp, metadata_overrides)
    digest = hash_turns(turns)
    current = {
        "run_id": timestamp, "sample_count": len(turns), "turn_count": len(turns),
        "metrics": statistics, "metadata": metadata, "turns_sha256": digest,
        "turns_hash_status": "computed",
    }
    historical = baseline.get("metrics_ms", {})
    before_after: dict[str, Any] = {}
    for metric, label in METRICS.items():
        historical_metric = historical.get(BASELINE_KEYS.get(metric, ""), {})
        before_after[metric] = {
            "status": "legacy_reference_unverified" if historical_metric.get("value") is not None or historical_metric.get("statistics") else "unavailable",
            "label": label,
            "legacy_point_reference_ms": historical_metric.get("value"),
            "legacy_distribution": historical_metric.get("statistics"),
            "after": statistics[metric],
            "percentage_change": None,
        }
    run = {
        "schema_version": 2,
        "run_id": timestamp,
        "source": "new_frontend_capture",
        "baseline_id": baseline.get("baseline_id"),
        "metadata": metadata,
        "completed_turns": len(turns),
        "turns_sha256": digest,
        "turns_hash_status": "computed",
        "metric_statistics": statistics,
        "turns": turns,
        "before_after": before_after,
        "clock_note": CLOCK_NOTE,
    }
    latest = {**current, "path": "latest export"}
    summary = create_comparison_summary(baseline, prior_runs or [], latest, timestamp)
    return run, render_report(summary)


def save_export(
    export_path: Path,
    *,
    now: datetime | None = None,
    runs_path: Path = RUNS_PATH,
    metadata_overrides: dict[str, Any] | None = None,
) -> tuple[Path, Path, Path]:
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    export = json.loads(export_path.read_text(encoding="utf-8"))
    timestamp = (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    prior_runs = discover_runs(runs_path)
    run, _ = create_run(export, baseline, timestamp, prior_runs, metadata_overrides)
    latest = {
        "run_id": timestamp, "sample_count": run["completed_turns"], "turn_count": run["completed_turns"],
        "metrics": run["metric_statistics"], "metadata": run["metadata"],
        "turns_sha256": run["turns_sha256"], "path": "latest export",
    }
    summary = create_comparison_summary(baseline, prior_runs, latest, timestamp)
    report = render_report(summary)
    runs_path.mkdir(parents=True, exist_ok=True)
    stem = f"run-{timestamp}"
    suffix = 0
    while True:
        suffix_text = f"-{suffix:02d}" if suffix else ""
        run_path = runs_path / f"{stem}{suffix_text}.json"
        report_path = runs_path / f"comparison-{timestamp}{suffix_text}.md"
        summary_path = runs_path / f"summary-{timestamp}{suffix_text}.json"
        if not any(path.exists() for path in (run_path, report_path, summary_path)):
            break
        suffix += 1
    run_path.write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
    report_path.write_text(report, encoding="utf-8")
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return run_path, report_path, summary_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frontend_export", type=Path, help="JSON downloaded from the conversation diagnostics panel")
    parser.add_argument("--metadata", action="append", default=[], metavar="KEY=VALUE", help="Explicit metadata override; VALUE may be JSON")
    args = parser.parse_args()
    overrides: dict[str, Any] = {}
    for item in args.metadata:
        if "=" not in item:
            parser.error(f"metadata override must use KEY=VALUE: {item}")
        key, value = item.split("=", 1)
        try:
            overrides[key] = json.loads(value)
        except json.JSONDecodeError:
            overrides[key] = value
    run_path, report_path, summary_path = save_export(args.frontend_export, metadata_overrides=overrides)
    print(f"Saved raw benchmark run: {run_path}")
    print(f"Saved comparison report: {report_path}")
    print(f"Saved aggregate summary: {summary_path}")


if __name__ == "__main__":
    main()
