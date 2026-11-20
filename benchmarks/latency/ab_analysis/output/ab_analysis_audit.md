# Buffered vs Incremental A/B results audit

Audited the generated `per_turn_results.csv` and traced the high TTFT observations to their original JSON turns. No measurements were removed, changed, or excluded.

## TTFT outliers

Using Tukey's upper fence separately for each mode (Q3 + 1.5 × IQR), the Buffered fence is 1,527.5 ms and the Incremental fence is 1,025.5 ms. These fences identify all three high values in the 30-turn data:

| Experiment | Turn | Buffered TTFT (ms) | Incremental TTFT (ms) | Improvement | Note |
|---|---:|---:|---:|---:|---|
| 2 | 2 | 2,083 | 629 | +69.80% | Buffered-side outlier |
| 2 | 8 | 1,073 | 4,869 | -353.77% | Incremental-side outlier |
| 3 | 1 | 1,858 | 762 | +58.99% | Buffered-side outlier |

The 4,869 ms value is the only Incremental TTFT outlier by this rule. On the same turn index, First Audio is 4,870 ms Incremental and 7,010 ms Buffered. Thus Incremental First Audio is also unusually high relative to its other turns, while the Buffered value is in the range typical of Buffered mode. The two Buffered TTFT outlier turns have First Audio values of 7,916 ms and 8,410 ms respectively; those are not unusual for Buffered mode, where audio is delivered after generation completes.

## Timing and metadata evidence

For Experiment 2 Incremental, turn 8 is timestamped `2026-11-15T21:44:07.848Z`; its adjacent TTFT values are 741 ms (turn 7) and 967 ms (turn 9). The turn reports backend first Gemini audio at 4,867.1 ms, backend first audio sent at 4,868.2 ms, browser first audio at 4,870 ms, and TTFT at 4,869 ms. The close backend/browser readings indicate the delay occurred before or as the first Gemini audio arrived, rather than a large delay only in browser receipt. Playback start follows at 4,947 ms. The same turn's playback completes at 11,146 ms.

The files contain session-level test timestamps, and database exports contain per-turn timestamps; the first Buffered export is a downloaded export without a `turn_timestamps` array. They do not contain network telemetry, server load, event-loop/scheduler traces, or prompt text/IDs. Therefore a transient network/model-service delay or scheduling pause is plausible, but the exports cannot establish its cause. Experiment 2's Buffered run is dated November 19 while its Incremental run is dated November 15, so this pair also was not collected contemporaneously. The metadata does not show a browser, device, model, provider, transport, or audio-configuration difference that explains the spike.

## Aggregate calculation check

The output statistics are arithmetically consistent, but the phrase “aggregate improvement” depends on which quantity is averaged:

- **Mean of the 30 per-turn improvement percentages:** +0.72%. This is the `per_turn` improvement mean in `metric_statistics.csv`; each turn's percentage is calculated as `(Buffered − Incremental) / Buffered × 100` before averaging. The median paired-turn improvement is +10.72%.
- **Improvement from pooled per-turn means:** Buffered mean 954.30 ms and Incremental mean 900.53 ms yield +5.63% using the same formula on those two means. This is a ratio of means, not the mean of paired percentages.
- **Mean of the three session-level improvement percentages:** +6.24%. The session percentages are +4.78% (Experiment 1), -0.34% (Experiment 2), and +14.27% (Experiment 3). Each session first averages its own ten turns, then calculates its percentage; the three sessions are then weighted equally.

These values differ because averaging ratios is not equivalent to taking a ratio of averages, and the per-session calculation weights each experiment equally while the pooled per-turn calculation gives each turn equal weight. The 4,869 ms observation contributes a very large negative per-turn percentage, so it materially depresses the **mean paired-turn percentage**. With all observations retained, that mean still narrowly favors Incremental (+0.72%); the median paired-turn percentage, pooled-mean comparison, and mean session percentage also favor Incremental. The result is not uniform: Experiment 2's session-level comparison is slightly unfavorable, and only three independent sessions are represented. Treat the small per-turn mean advantage as sensitive to individual turns, not as evidence of a robust effect.
