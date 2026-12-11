# Local Qwen grading and page reading

**Fully local Qwen** in **Settings → AI services** uses Ollama for page
reading (including exam import), guide and quiz drafting, grading and
verification. The default models are `qwen3-vl:2b-instruct` and `qwen3:4b-instruct`.
Qwen Vision reads pages and handles grading and verification requests with
images. Qwen3 Instruct drafts material and handles text-only grading and
verification. The selected grading-input policy still determines which
evidence is sent. Existing hybrid setups and saved job profiles retain their
original routing.

If Ollama reports the Windows CUDA runner crash, MISRA makes one CPU attempt
with the same model and complete evidence. The remainder of that job uses CPU
for vision calls. A terminal local model error is surfaced in Activity instead
of repeatedly trying the same provider request. Use **Stop grading** in
Activity to stop queued work or interrupt an in-flight Ollama grading request.
Hosted requests can still finish before the worker reaches its next checkpoint.
Completed answers remain saved and a stopped job can be resumed from Activity.
If a primary proposal was already saved before an image comparison was
interrupted, resume keeps the proposal and reports the incomplete comparison
for instructor review.

Open **Settings → AI services** in `/app/account.html`. New requests from the
instructor app default to **Fully local Qwen**. **Save AI setup** retains the
selected profile on this browser. **Server configuration** uses the environment-
selected providers. The legacy **Local Qwen Vision + Gemini page reading**
profile uses native vision for grading and verification and text Qwen for guide
drafting.

The legacy **Local Qwen + Gemini page reading** profile uses the installed Ollama
`qwen3:4b-instruct` for text guide drafting, criterion grading and verification. Gemini
`gemini-2.5-flash` reads student pages, material pages, recovery images and
image-based exam/key imports. Reading images during setup explicitly uses the
OCR role; it is not a failed local call followed by a hosted fallback.

This is the recorded local grading baseline, not a validated best model.
Every new local grading proposal receives a `local_model_evaluation_pending`
review finding. Instructor review remains necessary even if the verifier agrees.
Existing instructor decisions, grades, approved guides and export logic are
preserved. Similarity scores do not award marks or bypass the model/check stages.
Bounded BM25 and the existing approved-source rules remain unchanged.

## Start and check

1. Keep Ollama running on the MISRA computer, with `qwen3:4b-instruct` installed.
   The Vision setup also needs `qwen3-vl:2b-instruct` by default. `ollama list` checks
   installation without generating text. No new Python/npm dependencies are required.
2. Choose **Fully local Qwen** for an Ollama-only run. The hybrid presets need
   the server-side Gemini credential for page reading.
3. Restart the API and RQ worker to load the new code, then reload the instructor
   app. No database migration or environment-file rewrite is required.
4. Choose **Check local model** in Settings for the selected local setup. This
   authenticated check reads Ollama's `/api/tags` and starts no inference.
5. From `misra_backend/`, run `python -m scripts.smoke_local_grading --mode image_text`.
   Run `python -m scripts.smoke_local_grading --mode text_only` separately if the
   paper uses checked-text grading. The smoke runs the backend assessor and
   verifier on a synthetic force calculation in an in-memory database. It prints
   the saved proposal, review status and elapsed time. Add `--case worked` to
   exercise a worked answer with four rubric criteria. Add `--answer-box` in
   image mode to send both the original page and an instructor-confirmed crop
   through assessment and verification. Check `ollama ps` for the
   model's context and GPU/CPU placement. Wait for a passing smoke before retrying
   a paper that timed out.
6. To switch a failed or paused paper to the newly saved setup, open it and choose
   **Continue with current AI setup** once. It only queues answers still missing a
   grade. Activity's retry uses the model saved with the job, including an older
   `qwen3-vl:4b-instruct` if that was the original route.

The default Ollama address is `http://127.0.0.1:11434`. The existing
`LOCAL_AI_BASE_URL` can specify another loopback Ollama port, with optional `/v1`.
Remote hosts, credentials, queries, other paths, redirects and proxy forwarding
are rejected for this profile. See `.env.example` for the native presets'
fixed text and vision context settings, model choices, image size limit, timeout
and model keep-alive. When Ollama reports an output cap and remaining context,
whole-page handwriting extraction, grading and verification can retry once with
a larger output allowance at the same context size. The handwriting reader
requests structured segments and a separate region inventory. It keeps the
original page in color and saves only validated extraction. When the full-page
read runs out of room, MISRA can read a fixed set of configured answer slots or
read two sections separated by a quiet scan band. It retains the original page
coordinates and flags coverage for review. If a page still exceeds capacity,
MISRA saves the other pages and blocks grading until the instructor checks that
original page and saves its recovered answers in Extraction. If grading verification
still exceeds capacity, a validated assessment is saved for instructor review. If
assessment exceeds capacity, that answer stays ungraded for **Mark by question**
and the worker continues to the next answer. Native assessment with an exact
rubric uses one response slot per criterion and the approved marks for that slot.
The configured OpenAI-compatible
endpoint has its own server-side context configuration.

Run one MISRA worker for both queues on a single GPU. Chat calls are serialized
within each process. `ollama ps` shows context and placement, and `nvidia-smi -l 2`
shows GPU memory use during a request. Restart the API and worker after changing
MISRA's settings. Ollama tray restart is needed when changing `OLLAMA_*` settings.

## Evidence and failure boundaries

- The browser sends only an allowlisted profile ID in
  `X-Misra-Inference-Profile`. It cannot supply arbitrary models, URLs or prompts
  through that setting. Requests without the header retain existing server
  configuration, including older clients.
- A request-local context selects the profile without changing `os.environ` or
  another instructor's in-flight request. Accepted jobs store the versioned,
  non-secret routing profile in existing JSON payloads. Workers restore the
  saved model routes and use current process hardware limits on execution/retry.
  Changing the browser choice alone leaves an accepted job's routing intact.
  Legacy persisted jobs without a snapshot stop before worker inference. Whole-paper
  grading can use **Continue with current AI setup** to explicitly choose a route.
- Profile jobs use a versioned worker entry point. A worker with cached older
  routing code fails before inference with a restart/retry instruction rather
  than processing a local request on its old provider. A broken local
  configuration does not block authentication or password recovery.
- Check local model reports invalid hardware limits by setting name. Local
  inference stops before sending evidence if a configured hardware limit fails
  validation.
- The text-only Local Qwen setup rejects images. Image-required grading, image-only reference evidence
  and visual audit modes fail explicitly instead of dropping images, weakening
  a question's policy or sending the grade to Gemini. Check the original work
  and choose a configured vision-capable setup when that evidence is required.
- Verification stays enabled for the local profile regardless of a process-wide
  verifier opt-out. Its findings cannot modify the primary marks. Invalid or
  incomplete output continues through the existing bounded validation/retry
  rules; no invalid grade becomes zero.
- Local failures have no automatic hosted grader fallback. Gemini page reading
  can incur its existing provider charges. Local generation has no hosted
  grading fee, but hardware, energy, latency and human effort still matter.
- Browser-storage failures keep the selected but unsaved choice visible and
  protect navigation. Failed profile loading disables saving and offers reload.

## Recorded checks — 6 December 2026

One synthetic force calculation exercised the backend assessor and verifier in
SQLite, using Ollama 0.40.17 on a 4 GB RTX 3050 Laptop GPU. Vision Qwen 2B ran at
6,144 context with Ollama reporting 22% CPU and 78% GPU. Before the verifier
change, assessment completed and verification exhausted its 1,536 output tokens.
The backend saved no proposal. After bounding the native verification schema to
the actual criterion IDs and brief explanations, verification completed with 249
output tokens. The isolated vision run saved a 2/2 proposal in 33.5 seconds and
kept it pending instructor review. The typed image covers one short answer.
The checked-text Qwen 4B run saved the same 2/2 proposal in 64.3 seconds and also
kept it pending review. Ollama reported 32% CPU and 68% GPU for that model.

## Recorded checks — 20 November 2026

The installed model inventory contained `qwen3:4b-instruct` and
`qwen3-embedding:0.6b`. The readiness endpoint confirmed the grader was installed
without inference. The embedding model is not used to auto-grade.

One opt-in synthetic software-testing question was graded in isolated in-memory
SQLite using the real local model, with both hosted completion functions blocked.
The run completed in 249.99 seconds, made two local calls, saved one grading run
and required instructor review. This is an integration check, not a grading
accuracy result, a speed advantage or an end-to-end OCR benchmark. It illustrates
the current laptop's substantial local latency.

The final backend regression run passed **808 tests**. The focused browser run
passed **14 tests** across desktop and mobile projects. JavaScript syntax checks
and `git diff --check` also passed. The API and production RQ worker were not
restarted, and the full browser suite was not run because its fixture host was
unreachable in this execution environment.

The backend regression suite and focused browser checks use synthetic fixtures
and mocked provider responses. Browser checks cover profile persistence, request
headers, unsaved/failed saves, reload, unavailable services, model readiness,
keyboard access, desktop/mobile, light/dark and Arabic/RTL. The local test host
could not reach its static-fixture listening port, so the focused browser run
served the actual workspace files through Playwright routes. It did not start
the application, use its real database or make paid inference calls.
