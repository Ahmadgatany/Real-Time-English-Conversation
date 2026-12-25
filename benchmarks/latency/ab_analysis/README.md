# Buffered and Incremental latency analysis

`analyze_ab_experiments.py` reads one JSON export from each `Buffered` and `Incremental` experiment folder under a supplied directory. It does not read `benchmarks/latency/runs/` or `baseline.json`.

The analyzer reports time to first text (TTFT), first browser audio, playback start, and playback completion. It validates export metadata, IDs, counts, and turn ordering. Turns are paired by array position; exports do not contain prompt text or IDs, so prompt equivalence cannot be confirmed. Invalid or missing metric values remain visible in the per-turn CSV and validation counts and are excluded from numeric statistics with their omissions reported. Improvement is `(Buffered - Incremental) / Buffered * 100`; positive values favor Incremental. P95 uses nearest rank.

Run from the repository root, replacing the example path with a directory containing the paired experiment folders:

```powershell
python benchmarks/latency/ab_analysis/analyze_ab_experiments.py "C:\path\to\paired-experiments"
```

Output defaults to this directory's `output/` subfolder. To select another output directory:

```powershell
python benchmarks/latency/ab_analysis/analyze_ab_experiments.py "C:\path\to\paired-experiments" --output-dir "C:\path\to\results"
```

The generated files are a Markdown report and four CSVs: per-turn results, per-session results, metric statistics, and validation issues. Review validation issues and the audit before drawing conclusions. The committed General Conversation analysis is directional evidence from the included captures, not a production latency guarantee.
