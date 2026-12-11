# Worker profile and recovery rollout

## Migration review

This change has zero schema statements and zero data backfill statements. It uses the existing `processing_jobs.payload`, `updated_at`, and `rq_job_id`. The database enum stays compatible with deployed installations. `activity_status()` translates the durable control request and row state into `pausing`, `stopping`, `cancelling`, `paused`, `stopped`, or `cancelled`.

`new_processing_job()` stores the resolved inference profile in `payload._inference_profile` before dispatch. The profile has provider and model names, approved loopback configuration where applicable, and routing switches. Server credentials stay in server configuration. A legacy job with no snapshot reaches a visible failure before inference. Explicit **Continue with current AI setup** replaces the snapshot on that same whole-paper job and keeps existing saved grades and run records.

Review a live rollout before touching the installation. With approval, first stop admissions to the live queue and let active work reach a safe checkpoint. Create a private database backup with the installation's established MariaDB backup procedure and verify it can be restored in an isolated database. Keep a consistent backup of referenced upload files when you need a complete disaster-recovery snapshot. Then restart the API and all RQ workers together so the route and executor agree on the profile contract. The existing [processing jobs upgrade](../misra_backend/scripts/upgrade_processing_jobs.py) is relevant only to databases that lack the existing job schema.

## Recovery behavior

`execute_processing_job()` claims the current RQ dispatch ID and writes a database heartbeat during long model calls. `recover_orphaned_jobs()` checks the database heartbeat and RQ heartbeat before locking and rechecking the same dispatch. Startup, RQ maintenance, and active-worker heartbeat maintenance all run the recovery sweep. A pending request settles after ownership expires. The corresponding database dispatch ID and obsolete MISRA Redis control key are cleared. RQ manages its own registries. If Redis cannot be checked, recovery waits. The default stale threshold is 90 seconds. Existing explicit `JOB_ORPHAN_AFTER_SECONDS` settings still apply.

Automatic redispatch is limited to jobs that never started and whole-paper grading jobs with saved-answer checkpoints and a known profile. A worker failure with an uncertain partial operation requires manual review. Recovery never submits an extra `ProcessingJob` record. Each recovery logs the job ID and the old and new status.

## OpenRouter configuration

To use Gemini via OpenRouter for page reading and free-first routing for the other stages, place the following settings in the private environment used by both the API and worker. Configure the key outside source control and remove any model overrides from the old provider. Restart both processes after approval and select **Server configuration** in Settings.

```dotenv
OPENROUTER_API_KEY=<private key>
OCR_PROVIDER=openrouter
OCR_MODEL=google/gemini-3.1-flash-lite
SETUP_PROVIDER=openrouter_free
GRADING_PROVIDER=openrouter_free
VERIFICATION_PROVIDER=openrouter_free
OPENROUTER_ALLOW_PAID_FALLBACK=true
```

For Gemini via OpenRouter on any other stage, use `openrouter` for that stage and set its model to `google/gemini-3.1-flash-lite` or remove its model override to use the default. Gemini through OpenRouter is a paid route. Free-first stages use compatible zero-priced candidates before a capped paid option. Image-bearing requests stay image-bearing. A shared free quota response skips remaining free candidates. Live catalog compatibility, account credits, actual provider response, cost, and latency are **not verified**. OpenRouter publishes the model and its current terms. [Gemini 3.1 Flash Lite on OpenRouter](https://openrouter.ai/google/gemini-3.1-flash-lite/api)
