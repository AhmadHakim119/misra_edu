# Fixed-template paper marking roadmap

The capstone milestone is an instructor taking the 12-paper synthetic MECH 101
exam from a blank template and roster through question-first marking to a released
CSV. Judge workflow parity by whether that path works with AI disabled, including
recovery from a swapped page and a conflicting save. Use the canonical `/app/`,
approved guide, saved jobs, original pages and immutable grading history.

[Gradescope's documented baseline](https://guides.gradescope.com/hc/en-us/articles/24838908062093-AI-assisted-grading-and-answer-groups)
is question-by-question rubric marking with instructor-reviewed answer groups for
fixed-template PDFs. [The Opengrader checkout](https://github.com/toommyliu/opengrader)
at `4a67f93` offers a local question-first workflow, optional AI suggestions, and
CSV and marked-PDF export. These are workflow comparisons. Mark agreement and
review effort require a matched run.

| Order | Deliverable | Acceptance gate |
| --- | --- | --- |
| 1 | Local grading and exam import | Run the isolated backend smoke for Qwen Vision 2B and text Qwen 4B separately. Record context, placement, assessor and verifier completion, latency and whether a proposal was saved. Test a multi-criterion answer next. Import Q4 with one English stem and the correct Arabic. The duplicated-stem fix has a regression test. Arabic transcription still needs work. |
| 2 | Blank template and batch review | The template batch screen previews the exact PDF and confirms it through the saved scan intake. The original PDF is retained. Changed bytes, stale templates, out-of-order pages and missing or conflicting page IDs block confirmation. Repeating the same confirmation returns the saved batch and its OCR job, when one exists. The blank-template drawing editor remains open. |
| 3 | Roster and page ownership | Raster papers can use an independently verified PDF for an enrolled student. Review the original pages in scan preview and compare the reference with every page in order. The server pins the match to the preview and checks the saved paper before grading. The seeded cross-student swap is blocked. Importing rosters, matching labeled raster headers without a separate copy, and resolving duplicate or missing papers remain open. |
| 4 | OCR provider evaluation | Compare engines on 100 or more labeled crops, keeping forms separate between development and evaluation. Report exact match, character error and confident-but-wrong rates, including mixed scripts, digits, minus signs and units. A high confident-error rate blocks OCR-fed grouping. |
| 5 | Manual question-first marking | **Skip OCR and mark by question** accepts a confirmed template scan with verified roster ownership. **Mark by question** holds the question fixed while moving through the roster. The original answer pages sit beside the approved rubric. Approved credit levels, save-and-next, keyboard save, and stale-save protection are implemented. Saved decisions carry the paper and rubric snapshot. Carrying applied ticks forward after a points-only rubric edit remains open. |
| 6 | Confirmed groups | Start with verified options, exact normalized short answers and parsed numeric answers with unit/sign checks. Review every member crop. Image similarity can find candidates or flag outliers. Membership requires confirmation. Keep long derivations manual. Record crop and key hashes, including merge, split and exceptions. Changed inputs trigger review on reprocessing. |
| 7 | Release and export | Check & export grades creates a frozen CSV and optional per-paper marked PDFs after review and ownership checks. The 12-paper replay re-downloads all 12 identical PDFs and the identical CSV after a mark edit. |
| 8 | MISRA's AI layer | Provide a file-based exam/key/rubric handoff with a per-question approval diff and no student data. Add a resumable per-question TA run after manual marking and groups work. |
| 9 | Capstone comparison | Compare individual manual marking, manual groups and groups with TA suggestions. Measure review minutes, wrong marks, wrong placements, escalation precision and misses on seeded cases. Keep automatic application off pending held-out evidence. |

## MISRA's TA workflow

Build the first MISRA-specific review feature around method credit. Put the
matched original answer region, approved criterion, optional approved course
passage, proposed mark and concrete verifier disagreement together. The instructor
can resolve the criterion and see the original proposal alongside the decision.
Measure wrong unflagged awards and unnecessary escalations independently.

After the manual workflow and confirmed groups pass, use the existing extraction,
assessment and verification roles for a resumable question-first TA run. Pin the
answer batch and approved rubric version. Start with an instructor calibration
sample. Surface similar prior decisions with their evidence, flag stale examples
when rubric meaning changes, and keep method credit separate from final answers.

## Full MECH 101 workflow benchmark

The December 10, 2026 run used the actual backend routes with an in-memory
database, temporary storage and network calls disabled. The runner seeded the
synthetic roster, submitted the fixture's blank-template outline, approved the
guide and saved fixture-derived criterion marks in question order. The source
references came from the known-clean copy of the scan. The fixture is typeset
and the recorded times cover scripted requests and rendering.

- The clean upload matched 12 of 12 roster entries and 36 of 36 template pages.
  The original combined PDF matched byte-for-byte and the split PDFs matched
  all 36 rendered pages. The API served 36 original page images. Repeating the
  same confirmation returned one saved batch. An attempt to change the marking
  workflow after confirmation received HTTP 409.
- The swap passed layout matching on 36 of 36 pages. Ownership verification
  rejected papers 7 and 8 at scan pages 20 and 23. Both manual and OCR
  confirmation returned HTTP 422. The missing, duplicate, and rotated-plus-blank
  fixtures also returned HTTP 422. The four defective scans committed zero
  submissions and zero jobs.
- All 48 answer marks and 108 criterion marks saved. An invalid binary mark
  returned HTTP 422. A stale overwrite returned HTTP 409 and the saved mark
  stayed intact. Q1 totalled 16/24, Q2 25/36, Q3 18/36 and Q4 32/48. The 12
  totals added to 91/144. Nine Q3 responses earned 2/3 and three earned 0/3.
- Generic and Blackboard CSV rows each matched 12 of 12 expected totals.
  Blackboard rejected the incomplete cohort, then included all 12 after the
  last question. The final database contained one batch, 12 submissions and
  48 marks with zero OCR jobs and zero AI grading runs.
- The clean preview took 11.0 seconds, the twelve ownership comparisons took
  5.8 seconds, confirmation took 0.26 seconds, and scripted marking and page
  reads took 18.4 seconds. Median and p95 time per scripted answer were 0.42
  and 0.70 seconds. The full benchmark with defective variants took 97.7 seconds.

The manual intake option requires the exam template schema upgrade on existing
databases. It keeps the default OCR path available. The next instructor workflow
gate is drawing regions on the blank template and importing the roster in the
app. Marked PDF export remains open.

## AI grading and OCR benchmark gate

The December 10 benchmark ran all **48** MECH 101 grading cases on checked
text and OCR on all **36** original pages, plus **36** public human-written
crops. The verifier repair took proposal coverage from **14/48** to **48/48**
and exact marks from **14/48** to **39/48**. Replaying the explicit Q3 evidence
check corrected the nine remaining over-awards. The original model proposals
remain available for review. Local OCR on approved answer boxes reached
**42/48** exact with no detected printed stems. Gemini reached **47/48** on
those boxes in the comparison. Authentic Arabic handwriting still has enough
errors to require review before grouping. [Benchmark report](MECH101_AI_BENCHMARK.md)

The full follow-up ran both OCR providers from saved scan intake through the
Blackboard export. Both produced 48 AI proposals, held all 12 papers pending
instructor review, and exported 12/12 matching totals after marking. Local OCR
led to 43/48 exact AI marks, and Gemini OCR led to 46/48, with the same local
grader. Signed quantities remain a grading and extraction check. A local Arabic
CRNN reduced character error to 12.39% on the same 12 KHATT lines and measured
20.41% on 12 separate SAQR lines. Its alphabet and out-of-corpus residuals keep
it in the benchmark path. [Benchmark report](MECH101_AI_BENCHMARK.md)

The grader now reads a supported standalone Arabic-Indic quantity numerically
while preserving the original citation. The five-case Q2 retest recovered both
under-awards from accurate OCR and matched the three controls. Recovering a
quantity that local OCR missed and measuring unflagged errors on real Arabic
exam answers remain open. [Benchmark report](MECH101_AI_BENCHMARK.md)

The updated local run recovered all five incomplete Q2 quantities and matched
48/48 reference marks and 12/12 totals on the typeset fixture. Blackboard
preflight and CSV now also hold all papers that share a username. Real
handwriting remains open.

## Next checks

1. Fill the CS3151 instructor reference sheet and score the original frozen
   20-paper run. Keep the recovery results with their separate receipt.
   Measure exact and within-one-point agreement, mean absolute error, rubric
   agreement where labels support it, and wrong marks that review missed.
2. Evaluate real Arabic exam handwriting separately.

The archived CS3151 run aligned 98/100 pages, flagged all 20 papers and stopped
before grading in MISRA V2. Instructor agreement remains unknown.
[Archived CS3151 results](NATIVE_V2_INTEGRATION.md)

## Immutable Blackboard releases

In **Check & export grades**, open **Blackboard grade releases** to create a
snapshot after preflight or download a saved release. An interrupted creation
can retry the same release ID. Saved files remain available from release
history when working marks change. To save marked PDFs, keep **Include a marked
PDF for each paper** selected. Choose a release and student paper to download
the mark sheet and original pages together.

An instructor creates a release with `PUT /api/exams/{exam_id}/releases/{uuid}`.
Choose `?identifier=email` for email usernames. The default uses student
numbers. An assessment needs an approved guide, verified roster matches and
an instructor decision on every paper answer. Existing Blackboard blockers and
active paper jobs prevent release. The UUID makes retries return the same
release. A new UUID creates a separate snapshot. List saved releases with
`GET /api/exams/{exam_id}/releases` and download the saved bytes with
`GET /api/exams/{exam_id}/releases/{uuid}/grades.csv`.

Use `?include_marked_pdfs=true` at creation to save the PDF bytes in the same
database transaction as the release. The authorized download route is
`GET /api/exams/{exam_id}/releases/{uuid}/papers/{paper_id}.pdf`. CSV-only
releases remain available. Downloads use the snapshot's stored bytes and
verify their checksum.

On the 12 synthetic MECH 101 papers, the release recorded 91/144. Changing a
working answer from 2 to 0 changed the working export to 89/144. The released
CSV remained byte-for-byte identical, including after retrying creation.
All 12 marked PDFs retained their hashes after the edit. The replay checked
48 released question marks and 36 retained original content streams. A new
release included the edited mark, and the old PDF remained downloadable
while its working original was temporarily unavailable. Chromium also created
a release and downloaded both the old and new PDFs through the isolated API.
Existing databases require `misra_backend/scripts/upgrade_grade_releases.py`
before creating releases with marked PDFs. The live database was left untouched.

## CS3151 Quiz 3 blind local run

The local arm attempted all 20 hash-verified, previously screened primary
papers with the frozen approved guide. It excluded the previously probed
paper. Ollama ran `qwen3-vl:2b-instruct` for full-page extraction. Every paper
failed during extraction, leaving 0/20 completed papers and 0/60 Q1–Q3
proposals. The run logged 22 HTTP 500 responses and five output-limit events.
A separate one-paper diagnostic reproduced an HTTP 500 caused by the token
repeat limit. No proposal reached the grader, and the run gives no estimate
of grading accuracy or unflagged errors.

The outcome file was frozen and hashed before the instructor sheet was opened.
The sheet listed 21 paper IDs and contained zero populated mark cells. The next
blind run needs a working local extraction path and independently recorded
instructor marks. Test the repeat-limit recovery and CS3151 answer mapping on
the excluded smoke paper first, then freeze a new primary run before scoring.

### Excluded smoke paper recovery

Ollama's token-repeat HTTP 500 now enters the existing bounded OCR recovery,
which can retry with focused slots or page sections. On CS3151-001 the run
persisted extraction and mapped Q2. Two requests still hit the output cap.
Q1 and Q3 remained unmapped, and unaccounted answer regions blocked grading.
A separate question-stem prompt trial also saved 0/3 proposals. The 20-paper
rerun remains gated on a passing smoke. The next extraction check should use
verified CS3151 answer regions and preserve Q3 diagram evidence.

For instructor agreement, record CS3151-002 through CS3151-021 by `paper_id`.
Use Q1 out of 3, Q2.1 and Q2.2 out of 2 each, and Q3A and Q3B out of 1.5 each.
Use zero only for an awarded zero and leave unavailable marks blank. Keep the
filled sheet separate until a new set of blind proposals is frozen.

### Verified answer-box smoke gate

MISRA now reads one verified local answer box per OCR call and assigns the
result using the approved geometry. Full-page OCR keeps its existing mapping
checks. The CS3151 study layout came from the blank form. The run used the
frozen private paper hashes for study identity and checked each page against
the template before extraction. Unresolved geometry and coverage still block
grading.

The excluded paper mapped all three questions with no unaccounted regions.
At 6,144 vision context tokens, Q3's two original pages and grading prompt
left 724 tokens and the partial response was rejected. The isolated retest
with `LOCAL_VISION_NUM_CTX=10240` saved **3/3 proposals** in 309 seconds.
Q3 used image-plus-text grading with original pages 4 and 5, including the
whole diagram. The live model settings and saved grades were left intact.

The follow-up blind run used the same layout and settings for all 20 frozen
papers. It completed extraction on 19, mapped 53/60 question slots, saved
34/60 proposals and saved all three proposals on 10/20 papers. Proposal
coverage was Q1 11/20, Q2 11/20 and Q3 12/20. All 12 saved Q3 proposals cited
both original pages and sent both images to the grader. All 34 proposals
required instructor review.

Seven papers were held at extraction readiness and one at template alignment.
Four of the seven held at readiness lacked a mapped Q1. Inspection of two
showed choices marked beside the printed options, outside the answer column.
Among papers that reached grading, one Q2 hit a capacity limit and one Q1
failed response validation. The freeze checksum was verified before opening
the instructor sheet. It still contained no usable labels, so mark agreement
remains unmeasured. The backend suite passed 993 tests.

### CS3151 Q1 circled and checked choices

The choice template derives the option positions from the blank quiz. The
alignment check matches each original page to the expected blank page and
projects the result back to the original scan. Within a verified Q1 row,
MISRA compares the scan with the blank form to find added ink by each printed
letter. If the answer column is empty, a sole supported letter can be read
directly. A one-item local OCR crop helps distinguish neighboring marks when
more than one letter has ink. The selected letter needs supporting pixels.
Unresolved selections remain blocked for review. The answer key plays no role
in reading the handwritten choice.

The four previously blocked papers each mapped six selections and passed
extraction readiness before the 20-paper rerun. This was a development check
on four papers from that cohort. All four received Q1 proposals in the rerun.

The local rerun attempted all 20 papers. It extracted 19/20, mapped 57/60
answers, and saved 49/60 proposals (Q1 16/20, Q2 15/20, Q3 18/20), up from
34/60. Complete papers increased from 10/20 to 14/20. All 18 Q3 proposals
used both original diagram pages, and all 49 proposals required instructor
review. One paper failed template alignment and one failed extraction
readiness after local OCR reached its output cap. Four grading requests failed
on local inference and one response failed score validation.

The run froze the proposal ledger and verified its SHA-256 before opening the
instructor sheet. The sheet contained zero usable reference marks, so accuracy
is pending. The run used isolated databases and did not modify saved grades.
The backend suite passed 994 tests.

### CS3151 blocked-paper recovery

Template matching now uses each printed landmark once. A geometry replay
aligned all 100 pages from the 20 frozen papers and still rejected a paper
with shuffled pages. When Ollama caps an answer-box read, MISRA can retry once
with printed form pixels suppressed. The verified coordinates and original
pages remain the evidence for review, including both Q3 diagram pages.

Local exact-rubric grading requests criterion marks and citations. MISRA uses
the approved maxima and aggregates the validated criterion marks. Wider
rubrics receive a larger initial output budget within the configured context.
The original 20-paper proposal file stays the benchmark record. Recovery
attempts go to a separate ledger with instructor marks sealed.

The recovery run extracted all six affected papers and produced all 11
previously missing proposals. Both recovered Q3 proposals used the two full
original diagram pages. All 11 proposals required instructor review. The
original 49-proposal run and the 11 recovery proposals have separate verified
SHA-256 receipts. This was a replay of known failures. Mark agreement remains
unmeasured. The backend suite passed 996 tests.

## Other checkpoints

- Vision Qwen 2B saved a 2/2 proposal in 33.5 seconds on a one-criterion,
  typed-image fixture after the verifier output was bounded. The verifier still
  requested instructor review. The next inference fixture should have multiple
  criteria, multiple answer regions and an equivalent method that earns credit.
- In the matched MECH 101 Q3 text check, both tools proposed 2/3 using Qwen 4B,
  the same checked Arabic response, and equivalent criteria. Opengrader selected
  the acceleration result criterion. MISRA saved the proposal for instructor
  review with a verifier finding. MISRA took 87.8 seconds including its verifier
  and the initial model load. Opengrader took 3.3 seconds on the already loaded
  model. Use counterbalanced runs over the full fixture to compare latency and
  compare marks against independently approved criterion labels.
- The instructor-confirmed mark for the synthetic MECH 101 Q3 answer is 2/3.
  The answer earns the reasoning point only when it explains the inverse
  relationship between mass and acceleration at constant force. MISRA's earlier
  vision proposal of 3/3 over-awarded that point and remains recorded as an AI
  proposal.
- Prior synthetic intake logs show that the clean scan produced 12 papers in
  MISRA and in Opengrader with an explicit three-page split. MISRA flagged one
  paper each for the rotated/blank, missing and duplicate fixtures. Its layout
  check passed both mixed-owner papers in the seeded cross-student swap. The
  ownership gate now rejects that 36-page scan before creating any papers or jobs.
  Matching searchable IDs still works. For a raster or unlabeled continuation,
  select the correct course roster entry and an independently verified PDF of
  that paper. The reference must reproduce the same rendered pages in order.
  A rescan with different pixels stays on hold. The roster link and file digest
  are saved with the decision. The reference upload is discarded after comparison.
  Two clean MECH 101 raster papers passed reference review and the grading
  ownership check. The swapped fixture failed against the clean roster
  references on scan pages 20 and 23 and created no submissions or jobs.
- Test grading and marking on the 12-paper MECH 101 fixture first. Its response
  text is typeset. Use separate consented handwriting samples for a later
  accuracy claim.
- For comparing the two graders, give each the same checked text and equivalent
  rubric first. Report visual grading and transcription separately. Keep
  failures in the denominator and record teacher decisions beside AI proposals.
