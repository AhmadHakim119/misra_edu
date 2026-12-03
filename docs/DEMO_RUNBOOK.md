# MISRA demo runbook

Use a separate demo database and two prepared synthetic papers. Include a short written response and one diagram. Prepare the exam, key and scoring guide before the presentation. Keep a second, already processed copy of the demo assessment with one review concern and a downloadable sample export.

## Before the room opens

1. Start MariaDB and Redis. Create the demo schema with `python misra_backend/scripts/bootstrap_database.py --create`. Run the command without `--create` to check the database connection and schema. Start Uvicorn and one RQ worker with the same demo environment and storage. Confirm `/api/health` reports that Redis is available.
2. Decide which endpoint can receive the synthetic demo papers. Set `OCR_PROVIDER`, `SETUP_PROVIDER`, `GRADING_PROVIDER` and `VERIFICATION_PROVIDER` explicitly in the demo backend environment. Set the corresponding `_MODEL` variables to the endpoint models approved for the demo. OCR, diagram assessment and verification need image-capable models. For OpenRouter, use its server-side key and leave `OPENROUTER_ALLOW_PAID_FALLBACK=false` unless paid usage is approved. A direct paid model is billable even with fallback disabled.
3. In the browser profile that will present, open Account → AI setup, select **Server configuration**, then save. A fresh browser defaults to Fully local Qwen, so repeat this selection on a different browser. Confirm the displayed model routes, then process one synthetic paper as a preflight. Any provider change requires another preflight.
4. Keep the live run and the prepared fallback in separate assessments. Confirm the diagrams, flagged evidence, identity match and export screen in the fallback. Download and inspect the sample CSV. Close open tabs containing private records.

## Walkthrough

| Step | Expected screen and evidence |
| --- | --- |
| Open the assessment and choose Marking guide | The question maximum equals the exact criterion totals. The answer key and allowed alternatives are visible. |
| Review and approve | An instructor confirms the complete guide. Check the approval state before opening Upload papers. |
| Upload an individual synthetic PDF | One submission appears. The extraction job advances in Activity and links back to the paper. |
| Open Extraction | Match the extracted answer to the original page. Correct one prepared mapping or transcription and verify the saved change. |
| Start grading | For the diagram question, use image + text. Confirm a saved AI proposal with its source evidence and verification outcome. |
| Review the proposal | Show the evidence behind a review flag, record the instructor decision, and confirm the retained review history. |
| Open Results | Inspect inclusion and exclusion reasons, then download the synthetic CSV or workbook. |

If the provider fails or a job stalls, show its recorded state once and switch to the prepared assessment. A failed request is part of the demo outcome. The fallback demonstrates the saved review and export flow. Use only the synthetic papers during a public demo and reserve batch runs, migrations, grading-provider changes and private records for a separate supervised session.
