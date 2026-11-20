import importlib.util
import json
from pathlib import Path
import sys


MODULE_PATH = Path(__file__).resolve().parents[2] / "benchmarks" / "latency" / "ab_analysis" / "analyze_ab_experiments.py"
SPEC = importlib.util.spec_from_file_location("ab_analysis", MODULE_PATH)
ab = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = ab
SPEC.loader.exec_module(ab)


def _export(folder: Path, mode: str, values: list[float], *, conversation: str, capture: str) -> Path:
    folder.mkdir(parents=True)
    turns = [{
        "end_of_speech_to_first_text_ms": n,
        "frontend_end_of_speech_to_first_audio_ms": n + 1,
        "frontend_end_of_speech_to_playback_start_ms": n + 2,
        "frontend_playback_complete_ms": n + 3,
    } for n in values]
    payload = {
        "schema_version": 2,
        "conversation_id": conversation,
        "metadata": {
            "provider": "gemini", "model": "gemini-3.8-live", "transport": "live_pcm",
            "transport_mode": mode, "capture_id": capture, "session_id": conversation,
            "completed_turns": len(turns), "voiceMode": "gemini", "conversationMode": "general",
            "browser": "Chrome", "browser_version": "157", "operating_system": "Windows",
            "device": {"platform": "Windows"}, "audio_configuration": {"sampleRateHz": 24000},
        },
        "completed_turns": turns,
        "turn_timestamps": [f"2026-11-19T10:00:{i:02d}Z" for i in range(len(turns))],
    }
    path = folder / "benchmark.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_analyzes_pair_and_outputs_all_csvs(tmp_path):
    source = tmp_path / "input"
    _export(source / "Experiment 1 Buffered", "buffered", [100, 200], conversation="11111111-1111-4111-8111-111111111111", capture="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    _export(source / "Experiment 1 Incremental", "incremental", [50, 100], conversation="22222222-2222-4222-8222-222222222222", capture="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
    result = ab.analyze(source)
    assert result["experiments"] == 1
    assert result["validations"][0]["compatible"] is True
    row = next(r for r in result["turn_rows"] if r["metric"] == "TTFT" and r["turn_index"] == 1)
    assert row["improvement_percent"] == 50
    output = tmp_path / "output"
    ab.write_outputs(result, output)
    assert {p.name for p in output.iterdir()} == {
        "ab_analysis_report.md", "per_turn_results.csv", "per_session_results.csv",
        "metric_statistics.csv", "validation_issues.csv",
    }


def test_missing_measurement_is_reported_not_silently_dropped(tmp_path):
    source = tmp_path / "input"
    _export(source / "Experiment 1 Buffered", "buffered", [100], conversation="11111111-1111-4111-8111-111111111111", capture="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    _export(source / "Experiment 1 Incremental", "incremental", [50], conversation="22222222-2222-4222-8222-222222222222", capture="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
    inc = next((source / "Experiment 1 Incremental").glob("*.json"))
    data = json.loads(inc.read_text())
    del data["completed_turns"][0]["frontend_playback_complete_ms"]
    inc.write_text(json.dumps(data), encoding="utf-8")
    result = ab.analyze(source)
    row = next(r for r in result["turn_rows"] if r["metric"] == "Playback complete")
    assert row["paired_comparable"] is False
    assert "missing" in row["issue"]
    stat = next(r for r in result["statistics_rows"] if r["unit"] == "per_turn" and r["metric"] == "Playback complete" and r["mode"] == "incremental")
    assert stat["count"] == 0
    assert stat["invalid_or_missing"] == 1
