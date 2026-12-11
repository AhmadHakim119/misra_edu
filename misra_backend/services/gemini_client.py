from google import genai
from google.genai import errors, types
import os
from tenacity import retry, stop_after_attempt, wait_exponential
from dotenv import load_dotenv

load_dotenv()

DEFAULT_MODEL = "gemini-2.5-flash"

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

# The Google SDK otherwise prefers GOOGLE_API_KEY whenever both variables are
# present in the parent shell. MISRA intentionally has one Gemini credential
# source so billing, quotas, and key rotation remain unambiguous.
os.environ.pop("GOOGLE_API_KEY", None)

client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

def _is_transient_error(retry_state):
    exception = retry_state.outcome.exception()
    if isinstance(exception, errors.APIError):
        return exception.code in (429, 500, 503)
    return False

@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    retry=_is_transient_error,
    reraise=True
)
def generate(contents, model=DEFAULT_MODEL, json_mode=False):
    from services.grading_control import check_grading_active

    check_grading_active()
    if client is None:
        raise RuntimeError("This operation needs GEMINI_API_KEY (OCR/setup or Gemini grading). Configure it or use an explicitly supported alternative; no fallback was attempted.")
    config = types.GenerateContentConfig(
        http_options=types.HttpOptions(timeout=60_000),
        response_mime_type="application/json" if json_mode else "text/plain"
    )
    response = client.models.generate_content(
        model=model,
        contents=contents,
        config=config
    )
    check_grading_active()
    return response.text
