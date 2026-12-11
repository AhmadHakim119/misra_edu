# MECH 101 AI grading and handwriting benchmark

December 10, 2026. The benchmark used the current workspace, an in-memory
SQLite grading database, and separate loopback-only Ollama 0.40.21 processes.
Existing assessments, submissions, and grades remained untouched. The 12
synthetic MECH 101 papers contain repeated typeset responses. The handwriting
set contains public human-written samples. Each result applies to the inputs
and model reported here.

## AI grading on checked MECH 101 transcriptions

The all-local profile ran its assessment and verification service with
`qwen3:4b-instruct` at 6,144 context tokens. The reference marks came from the
synthetic fixture and the approved scoring rules used for manual marking.
Each of the 48 question/paper pairs was attempted independently. Missing
proposals count against coverage and exact agreement across all attempts.

| Question | Attempted | Proposals saved | Exact reference marks | Verifier validation failures |
| --- | ---: | ---: | ---: | ---: |
| Q1 | 12 | 12 | 12 | 0 |
| Q2 | 12 | 2 | 2 | 10 |
| Q3 | 12 | 0 | 0 | 12 |
| Q4 | 12 | 0 | 0 | 12 |
| Total | 48 | 14 | 14 | 34 |

- Coverage and exact agreement across all attempts were both **29.2%**.
  Agreement among saved proposals was **14/14**. Among those proposals, mean
  absolute error and signed bias were **0.00 marks**. Criterion marks matched
  at **16/16** where available, across **108** expected criterion marks.
- The verifier response failed schema validation after its built-in format
  correction for 34 answers. All 14 saved proposals needed instructor review.
  Zero of 12 papers received all four proposals, so complete-paper total
  agreement and paper-score error are undefined on this run.
- Median and p95 time per attempted answer were **111.3 s** and **146.9 s**.
  Grading took **86.3 minutes** of elapsed answer time, including model startup
  and concurrent CPU load from the handwriting run. The laptop offloaded 27
  of 37 Qwen text-model layers to its RTX 3050.

## Full-page OCR on MECH 101

The same OCR backend read all **36** original raster pages with
`qwen3-vl:2b-instruct` and all four quiz questions in context. This measures
page-level recognition and the assignment of text to the expected question
slots. The grader used checked text in its own run.

| Question | Nonempty mapped answer slots | Exact transcriptions |
| --- | ---: | ---: |
| Q1 | 9/12 | 0/12 |
| Q2 | 9/12 | 0/12 |
| Q3 | 9/12 | 0/12 |
| Q4 | 6/12 | 0/12 |
| Total | 33/48 | 0/48 |

- The reader returned nonempty text for **68.8%** of expected slots. It copied
  a known English question stem fragment into at least **24/48** slots. All
  **8** slots the model labeled clear contained a transcription error. Zero
  of 12 Q2 outputs consisted of a usable standalone signed quantity.
- Character error was **480.7%** and word error was **330.6%**. Insertions
  such as printed question text can exceed the reference's length.
- **18/36** pages triggered a retry with a larger output allowance. Ten pages
  logged an incomplete response event, including recovered reads. Three page
  requests raised an error at the OCR boundary, with two validation errors
  and one capacity error. The benchmark kept their empty slots in the sample.
- Median and p95 page OCR were **23.2 s** and **103.4 s**. Page inference and
  parsing took **25.9 minutes** in total, including model startup. Ollama
  reported 1.88 GB of model allocation on the RTX 3050 and 2.40 GB total.

## Human handwriting recognition

The `qwen3-vl:2b-instruct` OCR reader processed standalone crops on a local
CPU runner at 6,144 context tokens. It used the first 12 selected English lines,
12 Arabic validation lines from distinct writers, and the first 12 human math
test samples. These small public samples measure recognition at the crop level.

| Cohort | Text returned | Exact match | Character error rate | Word error rate |
| --- | ---: | ---: | ---: | ---: |
| English IAM lines | 12/12 | 1/12 | 15.7% | 32.1% |
| Arabic KHATT lines | 11/12 | 0/12 | 31.5% | 69.6% |
| MathWriting expressions | 11/12 | 2/12 | 50.9% | — |

Overall, text was returned for **34/36** crops and **3/36** matched exactly
after normalization. The Arabic and math groups each had one timeout. The
English group had one model-labeled clear line with a transcription error.
Character and word error include the full reference length for missed reads.
Text comparison normalizes Unicode decimal digits, minus signs, whitespace,
Arabic diacritics, and invisible controls. Math compares notation strings
with spacing and presentation wrappers normalized. The math result measures
transcription agreement at the notation level.

The samples came from three published datasets.
[ACI English handwriting split sourced from IAM](https://huggingface.co/datasets/shadid113/ACI-ocr-benchmark-EN) ·
[KHATT validation archive](https://huggingface.co/datasets/benhachem/KHATT/tree/main/data) ·
[MathWriting human test split](https://huggingface.co/datasets/deepcopy/MathWriting-human)

## Roadmap implications

The benchmark located two immediate reliability gaps. The grading verifier's
output contract blocked 34 proposals on checked text. The page OCR reader
copied printed questions into answer text and produced zero exact MECH 101
transcriptions. Re-run the benchmark after addressing both gaps before using
OCR output to propose answer groups for instructor confirmation.

## Verifier and full-page OCR repair rerun

The rerun kept the original 12 papers, question marks, checked transcriptions,
models and public handwriting samples. The local text verifier now receives an
explicit JSON schema keyed by approved criterion ID. Full-page OCR withholds
segments that match known printed question text. A bounded local reread can
recover the affected answer while the original page stays available for review.

| Metric | Baseline | Repair rerun |
| --- | ---: | ---: |
| AI proposals saved | 14/48 | 48/48 |
| Exact AI marks, including missing proposals | 14/48 | 39/48 |
| Criterion marks matching references | 16/108 | 99/108 |
| Verifier validation failures | 34 | 0 |
| Complete AI paper totals | 0/12 | 12/12 |
| Local full-page answer slots with text | 33/48 | 16/48 |
| Local full-page exact transcription | 0/48 | 0/48 |
| Local full-page slots with known printed question fragments | 24/48 | 0/48 |
| Human handwriting exact transcription | 3/36 | 4/36 |
| Human handwriting timeouts | 2/36 | 1/36 |

Nine Q3 proposals awarded 3/3 where the reference awards 2/3 for a correct
result without the inverse relationship. All 48 proposals required instructor
review. The repair run's mean absolute error was **0.188 marks per answer**.
Three of 12 complete paper totals agreed exactly. Median grading latency
fell from **111.3 s** to **85.9 s**. Both runs included concurrent CPU OCR.

The local full-page reader's post-repair character error was **169.2%** and its
word error was **130.6%**. Standalone English handwriting character error went
from **15.7%** to **15.0%**, Arabic from **31.5%** to **32.5%**, and math notation
from **50.9%** to **44.3%**. The runs used no weight fine-tuning.

Gemini 2.5 Flash read only the verified synthetic MECH 101 files for the
comparison. It produced **31/48** exact full-page transcriptions on the first
pass. Each of six transient HTTP 503s received one retry. All six recovered,
yielding **48/48** nonempty answer slots, **37/48** exact transcriptions,
**31.2%** character error and **19.8%** word error. The known-stem leakage check
found zero in the Gemini output.

## OCR within approved answer boxes

The next comparison used the same 36 scan pages and matched their geometry to
the confirmed blank template before extracting the 48 answer boxes. Cropping
excludes questions physically outside the approved boxes. MISRA uses this path
for the all-local profile on template papers with a verified roster match. It
retains original-page coordinates and asks for review when an answer box needs
a raw-text read or contains unreadable writing.

| OCR path | Nonempty slots | Exact slots | Character error | Known stem leakage |
| --- | ---: | ---: | ---: | ---: |
| Local full page after repair | 16/48 | 0/48 | 169.2% | 0 |
| Local Qwen Vision 2B on answer boxes | 48/48 | 42/48 | 1.21% | 0 |
| Gemini full page after transient retries | 48/48 | 37/48 | 31.2% | 0 |
| Gemini on answer boxes | 48/48 | 47/48 | 0.26% | 0 |

Local crop exact matches were **11/12** on Q1, **7/12** on Q2, and **12/12** on
both Q3 and Q4. Local Q2 errors concentrated on Arabic-Indic `٤`, which the
model sometimes omitted or read as another glyph. Gemini matched all 12
Q2 quantities and all 12 Arabic Q3 answers. Its one crop mismatch was in Q4.
The Gemini crop comparison used only the verified synthetic fixture.

## Additional Arabic handwriting check

The same answer-box reader processed 12 previously tested KHATT validation
lines and 12 additional lines from writers outside the original sample.
Gemini received only the published crops. Reference transcripts stayed in the
local benchmark. These samples contain human handwriting in Arabic and are
separate from the typeset MECH 101 answers.

| KHATT cohort | Local exact | Local character error | Gemini exact | Gemini character error |
| --- | ---: | ---: | ---: | ---: |
| 12 previously tested lines | 0/12 | 28.5% | 0/12 | 9.0% |
| 12 additional writers | 0/12 | 29.0% | 1/12 | 12.4% |

The local reader returned text for 23/24 lines. Gemini returned text for all
24. On the repeated lines, Gemini word error was **37.4%** and local word
error was **64.9%**. On the additional lines, word error was **36.0%** and
**79.3%** respectively. Whole-line transcription still needs review on this
small sample. [KHATT validation archive](https://huggingface.co/datasets/benhachem/KHATT/tree/main/data)

## Q3 reasoning calibration

The local grader now distinguishes a result from the required inverse
relationship when the approved rubric asks for that explanation. A narrow
text evidence check applies when a binary criterion explicitly covers the
mass–acceleration relationship and the short response gives a half-size
result with constant force. Explicit relationship wording, mentions of mass,
and equation evidence stay eligible for the assessor's judgment. MISRA keeps
the original model response, records any criterion adjustment, and sends the
adjusted proposal to verification and instructor review.

The calibrated prompt matched **8/8** additional synthetic Arabic responses
that covered explicit wording, equivalent equations, incomplete explanations,
and an incorrect result. It still over-awarded some repetitions of the
original answer. Replaying the deterministic evidence check on the earlier
**48** isolated proposals corrected **nine** over-awards and matched all
**48/48** reference scores, **108/108** criterion marks, and **12/12** paper
totals. The replay ran entirely offline on the earlier proposals.

The final backend ran **eight fresh local Q3 cases** with the evidence check
enabled. All **8/8** matched the reference scores, including four original
paper answers and four additional Arabic responses. One fresh model proposal
needed the reasoning-point adjustment. All eight proposals retained instructor
review. The full backend suite passed **983 tests**.

## Arabic handwriting follow-up

The same 12 frozen KHATT lines from distinct MISRA holdout writers were used
for this comparison. CER and WER count edits against the reference after NFC,
whitespace, numeral and diacritic normalization. All four runs read all 12
lines. The select-on-development cohort was a different 12 writers.

| Reader on the same 12 lines | Exact lines | Character error | Word error |
| --- | ---: | ---: | ---: |
| Existing local Qwen Vision 2B | 0/12 | 28.98% (255/880) | 79.33% (119/150) |
| Local Qwen with Arabic prompt and contrast adjustment | 0/12 | 30.68% (270/880) | 79.33% (119/150) |
| Local Arabic CRNN, CPU with published bigram decoder | 0/12 | 12.39% (109/880) | 36.00% (54/150) |
| Gemini 2.5 Flash, prior run on these same lines | 1/12 | 12.39% (109/880) | 36.00% (54/150) |

The CPU recognizer reduced character errors by 16.59 percentage points on
these lines and took a median of 3.12 seconds per line. The Arabic prompt
change was rejected. The CRNN's training and validation both used KHATT, so
the frozen MISRA sample may overlap its upstream validation. On 12 separate
SAQR test lines from distinct writers, the pinned CRNN read 12/12, matched
0/12 exactly, and measured 20.41% character error (139/681) and 62.40% word
error (78/125). Only the handwritten crops were passed to the CPU model. This
second result measures transfer to copied prose. Mixed-script exam answers,
multiline work and mathematical notation still need validation. The checkpoint
alphabet omits Arabic-Indic digits, the Unicode minus sign and Latin units. It
is an experimental recognizer for isolated Arabic lines, with no change to the
standard exam OCR profiles. [CRNN weights and model card](https://huggingface.co/FixFips/arabicocr-khatt/tree/d1e394ced68290bf92e88ba5d34bb02d710f9fc1) [SAQR paper](https://doi.org/10.1038/s41597-026-08545-w)

## Scan-to-grade comparison on the 12-paper fixture

Both arms used isolated databases, the saved scan preview, the approved template
and confirmed raster ownership against the roster. Each ran the persisted OCR
job handler. The synthetic answers in the scans are typeset. The local arm
used Qwen Vision 2B, and the explicit hybrid arm used Gemini 2.5 Flash.
Gemini received 48 box images across 36 successful crop requests, without any
complete pages, student names, rosters or answer keys in the extraction inputs.
Each arm rejected the same four damaged scans, including the swapped pages in
papers 7 and 8. The swapped scan committed zero submissions and grading jobs.

| Scan and OCR metric | Local | Gemini |
| --- | ---: | ---: |
| Papers completing OCR | 12/12 | 12/12 |
| Nonempty box reads | 48/48 | 48/48 |
| Exact normalized box reads | 42/48 | 45/48 |
| Exact unnormalized box reads | 37/48 | 41/48 |
| Q1 / Q2 / Q3 / Q4 exact (each out of 12) | 11 / 7 / 12 / 12 | 12 / 12 / 12 / 9 |
| Character error | 1.21% | 0.78% |
| Word error | 1.63% | 0.81% |
| Exact signed Q2 values | 7/12 | 12/12 |
| Negative Q2 values with minus preserved | 1/3 | 3/3 |
| Detected known printed question fragments | 0 | 0 |
| Papers blocked by extraction readiness | 0 | 0 |
| OCR job elapsed time | 106.4 s | 196.7 s |

Local Q2 errors included dropped Arabic-Indic quantities and signs. Gemini's
three errors affected Q4 formula notation. These numbers describe the full
workflow; the earlier direct Gemini crop run measured 47/48. Both modes retain
the original pages and the OCR text can be checked during instructor review.

Both arms used the same local Qwen 4B assessor and verifier in text-only mode.
The evaluator used the persisted OCR without correcting it first. It saved
synthetic instructor marks only after recording the raw AI results.

| Grading and export metric | Local OCR | Gemini OCR |
| --- | ---: | ---: |
| Completed grading jobs | 12/12 | 12/12 |
| Proposals saved | 48/48 | 48/48 |
| Exact AI scores | 43/48 (89.6%) | 46/48 (95.8%) |
| AI scores within one point | 45/48 | 46/48 |
| Exact criterion marks | 103/108 | 106/108 |
| Mean absolute error | 0.167 marks | 0.083 marks |
| Exact complete AI paper totals | 7/12 | 10/12 |
| Proposed cohort total (reference 91/144) | 83/144 | 87/144 |
| Wrong AI scores requiring review | 5/5 | 2/2 |
| Proposals requiring review | 48/48 | 48/48 |
| Blackboard rows ready before review | 0/12 | 0/12 |
| Instructor marks saved from fixture labels | 48/48 | 48/48 |
| Exported totals matching the labels after review | 12/12 | 12/12 |
| Original AI proposals preserved after review | 48/48 | 48/48 |

Every wrong proposal was an under-award on Q2. Local OCR dropped or garbled
digits and signs on five papers. The Gemini extraction supplied the correct
quantity on all 12, but the grader missed the result mark on two positive
`٤ N` reads. Both arms matched all 12 Q3 marks, including all nine 2/3 marks
for incomplete inverse explanations. Both completed without a grading job
failure or recorded timeout. The two arms shared one text runner. Median
elapsed grading job time was 484.4 s in the local OCR arm and 480.5 s in the
Gemini OCR arm, including queue contention on the runner. These times describe
the concurrent benchmark and do not compare standalone provider latency.

The subsequent export check on the same clean scan saved 48 instructor marks
and confirmed 12/12 Blackboard rows. Changing one stored copy caused preflight
and Blackboard to hold that paper while preserving its mark and including
the other 11. Restoring the exact bytes restored the original CSV.

### Arabic-Indic number grading follow-up

MISRA now gives the grader a parsed value for a supported standalone quantity
alongside the unchanged OCR string, sign, unit and source span. It parses the
written number without assigning credit or filling in missing digits. A fresh
local grading check used five saved Gemini Q2 transcriptions from the benchmark.
Both `٤ N` cases that previously scored 1/3 earned the reference 3/3. A negative
quantity, an answer without a unit, and a correctly read ASCII-digit quantity
also retained their reference scores. All five proposals stayed in instructor
review. The table above reports the original 48-answer run. This check covers
the five retested answers and does not measure an updated class-wide rate.

## Local numeral and minus-sign recovery rerun

The same 12 papers ran through saved intake, local answer-box OCR, the updated
local grader, instructor marking and Blackboard export in isolated storage.
A local pixel check recovered the five incomplete Q2 reads. It matches visible
glyphs against a reference bank and requires the OCR unit and visible unit to
agree. The resulting text remains partial evidence tied to the original box.

| Metric | Previous local | Updated local |
| --- | ---: | ---: |
| Exact OCR box transcriptions | 42/48 | 47/48 |
| OCR character error | 1.21% | 0.09% |
| Exact signed Q2 quantities | 7/12 | 12/12 |
| Negative Q2 quantities with minus preserved | 1/3 | 3/3 |
| Exact Q2 marks | 7/12 | 12/12 |
| Exact AI marks | 43/48 | 48/48 |
| Exact AI criterion marks | 103/108 | 108/108 |
| Exact AI paper totals | 7/12 | 12/12 |
| Exported finals matching references | 12/12 | 12/12 |

The lone OCR mismatch was lowercase `c` on Q1 and earned the reference mark.
All 48 proposals required instructor review. The swapped scan created zero
submissions or jobs. The cohort total was 91/144. OCR took 94.3 seconds and
grading took 48.1 minutes on the dedicated local runner. On 120 deliberately
incomplete reads from six separate fonts, the recovery matched 23 and abstained
on 97. It abstained on all 48 nonnumeric controls. MECH 101 is typeset and was
used during development. The result does not establish handwriting accuracy.

The bundled reference archive contains rendered glyph bitmaps from Amiri,
Cairo, Noto Naskh Arabic and Noto Sans Arabic. It contains no exam material or
font binaries. The generation script is `misra_backend/scripts/build_printed_glyph_references.py`.
[OFL font sources](https://github.com/google/fonts/tree/0971bed9ebd93c249db44ee5a31ec097da47fe24/ofl)

## Model configuration and how to interpret the comparison

| Role | Model used |
| --- | --- |
| Local OCR of approved boxes | Ollama `qwen3-vl:2b-instruct`, 6,144 context tokens |
| Text assessment | Ollama `qwen3:4b-instruct`, 6,144 context tokens |
| Verification | A separate call to the same `qwen3:4b-instruct` model |
| Hosted OCR comparison | `gemini-2.5-flash`, with the same local assessment and verification models |
| Arabic prose experiment | Pretrained FixFips `arabicocr-khatt` CRNN, CPU inference only |

We did no model-weight training or fine-tuning. The changes were in MISRA's
workflow. It reads verified answer boxes, suppresses detected printed prompt
echoes, validates verifier output, and checks the original pixels for specific
missing printed quantities. It supplies signed numeric values alongside the
unchanged cited text. Q3 requires evidence of the inverse relationship for the
third mark. The external Arabic CRNN stayed in the experiment.

Before and after used the same 12 typeset papers, 48 answers and 108 rubric
criteria. Both sent the stored OCR text directly to the same text grader.
Exact OCR compares normalized text with fixture transcriptions. Exact marks
compare AI proposals with fixed reference marks before instructor review.
The final CSV check compares simulated instructor decisions with the fixture
totals. All work used isolated data. The fixture was used during development,
and all 48 updated proposals still required instructor review.

## Thesis framing and prior work

An implementation contribution is MISRA's targeted second read for an incomplete
short quantity. A verified blank form isolates added ink. The second read needs
a distinct visual match for each glyph and agreement with the first OCR read on
the unit. A minus sign needs its own visual match. The answer key is never an
input to recovery. Ambiguous cases keep the original read, and accepted recovery
stays linked to its original answer box for review.

Blank-form subtraction and glyph-template matching are established OCR methods.
Describe this as their application to MISRA's exam workflow. The improvement on
the reused, typeset MECH 101 fixture is a development result. Report the separate
handwriting results and their limits alongside it. Keep CS3151 teacher labels
sealed until the local proposals are frozen. Cite both the benchmark and the
earlier methods when drafting the report.
[Early form subtraction](https://patents.google.com/patent/US5694494A/en) ·
[Character recognition survey](https://ptacts.uspto.gov/ptacts/public-informations/petitions/1476014/download-documents?artifactId=ttYPReMftqoU9XUIjVlxgM1vH_EDm78YODPW7eadqYIqWt2cG19K9eo#page=5)
