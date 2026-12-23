"""Ask an AI model to extract raw values from the log: the AI Workstation first,
then the cloud fallback (Gemini) if the workstation can't be reached or fails."""

from __future__ import annotations

from typing import Any

from taskdeck.shared.llm import GEMINI_URL, ModelEndpoint, chat_json_with_fallback, ping

PROMPT = """You extract data from a delivery driver's daily log. Reply with ONLY a JSON object, no other text.
Keys (use null when a value is missing):
  weekday: the day name in the log's first line ("Sunday"), or null
  month: number 1-12
  day: number
  departure_time: "HH:MM" 24-hour
  departure_mileage: number
  online_time: "HH:MM" 24-hour, the first "Online at"
  offline_time: "HH:MM" 24-hour, the last "Offline at"
  arrival_time: "HH:MM" 24-hour
  arrival_mileage: number
  batches: integer
  orders: integer
  earnings: number, no currency symbol
  active_minutes: integer, the total time in "N batches for X hours and Y minutes", in minutes
  gas_fills: list of {"at": number, "after": number, "session": integer, "cost": number}, one per fill-up during the shift
  off_shift_gas: list of {"when": "before" or "after", "at": number, "after": number, "cost": number}, one per
    "Gas before shift" / "Gas after shift" line; [] when there are none
  breaks: list of {"offline_time": "HH:MM", "offline_mileage": number, "online_time": "HH:MM", "online_mileage": number},
    one per time the driver went offline and later came back online; [] when they didn't
Labels in the log:
  "Start time" = departure_time (leaving home). It is NOT online_time.
  "Online at" = online_time; "Offline at" = offline_time (the delivery app's on/off times).
  "Arrival time" = arrival_time (back home).
  "Starting mileage" = departure_mileage; "Ending mileage" = arrival_mileage.
  "N orders for $X" = orders N and earnings X.
  "N batches for X hours and Y minutes" = batches N and active_minutes X*60+Y (numbers may be words: "Six").
  A break: an "Offline at" (and "Offline mileage") followed later by "Back online at" (and "Back online
  mileage"). A gas fill-up's session is 1 before the first break, 2 after it, and so on.
  "Gas before shift at X, filled to Y, $Z" = off_shift_gas {"when": "before", "at": X, "after": Y, "cost": Z};
  "Gas after shift ..." the same with "when": "after". These are NOT gas_fills.
  "$Z" on a gas line = its "cost" (null when there's no amount).
Only fill a key from its own label; if that label is absent, use null.
Notes: times like 2146 mean 21:46. Mileage values are fuel range shown on the dash, not odometer readings.
For a fill-up, "at" is the range when gas was bought and "after" is the range after filling."""


# Tried after the configured Gemini model(s): it has its own free-tier quota (each model's
# daily limit is separate) and parses these logs correctly in about a second.
LAST_RESORT_MODEL = "gemini-flash-lite-latest"
BUSY_GEMINI_TIMEOUT = 15  # seconds, for a Gemini model that isn't the last one tried


def endpoints(settings: dict[str, Any]) -> list[ModelEndpoint]:
    s = {k: (v or "") if isinstance(v, str) or v is None else v for k, v in settings.items()}
    out = [ModelEndpoint("AI Workstation", s.get("llm_url", ""), s.get("llm_model") or "local",
                         api_key=s.get("llm_api_key", ""), timeout=120)]
    if (s.get("fallback_api_key") or "").strip():
        models = [m.strip() for m in (s.get("fallback_model") or "gemini-flash-latest").split(",") if m.strip()]
        if LAST_RESORT_MODEL not in models:
            models.append(LAST_RESORT_MODEL)
        for model in models:
            label = "Gemini" if model == models[0] else f"Gemini ({model.removeprefix('gemini-').removesuffix('-latest')})"
            # Gemini answers in a second or two; a busy model can take ~30 s just to say so, so one with
            # another model behind it gets less time.
            timeout = 30 if model == models[-1] else BUSY_GEMINI_TIMEOUT
            out.append(ModelEndpoint(label, s.get("fallback_url") or GEMINI_URL, model,
                                     api_key=s["fallback_api_key"], timeout=timeout))
    return out


def ask_model(text: str, settings: dict[str, Any], on_wait=None, cancelled=None) -> tuple[dict[str, Any], str]:
    """Return (raw extraction, label of the model that answered). If the phone loses its connection, waits
    for it (on_wait says so; cancelled() raises to stop)."""
    raw, used = chat_json_with_fallback(endpoints(settings), PROMPT, text, on_wait=on_wait, cancelled=cancelled)
    return raw, used.label


def test_models(settings: dict[str, Any]) -> str:
    """Settings-screen check: try each configured model with a tiny request."""
    eps = endpoints(settings)
    lines = [ping(e) for e in eps]  # one tiny request per model (counts toward free-tier quotas)
    if len(eps) == 1:
        lines.append("Gemini: not set up (no API key)")
    return "\n".join(lines)
