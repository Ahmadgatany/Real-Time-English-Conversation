#!/usr/bin/env python3
"""Analyze paired Buffered/Incremental benchmark exports from experiment folders."""
from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID


METRICS = {
    "TTFT": "end_of_speech_to_first_text_ms",
    "First audio": "frontend_end_of_speech_to_first_audio_ms",
    "Playback start": "frontend_end_of_speech_to_playback_start_ms",
    "Playback complete": "frontend_playback_complete_ms",
}
EXPECTED_MODEL = "gemini-3.8-live"
MODES = ("buffered", "incremental")


@dataclass
class Export:
    experiment: str
    mode: str
    path: Path
    data: dict[str, Any]
    metadata: dict[str, Any]
    turns: list[Any]

    @property
    def conversation_id(self) -> str | None:
        value = self.data.get("conversation_id") or self.metadata.get("session_id")
        return value if isinstance(value, str) and value else None


def _read_export(path: Path, experiment: str, mode: str) -> Export:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("JSON root must be an object")
    metadata = data.get("metadata")
    turns = data.get("completed_turns")
    if not isinstance(metadata, dict):
        raise ValueError("metadata must be an object")
    if not isinstance(turns, list):
        raise ValueError("completed_turns must be an array")
    return Export(experiment, mode, path, data, metadata, turns)


def discover_exports(input_dir: Path) -> tuple[list[Export], list[dict[str, str]]]:
    """Discover one JSON export in each <experiment> Buffered/Incremental folder."""
    issues: list[dict[str, str]] = []
    exports: list[Export] = []
    if not input_dir.is_dir():
        raise FileNotFoundError(f"Input folder does not exist: {input_dir}")
    folders = [p for p in input_dir.iterdir() if p.is_dir()]
    for folder in sorted(folders):
        lower = folder.name.casefold()
        mode = next((m for m in MODES if lower.endswith(m)), None)
        if not mode:
            issues.append(_issue(folder.name, "unknown_folder", "Folder name must end in Buffered or Incremental"))
            continue
        experiment = folder.name[: -len(mode)].strip(" _-–")
        files = sorted(folder.glob("*.json"))
        if len(files) != 1:
            issues.append(_issue(experiment, "file_count", f"{folder.name}: expected exactly one JSON export; found {len(files)}"))
            continue
        try:
            exports.append(_read_export(files[0], experiment, mode))
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            issues.append(_issue(experiment, "invalid_export", f"{files[0]}: {exc}"))
    return exports, issues


def _issue(experiment: str, code: str, message: str) -> dict[str, str]:
    return {"experiment": experiment, "code": code, "message": message}


def _valid_id(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        UUID(value)
        return True
    except ValueError:
        return False


def _timestamp_order(export: Export) -> tuple[bool | None, str]:
    timestamps = export.data.get("turn_timestamps")
    if timestamps is None:
        return None, "turn_timestamps unavailable; array order used"
    if not isinstance(timestamps, list) or len(timestamps) != len(export.turns):
        return False, "turn_timestamps count does not match completed_turns"
    comparable = [str(v) for v in timestamps if isinstance(v, str) and v]
    if len(comparable) != len(timestamps):
        return False, "one or more turn timestamps are missing or invalid"
    return (comparable == sorted(comparable), "timestamps are chronological" if comparable == sorted(comparable) else "timestamps are out of chronological order")


def _metric_value(turn: Any, field: str) -> tuple[float | None, str]:
    if not isinstance(turn, dict):
        return None, "turn is not an object"
    value = turn.get(field)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None, "missing or non-numeric measurement"
    if not math.isfinite(float(value)):
        return None, "non-finite measurement"
    return float(value), ""


def _stats(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {"count": 0, "mean": None, "median": None, "p95": None, "min": None, "max": None}
    ordered = sorted(values)
    return {
        "count": len(values), "mean": statistics.fmean(values), "median": statistics.median(values),
        "p95": ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)], "min": ordered[0], "max": ordered[-1],
    }


def analyze(input_dir: Path) -> dict[str, Any]:
    exports, issues = discover_exports(input_dir)
    by_experiment: dict[str, dict[str, Export]] = {}
    for item in exports:
        slots = by_experiment.setdefault(item.experiment, {})
        if item.mode in slots:
            issues.append(_issue(item.experiment, "duplicate_mode", f"More than one {item.mode} export"))
        slots[item.mode] = item

    pairs: list[tuple[str, Export, Export, bool]] = []
    validations: list[dict[str, Any]] = []
    for experiment, slots in sorted(by_experiment.items()):
        compatible = True
        for mode in MODES:
            if mode not in slots:
                issues.append(_issue(experiment, "missing_mode", f"Missing {mode} export"))
        if not all(m in slots for m in MODES):
            continue
        buffered, incremental = slots["buffered"], slots["incremental"]
        for item in (buffered, incremental):
            mode_value = item.metadata.get("transport_mode") or item.metadata.get("outputTransportMode")
            if mode_value != item.mode:
                compatible = False
                issues.append(_issue(experiment, "transport_mode", f"{item.mode} file declares transport mode {mode_value!r}"))
            cid = item.conversation_id
            if not _valid_id(cid):
                compatible = False
                issues.append(_issue(experiment, "conversation_id", f"{item.mode} conversation/session ID is missing or invalid: {cid!r}"))
            root_cid, metadata_cid = item.data.get("conversation_id"), item.metadata.get("session_id")
            if root_cid and metadata_cid and root_cid != metadata_cid:
                compatible = False
                issues.append(_issue(experiment, "conversation_id_mismatch", f"{item.mode} root conversation_id differs from metadata.session_id"))
            capture_id = item.metadata.get("capture_id")
            if not _valid_id(capture_id):
                compatible = False
                issues.append(_issue(experiment, "capture_id", f"{item.mode} capture_id is missing or invalid: {capture_id!r}"))
            if item.metadata.get("model") != EXPECTED_MODEL:
                compatible = False
                issues.append(_issue(experiment, "model", f"{item.mode} model is {item.metadata.get('model')!r}, expected {EXPECTED_MODEL!r}"))
            if item.metadata.get("provider") != "gemini" or item.metadata.get("transport") != "live_pcm":
                compatible = False
                issues.append(_issue(experiment, "metadata", f"{item.mode} provider/transport are not gemini/live_pcm"))
            turn_ids = item.data.get("turn_ids")
            if turn_ids is not None and (not isinstance(turn_ids, list) or len(turn_ids) != len(item.turns) or len(set(turn_ids)) != len(turn_ids)):
                compatible = False
                issues.append(_issue(experiment, "turn_order", f"{item.mode} turn_ids are missing, duplicated, or do not align with completed_turns"))
            if not item.turns:
                compatible = False
                issues.append(_issue(experiment, "turn_count", f"{item.mode} export has no turns"))
            stated = item.metadata.get("completed_turns")
            if stated is not None and stated != len(item.turns):
                compatible = False
                issues.append(_issue(experiment, "turn_count", f"{item.mode} metadata says {stated} turns but array has {len(item.turns)}"))
            order_ok, order_note = _timestamp_order(item)
            if order_ok is False:
                compatible = False
                issues.append(_issue(experiment, "prompt_order", f"{item.mode}: {order_note}"))
        if buffered.metadata.get("model") != incremental.metadata.get("model"):
            compatible = False
            issues.append(_issue(experiment, "model_mismatch", "Buffered and Incremental model values differ"))
        common_metadata = ("provider", "model", "transport", "voiceMode", "conversationMode", "browser",
                           "browser_version", "operating_system", "device")
        for key in common_metadata:
            if not buffered.metadata.get(key) or not incremental.metadata.get(key):
                compatible = False
                issues.append(_issue(experiment, "metadata_missing", f"Missing paired metadata field {key}"))
            elif buffered.metadata.get(key) != incremental.metadata.get(key):
                compatible = False
                issues.append(_issue(experiment, "metadata_mismatch", f"Buffered and Incremental {key} values differ"))
        b_audio = buffered.metadata.get("audio_configuration", buffered.metadata.get("latencyConfig"))
        i_audio = incremental.metadata.get("audio_configuration", incremental.metadata.get("latencyConfig"))
        if not b_audio or not i_audio:
            compatible = False
            issues.append(_issue(experiment, "metadata_missing", "Audio configuration is missing from one or both exports"))
        elif b_audio != i_audio:
            compatible = False
            issues.append(_issue(experiment, "metadata_mismatch", "Buffered and Incremental audio configurations differ"))
        issues.append(_issue(experiment, "prompt_order_unverifiable", "No prompt text or prompt IDs are present; turns are paired by array position only"))
        if buffered.conversation_id == incremental.conversation_id:
            compatible = False
            issues.append(_issue(experiment, "conversation_id_pair", "Both modes share a conversation ID; expected separate sessions"))
        if buffered.metadata.get("capture_id") == incremental.metadata.get("capture_id"):
            compatible = False
            issues.append(_issue(experiment, "capture_id_pair", "Buffered and Incremental exports share a capture_id; separate captures are expected"))
        if len(buffered.turns) != len(incremental.turns):
            compatible = False
            issues.append(_issue(experiment, "turn_count_mismatch", f"Buffered={len(buffered.turns)}, Incremental={len(incremental.turns)}"))
        if len(buffered.turns) != len(incremental.turns):
            # Preserve available rows, but never claim a complete paired comparison.
            pass
        pairs.append((experiment, buffered, incremental, compatible))
        validations.append({
            "experiment": experiment, "compatible": compatible,
            "buffered_file": buffered.path.name, "incremental_file": incremental.path.name,
            "buffered_conversation_id": buffered.conversation_id, "incremental_conversation_id": incremental.conversation_id,
            "buffered_capture_id": buffered.metadata.get("capture_id"), "incremental_capture_id": incremental.metadata.get("capture_id"),
            "buffered_turns": len(buffered.turns), "incremental_turns": len(incremental.turns),
            "prompt_order_check": "array position; timestamps checked when present; prompt text/IDs absent",
        })

    turn_rows: list[dict[str, Any]] = []
    session_rows: list[dict[str, Any]] = []
    for experiment, buffered, incremental, compatible in pairs:
        per_mode: dict[str, dict[str, list[float]]] = {m: {label: [] for label in METRICS} for m in MODES}
        limit = max(len(buffered.turns), len(incremental.turns))
        for idx in range(limit):
            for label, field in METRICS.items():
                bv, be = _metric_value(buffered.turns[idx], field) if idx < len(buffered.turns) else (None, "turn missing")
                iv, ie = _metric_value(incremental.turns[idx], field) if idx < len(incremental.turns) else (None, "turn missing")
                paired = compatible and bv is not None and iv is not None
                improvement = ((bv - iv) / bv * 100) if paired and bv != 0 else (0.0 if paired and bv == 0 and iv == 0 else None)
                row = {"experiment": experiment, "turn_index": idx + 1, "metric": label,
                       "buffered_ms": bv, "incremental_ms": iv, "improvement_percent": improvement,
                       "paired_comparable": paired, "issue": "; ".join(x for x in (be, ie) if x) or ("incompatible session metadata" if not compatible else "")}
                turn_rows.append(row)
                if bv is not None: per_mode["buffered"][label].append(bv)
                if iv is not None: per_mode["incremental"][label].append(iv)
        for label in METRICS:
            bs, ins = _stats(per_mode["buffered"][label]), _stats(per_mode["incremental"][label])
            bmean, imean = bs["mean"], ins["mean"]
            improvement = ((bmean - imean) / bmean * 100) if compatible and bmean not in (None, 0) and imean is not None else None
            session_rows.append({"experiment": experiment, "metric": label, "buffered_mean_ms": bmean,
                                 "incremental_mean_ms": imean, "improvement_percent": improvement,
                                 "buffered_valid_turns": bs["count"], "incremental_valid_turns": ins["count"],
                                 "compatible": compatible})

    statistics_rows: list[dict[str, Any]] = []
    for unit, rows, value_fields in (("per_turn", turn_rows, ("buffered_ms", "incremental_ms")),
                                     ("per_session", session_rows, ("buffered_mean_ms", "incremental_mean_ms"))):
        for label in METRICS:
            subset = [r for r in rows if r["metric"] == label]
            for mode, field in zip(MODES, value_fields):
                vals = [float(r[field]) for r in subset if r[field] is not None]
                stats = _stats(vals)
                statistics_rows.append({"unit": unit, "metric": label, "mode": mode, **stats,
                                        "invalid_or_missing": len(subset) - len(vals)})
            improvement_vals = [r["improvement_percent"] for r in subset if r["improvement_percent"] is not None]
            statistics_rows.append({"unit": unit, "metric": label, "mode": "improvement_percent",
                                    **_stats([float(x) for x in improvement_vals]),
                                    "invalid_or_missing": len(subset) - len(improvement_vals)})
    return {"input_dir": str(input_dir), "experiments": len(pairs), "validations": validations,
            "issues": issues, "turn_rows": turn_rows, "session_rows": session_rows,
            "statistics_rows": statistics_rows}


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def write_outputs(result: dict[str, Any], output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(output_dir / "per_turn_results.csv", result["turn_rows"])
    _write_csv(output_dir / "per_session_results.csv", result["session_rows"])
    _write_csv(output_dir / "metric_statistics.csv", result["statistics_rows"])
    _write_csv(output_dir / "validation_issues.csv", result["issues"] or [{"experiment": "", "code": "none", "message": "No validation issues"}])
    lines = ["# Buffered vs Incremental A/B benchmark analysis", "",
             f"Input folder: `{result['input_dir']}`", "",
             f"Matched experiment pairs: {result['experiments']}", "",
             "## Validation", "",
             "The exports identify turns by array position. Where `turn_timestamps` exists, chronological order is checked. These files contain no prompt text or prompt IDs, so matching prompt content/order across the separate sessions cannot be independently confirmed.", "",
             "| Experiment | Compatible | Buffered turns | Incremental turns | Buffered conversation | Incremental conversation |", "|---|---:|---:|---:|---|---|"]
    for v in result["validations"]:
        lines.append(f"| {v['experiment']} | {v['compatible']} | {v['buffered_turns']} | {v['incremental_turns']} | {v['buffered_conversation_id']} | {v['incremental_conversation_id']} |")
    lines += ["", "## Metric statistics", "", "P95 uses the nearest-rank definition. Per-session statistics use each session’s mean across its valid turns. Invalid and missing values are counted in `invalid_or_missing`; they are not imputed. Improvement is `(Buffered − Incremental) / Buffered × 100`; positive values favor Incremental.", "",
              "| Unit | Metric | Mode | Count | Invalid/missing | Mean | Median | P95 | Min | Max |", "|---|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in result["statistics_rows"]:
        def fmt(x: Any) -> str: return "—" if x is None else f"{x:.2f}" if isinstance(x, (float, int)) else str(x)
        lines.append(f"| {r['unit']} | {r['metric']} | {r['mode']} | {r['count']} | {r['invalid_or_missing']} | {fmt(r['mean'])} | {fmt(r['median'])} | {fmt(r['p95'])} | {fmt(r['min'])} | {fmt(r['max'])} |")
    lines += ["", "## Validation issues", ""]
    if result["issues"]:
        for issue in result["issues"]: lines.append(f"- **{issue['experiment']} / {issue['code']}:** {issue['message']}")
    else:
        lines.append("No validation issues were found.")
    lines += ["", "## Output files", "", "- `per_session_results.csv`: one row per experiment and metric.", "- `per_turn_results.csv`: positional turn comparisons, including missing/incompatible rows.", "- `metric_statistics.csv`: mean, median, P95, minimum, maximum, count, and invalid/missing count.", "- `validation_issues.csv`: explicit validation findings.", ""]
    (output_dir / "ab_analysis_report.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input_dir", type=Path)
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).resolve().parent / "output")
    args = parser.parse_args()
    result = analyze(args.input_dir)
    write_outputs(result, args.output_dir)
    print(f"Analyzed {result['experiments']} paired experiments; found {len(result['issues'])} validation issue(s).")
    print(f"Report and CSV files: {args.output_dir}")


if __name__ == "__main__":
    main()
