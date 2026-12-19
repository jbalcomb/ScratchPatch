"""Named credentials: every key a plug-in needs is stored once, under a fixed name, and shared by every
job that uses it (docs/CREDENTIALS.md).

A plug-in names the credential on its secret setting::

    Field.text("service_account_json", "Google service account key (JSON)", secret=True,
               credential="google_service_account")

and the key is stored as ``credential:google_service_account``, not under the job or the field. Renaming a
job or a setting can't lose it, and Daily Log and Budget use one copy of the Google key.

RULES (tests/test_credentials.py enforces them):

* Never rename or remove a name in :data:`CREDENTIALS`: the stored keys are found by it, on every device.
* To replace one, move it to :data:`RETIRED` with the name that replaces it. Its stored value moves to the
  new name the next time the app starts (or the vault is unlocked).
* Every secret setting names a credential listed here, and every name here is used by some setting.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Credential:
    name: str
    label: str  # what it is, shown where a job asks for it and in the credentials list


CREDENTIALS: dict[str, Credential] = {c.name: c for c in (
    Credential("google_service_account", "Google service account key"),
    Credential("gemini_api_key", "Gemini API key"),
    Credential("ai_workstation_llm_key", "AI Workstation model API key"),
    Credential("home_runner_key", "Home Runner key"),
    Credential("chromers_token", "Storage machine's chromers token"),
    Credential("crossmess_sender", "CrossMess sender credentials"),
    Credential("recommender_token", "Recommender token (RECOMMENDER_TOKEN)"),
)}

# Old name -> the name that replaced it. Never remove an entry: a device may not have started since.
RETIRED: dict[str, str] = {}


def storage_key(name: str) -> str:
    return f"credential:{name}"


def current(name: str) -> str:
    """Follow :data:`RETIRED` to the name in use."""
    seen = set()
    while name in RETIRED and name not in seen:
        seen.add(name)
        name = RETIRED[name]
    return name
