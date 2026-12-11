# MISRA report handoff

Use the frozen Git baseline `00c080a` (`eval-v1-frozen`) when describing the
changes since the previous push. The first local commit, `02b345c`, corrected
duplicate question stems when merging an answer key with a blank exam.

## Implementation since the baseline

- **Scan intake.** Confirmed blank-template versions, original-page retention,
  normalized answer boxes, page geometry and batch accounting. A saved preview
  binds the input bytes, ranges, template version and ownership proof. For raster
  scans the instructor checks original pages against the roster. Mixed-owner,
  missing, duplicate or unverified pages block confirmation or grading. A valid
  template geometry match alone cannot establish ownership.
- **Extraction.** Match printed landmarks and project verified boxes back onto
  the original pages. Read local boxes individually. Suppress known printed
  prompt echoes and retry capped reads with printed ink suppressed. A narrow
  visible-glyph check recovers supported printed digits and signs when OCR is
  incomplete and the unit agrees. The text remains partial evidence. Scan
  review shows unresolved locations and supports manual answer recovery.
- **CS3151 Q1 and Q3.** With an empty answer column, subtract the blank form to
  detect added circles and checks beside printed choices. A single supported
  letter can be read directly. Where several boxes have ink, a bounded OCR read
  must select one with pixel support. Ambiguity is held for review. Both original
  Q3 diagram pages remain available to the image-plus-text grader.
- **Local inference and grading.** Persist the inference profile per job and
  bound context, output and retry behavior. Preserve completed work and reject
  incomplete or malformed provider responses. The verifier validates a response
  keyed by approved criterion. For exact local rubrics, MISRA validates selected
  criterion marks against approved credit levels, uses approved maxima, totals
  them itself and keeps evidence citations and the original response. The MECH
  101 Q3 reasoning mark requires the inverse mass–acceleration relationship.
  A correct halving result alone earns 2/3 when the rubric separates result and
  explanation. The narrow adjustment is auditable and still goes to review.
- **Instructor workflow.** Question-first manual marking shows the original
  answer and rubric side by side and advances through the class. Save operations
  check stale tokens and credit levels. Upload accepts page-wide file drops and
  keeps accepted status while the paper list catches up. Grading retains
  original page and evidence links. The shared workflow nav now switches exam
  IDs promptly. Other UI repairs preserve unsaved quiz requests, display short
  Arabic question stems in full, and show evidence-type labels in AI review.
- **Release and export.** Blackboard preflight rechecks completeness, review,
  unique roster identifiers and ownership. Instructor-created immutable releases
  capture the guide, decisions and CSV, with optional per-paper PDFs containing
  reviewed marks followed by original pages. Downloads use stored, checksummed
  bytes. Repeated creation with the same ID returns the same release.
- **Word uploads.** Exam and answer-key import, course and assessment materials,
  and individual student papers accept `.docx`. MISRA keeps the private Word
  source and renders a PDF locally for the existing page and review workflows.
  Combined scans and blank scan templates still require PDF. The server needs
  LibreOffice on PATH or the `DOCX_CONVERTER` executable setting. The upload
  checks reject malformed archives, macros, embedded objects and external
  content. [LibreOffice command-line reference](https://help.libreoffice.org/latest/en-US/text/shared/guide/start_parameters.html)

## Models and evaluation protocol

| Role | Configuration |
| --- | --- |
| Local box OCR | Ollama `qwen3-vl:2b-instruct` |
| Local text assessment | Ollama `qwen3:4b-instruct` |
| Local text verification | Separate request to `qwen3:4b-instruct` |
| CS3151 Q3 image-plus-text | `qwen3-vl:2b-instruct`, 10,240 context tokens, both original diagram pages |
| MECH 101 local comparison | 6,144-token context for OCR and text grading |
| Hosted OCR comparison | `gemini-2.5-flash` extracting synthetic boxes, with the same local text grader |
| Arabic prose experiment | Pretrained FixFips `arabicocr-khatt` CRNN on CPU, experimental only |

No model weights were fine-tuned. MECH 101 is a 12-paper typeset synthetic
development fixture with 36 pages, 48 answers and 108 criterion marks.
Proposal accuracy uses fixed reference marks **before** simulated instructor
review. Report exact answer/criterion/paper agreement as separate denominators.
Report CER and WER as character/word edit distance divided by reference length,
after the stated normalization. Full-page insertions can drive error above
100%. For CS3151, missing proposals reduce coverage, and mark accuracy requires
independent instructor labels. Review flags are uncalibrated.

## MECH 101 measured results

| Metric on the same fixture | Previous local | Updated local |
| --- | ---: | ---: |
| Exact normalized answer-box OCR | 42/48 | 47/48 |
| Character error | 1.21% | 0.09% |
| Correct signed Q2 quantities | 7/12 | 12/12 |
| Negative Q2 minus signs preserved | 1/3 | 3/3 |
| Exact Q2 marks | 7/12 | 12/12 |
| Exact AI answer marks | 43/48 | 48/48 |
| Exact AI criterion marks | 103/108 | 108/108 |
| Exact AI paper totals | 7/12 | 12/12 |
| Exact Blackboard totals after instructor review | 12/12 | 12/12 |

All 48 updated proposals required instructor review. The one OCR mismatch
was a lowercase Q1 letter that earned the same reference mark. Final total
was 91/144. Updated OCR took 94.3 seconds and local grading 48.1 minutes.
On a separate printed-glyph check the recovery matched 23/120 incomplete
reads and abstained on the other 97 and all 48 nonnumeric controls.

Earlier milestones can be used to explain the engineering sequence:

- Checked-text grading, before and after verifier repair: proposals 14/48 →
  48/48, verifier validation failures 34 → 0, exact answers 14/48 → 39/48,
  exact criteria 16/108 → 99/108 and complete papers 0/12 → 12/12. The repaired
  run had 0.188-mark MAE, 3/12 exact totals and 48/48 review flags. Median
  answer latency was 111.3 s → 85.9 s under concurrent OCR load.
- Full-page local OCR before and after printed-stem protection: known stem
  leaks 24/48 → 0/48, nonempty slots 33/48 → 16/48, exact 0/48 in both.
  Local answer boxes then recovered 48/48 nonempty and 42/48 exact. Direct
  Gemini crop OCR was 47/48 exact with 0.26% CER. That direct crop experiment
  is distinct from the integrated Gemini run below.
- Integrated local versus Gemini box OCR before the final local digit fix:
  both 12/12 OCR and grading jobs, 48/48 nonempty boxes and AI proposals.
  Exact normalized OCR 42/48 vs 45/48, raw exact 37/48 vs 41/48, CER
  1.21% vs 0.78%, WER 1.63% vs 0.81%, signed Q2 7/12 vs 12/12. Exact
  marks 43/48 vs 46/48, within one point 45/48 vs 46/48, criterion agreement
  103/108 vs 106/108, MAE 0.167 vs 0.083 marks, exact AI totals 7/12 vs 10/12.
  Proposed totals were 83/144 vs 87/144 against 91/144. Both arms flagged all
  proposals and all observed wrong marks. OCR took 106.4 s vs 196.7 s on
  that run. Grading latency was confounded by a shared local runner.
- The synthetic manual workflow saved 48 question grades and 108 criterion
  marks. Q1–Q4 totals were 16/24, 25/36, 18/36 and 32/48. The swapped scan
  aligned geometrically yet failed ownership. It and three other defective
  scans committed zero submissions and jobs. A stale mark write and an
  invalid binary mark were rejected.

## Human handwriting

Baseline local crop recognition returned 34/36 outputs and matched 3/36.
IAM English was 1/12 exact, 15.7% CER and 32.1% WER. KHATT Arabic was 0/12
exact, 31.5% CER and 69.6% WER. MathWriting was 2/12 exact and 50.9% CER.
The verifier/OCR repair rerun matched 4/36 with one timeout versus two.
On the separate fixed 12-line KHATT comparison:

| Reader | Exact | CER | WER |
| --- | ---: | ---: | ---: |
| Local Qwen vision | 0/12 | 28.98% | 79.33% |
| Qwen with Arabic prompt and contrast adjustment | 0/12 | 30.68% | 79.33% |
| Pretrained CRNN | 0/12 | 12.39% | 36.00% |
| Gemini 2.5 Flash | 1/12 | 12.39% | 36.00% |

The CRNN took 3.12 s median per KHATT line. On 12 separate SAQR lines it
matched 0/12 with 20.41% CER and 62.40% WER. Upstream CRNN training and
validation used KHATT, so overlap with the local evaluation sample is
possible. It omits Arabic-Indic digits, Unicode minus and Latin units.
The clean MECH result does not establish handwriting performance.

## CS3151 Quiz 3

The primary cohort was 20 anonymized scans, 100 pages and 60 scheduled
question proposals. The development smoke paper was excluded. The guide and
inputs were frozen. Instructor marks were absent when scoring the primary
receipt. Keep the historical rows and the later targeted run distinct.

| Run | Extracted papers | Mapped answers | Saved proposals | Fully proposed papers |
| --- | ---: | ---: | ---: | ---: |
| Initial local full-page baseline | 0/20 | — | 0/60 | 0/20 |
| Verified answer boxes | 19/20 | 53/60 | 34/60 | 10/20 |
| Frozen blind choice-aware run | 19/20 | 57/60 | 49/60 | 14/20 |
| Follow-up on known failures | 6/6 | — | 11/11 previously missing | — |

Initial local errors included 22 HTTP 500s and five cap events. The excluded
smoke passed 3/3 after focusing OCR and setting vision context to 10,240.
All four former Q1 blockers mapped 24/24 choice slots and saved four Q1
proposals in the blind run. That run saved Q1 16/20, Q2 15/20 and Q3 18/20.
All 18 Q3 proposals used both original diagram pages and all 49 proposals
required review. Of the 11 missing proposals, six were on two papers blocked
at extraction, four failed local inference and one failed grading validation.
The targeted recovery extracted those six affected papers and saved all 11
missing proposals, including two diagram proposals. All 11 required review.
A separate geometry replay aligned 100/100 and rejected shuffled pages.
**The 49 frozen proposals and 11 targeted recoveries are two runs.**

Accuracy, within-one-point agreement, MAE and wrong-unflagged rate remain
unmeasured for CS3151. An instructor reference sheet needs Q1 /3, Q2.1 and
Q2.2 /2 each, and Q3A and Q3B /1.5 each. Record missing marks as blank and
awarded zeros as zero. Pair only after verifying the original freeze checksum.
Archived Codex and earlier MISRA comparisons measure proposal coverage:
Codex 51/60 and 57/60, MISRA v1 18/60 in each run, reference V2 geometry
98/100 pages with zero grading proposals.

## Export verification and open items

- The released MECH cohort stayed at 91/144 while a working edit changed
  the total to 89/144. The CSV and all 12 PDFs retained identical bytes.
  The PDF check compared 48 marks and 36 original content streams. A new
  release reflected the edit. An old PDF downloaded even when its working
  original was temporarily unavailable. Chromium exercised release creation
  and downloads against the isolated API.
- The final full suites passed 1,000 backend tests and 557 browser tests
  with one browser skip and zero failures. The prior full browser run had
  446 passes, 103 failures and one skip. The repairs updated stale workflow
  fixtures, preserved draft edits and review evidence labels, and fixed
  timing-sensitive selectors. Browser checks ran on desktop and mobile.
- The live MariaDB upgrade created both release tables after backed-up
  recovery. The saved content fingerprints for 236 answers, 96 grading runs
  and 35 review labels matched before and after. The local app registered the
  PDF endpoint and returned HTTP 401 for an unauthenticated request. Release
  creation and PDF immutability were verified with synthetic papers through
  the isolated app. The live database had no existing releases to download.
- Real LibreOffice rendering succeeded for six synthetic Word files through
  the three backend upload flows, including a student batch and an exam/key
  pair. Browser fixtures verified the same routes on desktop and mobile.
- Remaining report work includes independent CS3151 labels, real mixed-script
  exam handwriting, timing distributions without runner contention, and
  checking review flags on a sample with independently verified marks.

Read [detailed benchmark protocols and results](MECH101_AI_BENCHMARK.md),
[scan, marking and release roadmap](PAPER_MARKING_ROADMAP.md),
[inference configuration](LOCAL_HYBRID_INFERENCE.md), and
[limitations register](CLAIMS_REGISTER.md). Share aggregate results only.
