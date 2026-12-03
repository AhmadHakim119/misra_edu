# Checked-text evaluation commands

Run from the repository root with Python 3.12. The comparator uses the same leading grade CSV columns as `scripts/compare-grading-workflows.py`. For the historical cohort, each CSV row represents a question total, with `criterion_id=question_total`. The raw baseline response preserves any per-criterion proposals. Missing marks are blank. `status`, `flagged`, and `hard_flagged` retain failure and review policy information. Per-answer request latency is in `raw.jsonl`. Paper workflow time and teacher time are blank until measured at their intended scope.

## Validate and dry-run

```powershell
$cohort = 'private/gphy-evaluation/pilot-v1/review-v2'
python eval/run_baseline.py --validate-only --cohort-root $cohort
python eval/run_baseline.py --dry-run --output private/misra-eval-2026-12/example-fake-baseline
python eval/compare.py --synthetic --gpt private/misra-eval-2026-12/example-fake-baseline/grades.csv --output private/misra-eval-2026-12/example-fake-report
```

Choose a new output path for each execution. The dry run uses only the checked-in synthetic fixture. The baseline writes a manifest, `raw.jsonl`, `grades.csv`, and a completion record with checksums. The comparator writes `results.md` and `results.json`. Its synthetic mode refuses live outputs and its frozen mode refuses fake outputs. Historical source files remain untouched.

## Live comparison after separate authorization

Confirm permission to send the frozen checked transcriptions to the specific provider and model first. Set `OPENAI_API_KEY` for OpenAI or `OPENROUTER_API_KEY` for OpenRouter. Use one model that accepts the registered JSON mode, temperature and token ceiling. Provider or model errors remain visible without changing settings or trying a fallback.

```powershell
$cohort = 'private/gphy-evaluation/pilot-v1/review-v2'
$env:MISRA_BASELINE_PROVIDER = 'openai'
$env:MISRA_BASELINE_MODEL = '<approved model ID>'
python eval/run_baseline.py --live --confirm-external-transcriptions --cohort-root $cohort --output private/misra-eval-2026-12/authorized-baseline-v1
python eval/compare.py --frozen-cohort $cohort --gpt private/misra-eval-2026-12/authorized-baseline-v1/grades.csv --output private/misra-eval-2026-12/comparison-v1
```

If a process is interrupted, preserve the partial output. The normal comparison requires a completed baseline and verifies the saved log and CSV checksums. Keep any separately authorized rerun of failed inputs as a separate effort with a deviation record and the original failed denominator.

The frozen mode imports both original MISRA arms. To score approved separate CSV exports with linked instructor decisions in `final_points`, supply `--reference`, `--misra-no-rag`, `--misra-bm25`, and `--gpt`. The `--teacher-b` file is optional and needs the same roster and scale. Keep both source and reviewed copies, and do not edit the archived results in place.
