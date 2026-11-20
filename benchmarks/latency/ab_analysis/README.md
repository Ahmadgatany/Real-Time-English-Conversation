# Buffered / Incremental experiment analysis

This tool reads one JSON export from each `<experiment> Buffered` and `<experiment> Incremental` folder. It discovers only the supplied input directory; it does not read `benchmarks/latency/runs/` or `baseline.json`.

Metrics are TTFT (`end_of_speech_to_first_text_ms`), first browser audio (`frontend_end_of_speech_to_first_audio_ms`), playback start (`frontend_end_of_speech_to_playback_start_ms`), and playback complete (`frontend_playback_complete_ms`). It validates the actual export metadata, IDs, counts and turn ordering. Turns are paired by array position. The inspected exports contain no prompt text or prompt IDs, so matching prompt content cannot be verified.

Missing and invalid metric values remain visible in the per-turn CSV and validation counts. They are excluded from numeric statistics only with their omission reported. Improvement is `(Buffered - Incremental) / Buffered * 100`; positive values favor Incremental. P95 uses nearest rank.

Outputs default to this folder's `output` subfolder. Generated files are a Markdown report and four CSVs: per-turn results, per-session results, metric statistics and validation issues.

PowerShell:

```powershell
python "benchmarks/latency/ab_analysis/analyze_ab_experiments.py" "C:\Users\User\Downloads\تجربة المحادثات"
```

To choose an output directory:

```powershell
python "benchmarks/latency/ab_analysis/analyze_ab_experiments.py" "C:\Users\User\Downloads\تجربة المحادثات" --output-dir "benchmarks/latency/ab_analysis/output"
```
