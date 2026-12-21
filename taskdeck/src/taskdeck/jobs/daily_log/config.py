"""Settings shared by the Daily Log jobs (stored once, under the Daily Log job)."""

from taskdeck.core import WIFI_ONLY, Field
from taskdeck.shared.llm import GEMINI_URL

DEFAULT_SHEET_ID = "1RemIJ0pmrN-zj58cpeHd4Jas2ix2ss3aTef14_zEkec"

SETTINGS = (
    Field.text("llm_url", "AI Workstation URL",
               help="llama.cpp chat endpoint, tried first, e.g. "
                    "http://192.168.1.50:8080/v1/chat/completions or its Tailscale address"),
    Field.text("llm_model", "AI Workstation model name", default="local"),
    Field.text("llm_api_key", "AI Workstation API key", secret=True, credential="ai_workstation_llm_key",
               help="The --api-key llama-server was started with. Leave blank if it has none."),
    Field.text("fallback_api_key", "Gemini API key (fallback)", secret=True, credential="gemini_api_key",
               help="Used when the AI Workstation is offline. Paste the key from aistudio.google.com (pasting the whole "
                    "curl command it shows works too). Leave blank for no fallback."),
    Field.text("fallback_model", "Gemini model(s)", default="gemini-flash-latest",
               help="Comma-separated, tried in order. gemini-flash-lite-latest is always tried last "
                    "(each model has its own free daily limit)."),
    Field.text("fallback_url", "Fallback URL", default=GEMINI_URL,
               help="Any OpenAI-compatible chat-completions endpoint works here."),
    Field.text("sheet_id", "Sheet ID", default=DEFAULT_SHEET_ID, required=True),
    Field.text("sheet_tab", "Tab name", default="Database",
               help="The tab of recorded values. Reconcile builds the “Estimated” tab from it."),
    Field.text("service_account_json", "Google service account key (JSON)", secret=True, importable=True, required=True,
               credential="google_service_account",
               help="Tap Paste after copying the whole .json key text, or Import the file. Share the sheet with the key's "
                    "client_email as Editor."),
    Field.number("car_mpg", "Car's average mpg",
                 help="From the dashboard, e.g. 37.4. With a gas line's amount (“…, $11.03”), the range it added is "
                      "checked against it. Leave blank to skip that check."),
    WIFI_ONLY,
)
