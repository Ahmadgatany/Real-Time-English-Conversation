import json
from datetime import datetime, timezone
from pathlib import Path

from scripts.save_latency_benchmark import (
    create_comparison_summary,
    create_run,
    discover_runs,
    hash_turns,
    _metadata_for_export,
    save_export,
    summarize,
)


def test_summarize_uses_nearest_rank_percentiles() -> None:
    assert summarize([9, 1, 5, 3, 7]) == {
        "count": 5,
        "average": 5.0,
        "minimum": 1.0,
        "maximum": 9.0,
        "p50": 5.0,
        "p95": 9.0,
    }
    assert summarize([]) is None


def test_historical_comparison_marks_unavailable_distributions() -> None:
    baseline = {
        "baseline_id": "history",
        "metrics_ms": {
            "ttft": {"value": 901, "statistics": None},
            "playback_complete": {"statistics": {"count": 10, "average": 13136, "p50": 13309}},
        },
    }
    export = {"metadata": {"model": "gemini-3.8-live"}, "completed_turns": [
        {"end_of_speech_to_first_text_ms": 600, "frontend_playback_complete_ms": 10_000},
        {"end_of_speech_to_first_text_ms": 700, "frontend_playback_complete_ms": 12_000},
    ]}
    run, report = create_run(export, baseline, "20261030T000000.000000Z")
    assert run["metric_statistics"]["end_of_speech_to_first_text_ms"]["count"] == 2
    assert run["before_after"]["end_of_speech_to_first_text_ms"]["status"] == "legacy_reference_unverified"
    assert run["before_after"]["end_of_speech_to_first_text_ms"]["percentage_change"] is None
    complete = run["before_after"]["frontend_playback_complete_ms"]
    assert complete["status"] == "legacy_reference_unverified"
    assert complete["legacy_distribution"]["average"] == 13136
    assert complete["percentage_change"] is None
    assert "legacy reference data with unverified" in report


def test_save_export_creates_unique_files_and_keeps_baseline_unchanged(tmp_path: Path, monkeypatch) -> None:
    import scripts.save_latency_benchmark as benchmark

    baseline = {"baseline_id": "immutable", "metrics_ms": {}}
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(json.dumps(baseline), encoding="utf-8")
    export_path = tmp_path / "export.json"
    export_path.write_text(json.dumps({"completed_turns": [{"frontend_playback_complete_ms": 100}]}), encoding="utf-8")
    monkeypatch.setattr(benchmark, "BASELINE_PATH", baseline_path)
    fixed_time = datetime(2026, 10, 30, tzinfo=timezone.utc)

    first = save_export(export_path, now=fixed_time, runs_path=tmp_path / "runs")
    second = save_export(export_path, now=fixed_time, runs_path=tmp_path / "runs")
    assert first[0] != second[0]
    assert first[0].exists() and first[1].exists() and second[0].exists() and second[1].exists()
    assert first[2].exists() and second[2].exists()
    summary = json.loads(second[2].read_text(encoding="utf-8"))
    assert summary["runs"][-1]["label"] == "Latest capture (duplicate export of 20261030T000000.000000Z)"
    assert summary["totals"]["total_exported_files"] == 2
    assert summary["totals"]["unique_captures"] == 1
    assert summary["totals"]["duplicate_exports"] == 1
    assert all("turns" not in run for run in summary["runs"])
    assert json.loads(baseline_path.read_text(encoding="utf-8")) == baseline


def test_comparison_discovers_and_compares_every_prior_run_without_raw_turns(tmp_path: Path) -> None:
    old_run_path = tmp_path / "run-20261031T000000.000000Z.json"
    old_run_path.write_text(json.dumps({
        "run_id": "20261031T000000.000000Z",
        "completed_turns": 7,
        "metadata": {"transport": "live_pcm", "transport_mode": "incremental_gemini_live_pcm", "provider": "gemini", "model": "gemini-3.8-live", "browser": "Chrome", "browser_version": "130", "operating_system": "Windows"},
        "metric_statistics": {
            "end_of_speech_to_first_text_ms": {
                "count": 7, "average": 100, "minimum": 80, "maximum": 120, "p50": 100, "p95": 120,
            },
        },
        "turns": [{"end_of_speech_to_first_text_ms": 100}],
    }), encoding="utf-8")
    prior = discover_runs(tmp_path)
    assert len(prior) == 1
    assert prior[0]["sample_count"] == 7

    baseline = {
        "baseline_id": "historical-10", "completed_turns": 10,
        "metrics_ms": {"ttft": {"value": 90, "statistics": None}},
    }
    latest = {
        "run_id": "20261104T000000.000000Z", "sample_count": 11,
        "metadata": {"transport": "live_pcm", "transport_mode": "incremental_gemini_live_pcm", "provider": "gemini", "model": "gemini-3.8-live", "browser": "Chrome", "browser_version": "130", "operating_system": "Windows"},
        "metrics": {
            "end_of_speech_to_first_text_ms": {
                "count": 11, "average": 110, "minimum": 90, "maximum": 130, "p50": 110, "p95": 130,
            },
        },
    }
    summary = create_comparison_summary(baseline, prior, latest, latest["run_id"])
    labels = [run["label"] for run in summary["runs"]]
    assert labels == ["Legacy historical baseline", "Previous unique capture", "Latest capture"]
    assert [run["sample_count"] for run in summary["runs"]] == [10, 7, 11]
    comparison = summary["comparisons"]["historical_baseline"]["end_of_speech_to_first_text_ms"]
    assert comparison["status"] == "point_reference_unverified"
    assert comparison["percentage_change"]["average"] is None
    previous_comparison = summary["comparisons"]["previous_unique_capture"]["end_of_speech_to_first_text_ms"]
    assert previous_comparison["status"] == "same_metric_definition"
    assert previous_comparison["percentage_change"]["average"] == 10.0
    assert all("turns" not in run for run in summary["runs"])


def test_hashes_normalized_turn_arrays_and_distinguishes_data() -> None:
    turns = [{"b": 2.0, "a": 1, "nested": {"z": 4, "x": 3}}]
    reordered = [{"nested": {"x": 3.0, "z": 4.0}, "a": 1.0, "b": 2}]
    different = [{"a": 1, "b": 9, "nested": {"x": 3, "z": 4}}]
    assert hash_turns(turns) == hash_turns(reordered)
    assert hash_turns(turns) != hash_turns(different)


def test_duplicate_exports_are_excluded_from_previous_unique_capture(tmp_path: Path) -> None:
    turns = [{"end_of_speech_to_first_text_ms": 100}]
    stats = {"end_of_speech_to_first_text_ms": {"count": 1, "average": 100, "minimum": 100, "maximum": 100, "p50": 100, "p95": 100}}
    for run_id in ("20261101T000000.000000Z", "20261102T000000.000000Z"):
        (tmp_path / f"run-{run_id}.json").write_text(json.dumps({
            "run_id": run_id, "completed_turns": 1,
            "metadata": {"provider": "gemini", "model": "gemini-3.8-live", "transport_mode": "incremental_gemini_live_pcm", "browser": "Chrome", "browser_version": "130", "operating_system": "Windows"},
            "metric_statistics": stats, "turns": turns,
        }), encoding="utf-8")
    prior = discover_runs(tmp_path)
    latest_turns = [{"end_of_speech_to_first_text_ms": 200}]
    latest = {
        "run_id": "20261103T000000.000000Z", "sample_count": 1, "turn_count": 1,
        "metadata": {"provider": "gemini", "model": "gemini-3.8-live", "transport_mode": "incremental_gemini_live_pcm", "browser": "Chrome", "browser_version": "130", "operating_system": "Windows"}, "turns_sha256": hash_turns(latest_turns),
        "metrics": {"end_of_speech_to_first_text_ms": {"count": 1, "average": 200, "minimum": 200, "maximum": 200, "p50": 200, "p95": 200}},
    }
    summary = create_comparison_summary({"baseline_id": "history", "completed_turns": 0, "metrics_ms": {}}, prior, latest, latest["run_id"])
    assert summary["totals"]["total_exported_files"] == 3
    assert summary["totals"]["unique_captures"] == 2
    assert summary["totals"]["duplicate_exports"] == 1
    assert summary["totals"]["unique_completed_turns"] == 2
    assert summary["runs"][2]["duplicate_of"] == "20261101T000000.000000Z"
    assert summary["comparisons"]["previous_unique_capture"]["end_of_speech_to_first_text_ms"]["status"] == "same_metric_definition"


def test_missing_and_unknown_metadata_and_old_export_compatibility() -> None:
    turns = [{"frontend_playback_complete_ms": 500}]
    metadata = _metadata_for_export({}, turns, "20261107T000000.000000Z")
    assert metadata["transport"] == "unknown"
    assert metadata["provider"] == "unknown"
    assert metadata["browser"] == "unknown"
    assert metadata["device"] == "unknown"
    assert metadata["capture_id"] == "unknown"
    assert metadata["independent_sessions"] == "unknown"
    assert metadata["completed_turns"] == 1
    assert metadata["test_datetime"] == "20261107T000000.000000Z"
    old_export = {"completed_turns": turns}
    run, _ = create_run(old_export, {"metrics_ms": {}}, "20261107T000000.000000Z")
    assert run["completed_turns"] == 1
    assert run["metadata"]["model"] == "unknown"
    assert run["turns_sha256"] == hash_turns(turns)


def test_explicit_import_metadata_overrides_unknown_values(tmp_path: Path, monkeypatch) -> None:
    import scripts.save_latency_benchmark as benchmark

    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(json.dumps({"baseline_id": "immutable", "metrics_ms": {}}), encoding="utf-8")
    export_path = tmp_path / "legacy-export.json"
    original_export = json.dumps({"completed_turns": [{"frontend_playback_complete_ms": 321}]})
    export_path.write_text(original_export, encoding="utf-8")
    monkeypatch.setattr(benchmark, "BASELINE_PATH", baseline_path)
    paths = save_export(
        export_path,
        now=datetime(2026, 11, 7, tzinfo=timezone.utc),
        runs_path=tmp_path / "runs",
        metadata_overrides={"browser": "Firefox", "independent_sessions": 2, "audio_configuration": {"sample_rate_hz": 24000}},
    )
    saved = json.loads(paths[0].read_text(encoding="utf-8"))
    assert saved["metadata"]["browser"] == "Firefox"
    assert saved["metadata"]["independent_sessions"] == 2
    assert saved["metadata"]["audio_configuration"] == {"sample_rate_hz": 24000}
    assert export_path.read_text(encoding="utf-8") == original_export
    assert json.loads(baseline_path.read_text(encoding="utf-8"))["baseline_id"] == "immutable"


def _write_run(path: Path, run_id: str, turns: list[dict], capture_id: str | None, export_id: str | None) -> None:
    from scripts.save_latency_benchmark import hash_turns, summarize_turns

    metadata = {}
    if capture_id is not None:
        metadata["capture_id"] = capture_id
    if export_id is not None:
        metadata["export_id"] = export_id
    path.write_text(json.dumps({
        "run_id": run_id, "completed_turns": len(turns), "metadata": metadata,
        "metric_statistics": summarize_turns(turns), "turns": turns,
        "turns_sha256": hash_turns(turns),
    }), encoding="utf-8")


def _summary_for_runs(runs_path: Path, latest_id: str):
    prior = [run for run in discover_runs(runs_path) if run["run_id"] != latest_id]
    latest_saved = next(run for run in discover_runs(runs_path) if run["run_id"] == latest_id)
    latest = {**latest_saved, "metrics": latest_saved["metrics"]}
    baseline = {"baseline_id": "baseline", "completed_turns": 0, "metrics_ms": {}}
    return create_comparison_summary(baseline, prior, latest, latest_id)


def test_same_capture_different_export_ids_are_duplicate_exports(tmp_path: Path) -> None:
    capture_id = "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"
    _write_run(tmp_path / "run-20261101T000000.000000Z.json", "20261101T000000.000000Z", [{"v": 1}], capture_id, "b0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11")
    _write_run(tmp_path / "run-20261102T000000.000000Z.json", "20261102T000000.000000Z", [{"v": 2}], capture_id, "c0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11")
    summary = _summary_for_runs(tmp_path, "20261102T000000.000000Z")
    assert summary["totals"]["unique_captures"] == 1
    assert summary["totals"]["duplicate_exports"] == 1
    assert summary["totals"]["duplicate_exports_by_capture_id"] == 1
    assert summary["runs"][2]["label"] == "Latest capture (duplicate export of 20261101T000000.000000Z)"
    assert summary["runs"][2]["duplicate_of"] == "20261101T000000.000000Z"


def test_different_capture_ids_with_identical_turns_are_independent(tmp_path: Path) -> None:
    turns = [{"v": 1}]
    _write_run(tmp_path / "run-20261101T000000.000000Z.json", "20261101T000000.000000Z", turns, "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11", "b0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11")
    _write_run(tmp_path / "run-20261102T000000.000000Z.json", "20261102T000000.000000Z", turns, "c0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11", "d0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11")
    summary = _summary_for_runs(tmp_path, "20261102T000000.000000Z")
    assert summary["totals"]["unique_captures"] == 2
    assert summary["totals"]["duplicate_exports"] == 0
    assert summary["totals"]["independent_captures_with_identical_turn_content"] == 2
    assert all(run["identical_turn_content_independent_capture"] for run in summary["runs"][1:])


def test_repeated_exports_of_one_capture_count_once_but_different_turns_are_distinct(tmp_path: Path) -> None:
    capture_id = "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"
    _write_run(tmp_path / "run-20261101T000000.000000Z.json", "20261101T000000.000000Z", [{"v": 1}], capture_id, "b0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11")
    _write_run(tmp_path / "run-20261102T000000.000000Z.json", "20261102T000000.000000Z", [{"v": 1}], capture_id, "c0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11")
    _write_run(tmp_path / "run-20261103T000000.000000Z.json", "20261103T000000.000000Z", [{"v": 2}], "d0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11", "e0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11")
    summary = _summary_for_runs(tmp_path, "20261103T000000.000000Z")
    assert summary["totals"]["unique_captures"] == 2
    assert summary["totals"]["duplicate_exports"] == 1
    assert summary["totals"]["unique_completed_turns"] == 2


def test_different_capture_ids_with_different_turns_are_independent(tmp_path: Path) -> None:
    _write_run(tmp_path / "run-20261101T000000.000000Z.json", "20261101T000000.000000Z", [{"v": 1}], "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11", "b0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11")
    _write_run(tmp_path / "run-20261102T000000.000000Z.json", "20261102T000000.000000Z", [{"v": 2}], "c0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11", "d0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11")
    summary = _summary_for_runs(tmp_path, "20261102T000000.000000Z")
    assert summary["totals"]["unique_captures"] == 2
    assert summary["totals"]["duplicate_exports"] == 0
    assert summary["totals"]["unique_completed_turns"] == 2


def test_legacy_runs_without_ids_use_hash_fallback(tmp_path: Path) -> None:
    turns = [{"v": 1}]
    _write_run(tmp_path / "run-20261101T000000.000000Z.json", "20261101T000000.000000Z", turns, None, None)
    _write_run(tmp_path / "run-20261102T000000.000000Z.json", "20261102T000000.000000Z", turns, "invalid-capture-id", "invalid-export-id")
    summary = _summary_for_runs(tmp_path, "20261102T000000.000000Z")
    assert summary["totals"]["unique_captures"] == 1
    assert summary["totals"]["duplicate_exports_by_legacy_hash"] == 1
    assert summary["totals"]["legacy_hash_fallback_files"] == 2
    assert summary["runs"][1]["dedup_method"] == "turns_hash_legacy_fallback"


def test_missing_and_invalid_ids_are_not_treated_as_valid_capture_identity() -> None:
    turns = [{"v": 1}]
    missing = _metadata_for_export({}, turns, "20261107T000000.000000Z")
    invalid = _metadata_for_export({"capture_id": "not-a-uuid", "export_id": "also-invalid"}, turns, "20261107T000000.000000Z")
    assert missing["capture_id"] == "unknown"
    assert missing["export_id"] == "unknown"
    assert invalid["capture_id"] == "unknown"
    assert invalid["export_id"] == "unknown"
