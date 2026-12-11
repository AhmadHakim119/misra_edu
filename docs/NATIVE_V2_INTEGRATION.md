# Native v2 integration

## Checkout and storage

Compared the local native checkout against the frozen tag `eval-v1-frozen` (`00c080a8d27c8ed0ae2e3a75b747f635aa692dd2`) and the reference `v2-calibrated` worktree (`853929b285cdb4d9a714ade2056fac517fd1373b`). The reference adds backend and research code. It has no tracked changes under the native app directory. The local worktree also has existing instructor UI and worker edits.

The current models already have `submissions.status`, `error_message`, `page_count` and `unmatched_segments`, `processing_jobs.payload`, versioned `extraction_inventories.pages`, `answer_sources.ocr_segment`, `answers.review_reasons`, `grading_runs` and `review_labels`. Existing installations use the repository's processing-jobs, extraction-coverage and review-reasons upgrade scripts for those baseline features. The Extraction addition uses the existing job JSON and does not change the schema.

The reference adds `instructor_exemplars`, `course_staff_grants`, `grade_audit_heads`, `grade_audit_records`, `signed_export_manifests`, `assessment_retention_policies` and `assessment_purge_receipts`. The role enum adds `ta` and `auditor`. The scoped model egress SQLite ledger separately creates `assessment_route`, `paper_alias` and `egress_ledger`. Those stores are outside this port. No new tracked production migration for the reference's added tables or the role enum was found in the compared range. A fresh disposable schema can create the reference tables from its metadata. Existing installations need a reviewed additive migration and the role enum upgrade before enabling those features. No live schema inspection or upgrade was performed.

The existing CS3151 results screen is static archived data. It created no live grade or other database rows. Codex is the blind baseline (51/60 and 57/60 proposals). MISRA v1 returned 18/60 in each run. V2 matched 98/100 template pages, flagged all 20 papers and stopped before grading. Teacher marks remain sealed and grade agreement is unknown.

## Extraction · paper stopped by template checks

- **Problem.** On the old screen, an extraction block did not show the template finding beside the original. The private integration folder has the synthetic light desktop before view and after views in both themes at 1280 × 720 desktop and 412 × 839 mobile.
- **Change.** Show the original page index and any projected blank-cell or overflow region. Show ambiguous, missing, repeated and out-of-order pages as findings. Save an observation for this paper, then offer the existing original-page recovery path when a visible answer can be selected.
- **Keep.** Original pages, source provenance, approved guide, grading and evidence validation, institution authorization, confirmation for destructive actions, and prior grade and review records.
- **Acceptance.** A circled choice can be inspected and its observation survives a reload and retry on unchanged evidence. A continuation can be recovered into an answer source through preview and explicit confirmation. A rejected or stale observation write keeps the edit available. Alignment still blocks grading. The screen fits desktop/mobile in both themes.

The reference template schema and alignment code are now wired to the local OCR entry point as an opt-in geometry check. The worker consumes an operator-supplied, hash-checked `MISRA_CONFIRMED_TEMPLATE_FILE` for the matching institution and assessment. The optional local OpenCV and SciPy runtime is needed on that path. Once geometry passes, this checkout uses the existing **local** original-page OCR flow. The reference crop OCR and hosted egress/minimization path remain in the reference branch.

The native read uses `GET /api/submissions/{id}/extraction-review` (`template_review`), and original evidence uses the existing `GET /api/submissions/{id}/pages/{page_index}`. The new scoped `PUT /api/submissions/{id}/template-review` checks the attempt and version and saves the observation in `ProcessingJob.payload.template_reviews`. The job keeps the report for the same document, template and findings on retry. Changed evidence starts a new review and retains the previous report. There is no provider call for saving a finding.

The existing signed preview and confirmation endpoints `POST /api/submissions/{id}/pages/{index}/reextract` and `POST .../confirm-reextract` can save a recovered answer or continuation under the selected question. For a template stop the preview requires a local OCR route. The review note is a saved observation, separate from the recovered source and any grade. The unresolved integration is a reviewed allocation or revised page/region geometry that the v2 crop reader can consume to resume the same attempt. The UI explains this blocker and leaves grading gated. No findings are seeded into existing assessments from the archived study.

Verification used isolated SQLite and mocked model calls. The backend suite passed 934 tests. All 62 affected Chromium cases passed across desktop and mobile using offline static and API fixtures, with light, dark and Arabic RTL checks. Two older browser assertions expected browser-native confirmation and failed against the frozen frontend too. Their updated checks assert the existing in-app confirmation and cancellation behavior. Both frontend unit scripts, changed JavaScript syntax checks and the diff whitespace check passed. The normal Playwright fixture server timed out in this session, so the full browser suite was not run.

## Review queue · saved reason on a flagged answer

- **Problem and change.** Make the saved reason easy to scan beside the answer. Distinguish a missing proposal, extraction stop, invalid proposal and saved mark that needs review. Use the existing evidence panel and run selection for detail.
- **API and saved state.** Current `GET /api/review-queue`, `GET /api/results/{submission_id}`, and `GET /api/answers/{id}/grading-runs` already expose baseline review details and original runs. Current `POST /api/answers/{id}/resolve-review` records the instructor decision. Reference v2 adds the conservative `MISRA_V2_REVIEW_ENABLED` policy in the existing answer review JSON, including `calibration_unavailable`, and optional filtered-evidence metadata. It does not require a new grade model.
- **Keep and acceptance.** Previous proposal, criterion evidence and instructor decision stay readable after a failed check or correction. Show only reasons supplied by the saved record. Older records still open. Test an unanswered case, a retained proposal and a stale review write. Capture the current synthetic queue before implementation.
- **Status.** Existing native queue, evidence and decision flow connected. The v2 policy and filtered check still need a scoped backend port and consumer tests. The calibration experiment belongs in Evaluation. This brief was traced in source.

## Results · preflight and signed export

- **Problem and change.** Expose why marks are excluded under approval-before-export and let the instructor download signed evidence for the exact downloaded artifact.
- **API and saved state.** Current `GET /api/exams/{id}/exports/preflight`, `grades.csv`, and `grades.xlsx` provide eligibility and download. The reference adds `MISRA_REQUIRE_REVIEW_BEFORE_EXPORT` using stored instructor review status. With signing and audit enabled, CSV/XLSX returns `X-MISRA-Manifest-Id`. `GET /api/exams/{id}/exports/manifests/{manifest_id}.json` reads the scoped `signed_export_manifests.document`, with file/row hashes and a grade-audit anchor.
- **Keep and acceptance.** Keep the current format and explicit review decision. A pending mark cannot release under the enabled policy. A signed artifact and its receipt match. A signing failure or disabled signing is shown accurately. Capture the current synthetic preflight before implementation.
- **Status.** Baseline preflight connected. Flag-enabled approval, audit tables, signing key, manifest API and download integration are reference-only. The handoff records synthetic signature checks on v2. No signing or release run here.

## Rubric · exemplars for one approved question

- **Problem and change.** Let the instructor inspect explicitly confirmed examples for this question and see whether an example is still eligible after a rubric or key change.
- **API and saved state.** Reference `GET/POST /api/questions/{question_id}/exemplars` and `PATCH/DELETE .../{exemplar_id}` use `InstructorExemplar` ownership, scope, confirmed mark, criterion marks, `revision` and approved-definition hash. The reference invalidates old-key examples and excludes the current paper/student, equivalent evidence and unconfirmed examples from reuse.
- **Keep and acceptance.** Explicit confirmation only. Examples remain advisory and separate from citations. Reject stale edits and unauthorized access. A key revision prevents reuse. Capture an equivalent synthetic question screen before implementation.
- **Status.** Current native rubric and approved keys connected. Exemplars need the additive table, route/selection port and native consumer. Reference tests and local experiments are recorded in the v2 handoff. This brief does not move experimental outcomes into the rubric.

## Administration · course staff grants

- **Problem and change.** Allow an institution admin to see and assign a TA or auditor to one course, with clear grant and revocation state.
- **API and saved state.** Current admin only manages instructors. Reference `POST /api/admin/staff`, `PATCH /api/admin/staff/{staff_id}`, and `PUT /api/courses/{course_id}/staff/{staff_id}` use the new user roles and `CourseStaffGrant`.
- **Keep and acceptance.** Preserve legacy instructor scope and existing account protections. Show effective grants from saved state. Rejected cross-institution assignments leave existing grants intact. Verify revoke and first-password gating with synthetic staff. Capture the existing synthetic admin screen before implementation.
- **Status.** Reference API and role checks are implemented and synthetically tested there. Current admin UI has no staff-grant contract. Backend schema and route integration are required first.

## Staff course view · assigned assessment

- **Problem and change.** Give course staff a narrow native landing screen. Auditors see assessment counts. TAs can inspect the available transcriptions for assigned assessments.
- **API and saved state.** Reference `GET /api/staff/courses`, `GET /api/staff/courses/{course_id}/exams`, and `GET .../exams/{exam_id}` use saved course grants and assessment counts. `GET .../evidence` returns TA-only question labels, text and legibility. The reference has no staff write or staff export API on this surface.
- **Keep and acceptance.** Deny revoked or unassigned course access. An auditor cannot fetch evidence. Neither role gets grading or export actions from this view. Use a synthetic screenshot once the scoped surface exists.
- **Status.** Reference reads exist. Current app has no staff landing route and its instructor routes must not be exposed to staff as a shortcut. This brief was traced in source.

## Administration · operations and model data routing

- **Problem and change.** Label current provider routes and audit availability accurately. Show retention status only when there is a scoped saved value.
- **API and saved state.** Current `GET /api/inference-profiles` exposes configured task routes. `GET /api/admin/operations/audit` reads `AuditLog`. `GET /api/admin/operations/health` checks API, DB, Redis, workers and file-storage health. The reference egress ledger, chained grade audit and disposable retention policy/receipts exist as storage and CLI workflows. There is no general HTTP read API for those statuses in the compared v2 patch.
- **Keep and acceptance.** Reuse the current admin routes with their permissions. Do not infer provider retention from the model profile. Where no status endpoint exists, omit the status or show it as unavailable. Test a denied role and disabled or uninitialized store. Capture the current synthetic admin view before implementation.
- **Status.** Existing routes, service health and baseline audit are connected. V2 status needs read-only, scoped backend contracts before adding UI. Purge or route-changing admin actions require separate scope.

## Evaluation · archived experiment evidence

- **Problem and change.** Keep experiment availability, alignment and accuracy distinct. Use the existing Evaluation link for the archived CS3151 study.
- **API and saved state.** The CS3151 page is static local HTML content in this worktree. `GET /api/evaluation` is the separate historical report over saved app records. An archived aggregate is not a live assessment or a grade write.
- **Keep and acceptance.** Display 51/60, 57/60, 18/60, 18/60, 98/100, 20/20 and “stopped before grading.” Instructor agreement stays unknown. The report must not read sealed labels or write app rows. Capture the current static report before changing it.
- **Status.** Local archive link and values were checked in the source. No result page rewrite was needed.
