# eval_runs

`request.json` drives the GitHub Actions workflow `.github/workflows/eval-baseline.yml`:
pushing a change to it runs the Forge AI vs Forge AI baseline for the listed
rotations (seeds per rotation, split into parallel shards). The merged results
come back as the workflow artifact `ai-baseline-results` (one JSONL per rotation
plus `SUMMARY.md`) and are committed here as `ai_baseline_<rotation>.jsonl`.
See `python_wrapper/docs/EVAL.md`.
