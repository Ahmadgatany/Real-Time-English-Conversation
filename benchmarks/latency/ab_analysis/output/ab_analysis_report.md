# Buffered vs Incremental A/B benchmark analysis

Input folder: `C:\Users\User\Downloads\تجربة المحادثات`

Matched experiment pairs: 3

## Validation

The exports identify turns by array position. Where `turn_timestamps` exists, chronological order is checked. These files contain no prompt text or prompt IDs, so matching prompt content/order across the separate sessions cannot be independently confirmed.

| Experiment | Compatible | Buffered turns | Incremental turns | Buffered conversation | Incremental conversation |
|---|---:|---:|---:|---|---|
| التجربة 1 | True | 10 | 10 | 93add6a8-010a-4645-89f2-81784bc8ed2f | 706c67a1-c982-4c09-b969-ce80782104ae |
| التجربة 2 | True | 10 | 10 | c7015b0f-3703-4c54-91d7-89c4ea45a810 | d43a4553-8eff-4950-91ab-a1b336c87568 |
| التجربة 3 | True | 10 | 10 | 91c44a69-61d8-4af9-a7a3-523e9ca9d4f2 | 0b2b3d30-791f-4c23-aa0c-a48e497c0d27 |

## Metric statistics

P95 uses the nearest-rank definition. Per-session statistics use each session’s mean across its valid turns. Invalid and missing values are counted in `invalid_or_missing`; they are not imputed. Improvement is `(Buffered − Incremental) / Buffered × 100`; positive values favor Incremental.

| Unit | Metric | Mode | Count | Invalid/missing | Mean | Median | P95 | Min | Max |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| per_turn | TTFT | buffered | 30 | 0 | 954.30 | 812.50 | 1858.00 | 648.00 | 2083.00 |
| per_turn | TTFT | incremental | 30 | 0 | 900.53 | 758.50 | 967.00 | 628.00 | 4869.00 |
| per_turn | TTFT | improvement_percent | 30 | 0 | 0.72 | 10.72 | 58.99 | -353.77 | 69.80 |
| per_turn | First audio | buffered | 30 | 0 | 8414.43 | 8252.50 | 10995.00 | 6272.00 | 13775.00 |
| per_turn | First audio | incremental | 30 | 0 | 901.87 | 760.50 | 968.00 | 629.00 | 4870.00 |
| per_turn | First audio | improvement_percent | 30 | 0 | 88.72 | 90.87 | 93.47 | 30.53 | 94.45 |
| per_turn | Playback start | buffered | 30 | 0 | 8569.30 | 8392.00 | 11126.00 | 6372.00 | 14057.00 |
| per_turn | Playback start | incremental | 30 | 0 | 982.67 | 837.50 | 1047.00 | 710.00 | 4947.00 |
| per_turn | Playback start | improvement_percent | 30 | 0 | 87.97 | 90.03 | 92.76 | 31.22 | 94.01 |
| per_turn | Playback complete | buffered | 30 | 0 | 15953.83 | 15392.50 | 21250.00 | 11551.00 | 27029.00 |
| per_turn | Playback complete | incremental | 30 | 0 | 8101.67 | 7740.50 | 10699.00 | 6578.00 | 11146.00 |
| per_turn | Playback complete | improvement_percent | 30 | 0 | 48.01 | 48.02 | 62.68 | 14.85 | 65.41 |
| per_session | TTFT | buffered | 3 | 0 | 954.30 | 883.50 | 1159.50 | 819.90 | 1159.50 |
| per_session | TTFT | incremental | 3 | 0 | 900.53 | 780.70 | 1163.50 | 757.40 | 1163.50 |
| per_session | TTFT | improvement_percent | 3 | 0 | 6.24 | 4.78 | 14.27 | -0.34 | 14.27 |
| per_session | First audio | buffered | 3 | 0 | 8414.43 | 8656.10 | 8818.30 | 7768.90 | 8818.30 |
| per_session | First audio | incremental | 3 | 0 | 901.87 | 781.90 | 1164.70 | 759.00 | 1164.70 |
| per_session | First audio | improvement_percent | 3 | 0 | 89.12 | 90.97 | 91.39 | 85.01 | 91.39 |
| per_session | Playback start | buffered | 3 | 0 | 8569.30 | 8764.40 | 9001.90 | 7941.60 | 9001.90 |
| per_session | Playback start | incremental | 3 | 0 | 982.67 | 862.60 | 1245.30 | 840.10 | 1245.30 |
| per_session | Playback start | improvement_percent | 3 | 0 | 88.38 | 90.16 | 90.67 | 84.32 | 90.67 |
| per_session | Playback complete | buffered | 3 | 0 | 15953.83 | 16536.00 | 16854.20 | 14471.30 | 16854.20 |
| per_session | Playback complete | incremental | 3 | 0 | 8101.67 | 8235.60 | 8361.30 | 7708.10 | 8361.30 |
| per_session | Playback complete | improvement_percent | 3 | 0 | 48.93 | 49.44 | 54.27 | 43.09 | 54.27 |

## Validation issues

- **التجربة 1 / prompt_order_unverifiable:** No prompt text or prompt IDs are present; turns are paired by array position only
- **التجربة 2 / prompt_order_unverifiable:** No prompt text or prompt IDs are present; turns are paired by array position only
- **التجربة 3 / prompt_order_unverifiable:** No prompt text or prompt IDs are present; turns are paired by array position only

## Output files

- `per_session_results.csv`: one row per experiment and metric.
- `per_turn_results.csv`: positional turn comparisons, including missing/incompatible rows.
- `metric_statistics.csv`: mean, median, P95, minimum, maximum, count, and invalid/missing count.
- `validation_issues.csv`: explicit validation findings.
