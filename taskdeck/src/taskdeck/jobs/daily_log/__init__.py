"""Daily Log → Google Sheet: parse a pasted delivery log with the local AI model,
preview the row, and append it to the sheet on confirmation (see docs/jobs/daily_log.md)."""

from taskdeck.core import (Field, JobPlugin, NeedsConfirmation, Pipeline, Problem, Result, SettingsAction, Stage,
                           StepError, step)
from taskdeck.shared.google import GoogleError
from taskdeck.shared import tailscale
from taskdeck.shared.http import HttpError, reachable
from taskdeck.shared import steps

from . import checks, extract, reconcile, reconcile_job, sheets
from .config import SETTINGS
from .record import (COLUMNS, build_records, day_off_record, display_value, header_problems, mileage_warnings, missing_fields,
                     num, split_logs)

_HIDDEN_WHEN_EMPTY = ("session", "gas_before_shift", "gas_after_shift")  # most days don't have them


@step(Stage.VALIDATE)
def model_configured(ctx):
    ctx["logs"] = split_logs(ctx["log"])  # several days at once, a blank line between them
    ctx["day_off"] = [day_off_record(log) for log in ctx["logs"]]  # "12/3 Off": no model needed
    if not all(ctx["day_off"]) and not any(e.configured for e in extract.endpoints(ctx.settings)):
        raise StepError("Set the AI Workstation URL or a Gemini API key in this job's settings (the tune icon at the top).")


@step(Stage.EXECUTE, name="ask AI model")
def extract_values(ctx):
    ctx["raw"], ctx["parsed_by"] = [], []
    many = len(ctx["logs"]) > 1
    for i, (log, off) in enumerate(zip(ctx["logs"], ctx["day_off"]), 1):
        if many:
            ctx.status(f"log {i} of {len(ctx['logs'])}", i - 1, len(ctx["logs"]))
        if off:
            raw, by = None, "the day-off rule"
        else:
            try:
                where = f"log {i} of {len(ctx['logs'])}" if many else ""
                raw, by = extract.ask_model(
                    log, ctx.settings, cancelled=ctx.check_cancelled,
                    on_wait=lambda text, where=where: ctx.status(" · ".join(p for p in (where, text) if p)))
            except StepError as exc:
                raise StepError(f"Log {i} ({log.splitlines()[0][:40]}): {exc}" if many else str(exc)) from None
        ctx["raw"].append(raw)
        ctx["parsed_by"].append(by)


@step(Stage.EXECUTE)
def calculate(ctx):
    records, by = [], []  # a split day gives one record per session
    for off, raw, parsed_by in zip(ctx["day_off"], ctx["raw"], ctx["parsed_by"]):
        day = [off] if off else build_records(raw)
        records += day
        by += [parsed_by] * len(day)
    ctx["records"], ctx["parsed_by"] = records, by


def _rows(record: dict) -> list[tuple[str, str]]:
    return [(c.label, display_value(c.field, record.get(c.field))) for c in COLUMNS
            if c.field not in _HIDDEN_WHEN_EMPTY or record.get(c.field) not in (None, "", "-")]


def _name(record: dict) -> str:
    """``10/16/2026``, or ``12/13/2026 session 2`` on a split day."""
    name = record.get("date") or "no date"
    return f"{name} session {record['session']}" if record.get("session") else name


def sanity(records: list[dict], settings) -> list[str]:
    """The sanity checks on what was parsed (checks.py, default limits: parsing doesn't read the sheet). Each
    record remembers which were shown, so Save only asks about the ones found against the sheet."""
    issues = checks.paste_issues(records, reconcile.parse_date, num(settings.get("car_mpg")))
    for record in records:
        record["_warned"] = [i.ident for i in issues]
    return [i.text for i in issues]


@step(Stage.PRESENT)
def preview(ctx):
    records, by = ctx["records"], ctx["parsed_by"]
    found = sanity(records, ctx.settings)
    if len(records) == 1:
        record = records[0]
        missing = missing_fields(record)
        notes = ([f"Not found: {', '.join(missing)}."] if missing else []) + mileage_warnings(record) + found
        ctx.result = Result(
            title=(f"Row for {record['date']}" if record.get("date") else "Row preview") + f" · parsed by {by[0]}",
            rows=_rows(record),
            warning=" ".join(notes) or None,
            payload=record,
        )
        return
    rows, warnings = [], []
    for i, (record, parsed_by) in enumerate(zip(records, by), 1):
        rows.append((f"— Row {i}: {_name(record)} —", f"parsed by {parsed_by}"))
        rows += _rows(record)
        missing = missing_fields(record)
        if missing:
            warnings.append(f"Row {i} ({_name(record)}) not found: {', '.join(missing)}.")
        warnings += [f"Row {i}: {w}" for w in mileage_warnings(record)]
    warnings += found
    ctx.result = Result(title=f"{len(records)} rows, saved in this order", rows=rows,
                        warning=" ".join(warnings) or None, payload=records)


class DailyLog(JobPlugin):
    id = "daily_log"
    title = "Daily Log to Sheet"
    description = "Paste a delivery log; the local AI extracts it and a row is added to the Google Sheet."
    category = "Work"
    icon = "LOCAL_SHIPPING_OUTLINED"
    tags = ("instacart", "gig", "delivery", "mileage", "gas", "earnings", "google sheets", "log")
    fields = (Field.multiline("log", "Paste today's log", required=True, lines=12,
                              help="Several days at once: a blank line between them"),)
    settings = SETTINGS
    settings_actions = (SettingsAction("Test AI models", extract.test_models, icon="NETWORK_CHECK"),)
    run_label = "Parse log"
    commit_label = "Save to sheet"
    committed_label = "Saved to sheet"
    clear_after_commit = True  # ready for the next day's log once one is saved

    def check_ready(self, settings):
        problems = super().check_ready(settings)
        url = (settings.get("llm_url") or "").strip()
        if not url and not (settings.get("fallback_api_key") or "").strip():
            problems.append(Problem("Set the AI Workstation URL or a Gemini API key, so the log can be parsed."))
        if url and not url.startswith(("http://", "https://")):
            problems.append(Problem("The AI Workstation URL must start with http:// (e.g. http://192.168.1.50:8080/v1/chat/completions)."))
        elif "localhost" in url or "127.0.0.1" in url:
            problems.append(Problem("The AI Workstation URL points at the phone itself (localhost). Use the workstation's "
                                    "network or Tailscale address.", blocking=not (settings.get("fallback_api_key") or "").strip()))
        return problems + sheets.setup_problems(settings)

    def check_ready_online(self, settings):
        """Sign in to Google and check the sheet (no AI quota used); see if the workstation answers."""
        problems = []
        try:
            values = sheets.make_backend(settings, timeout=10).rows()
            bad = header_problems(values[0] if values else [])
            if bad:
                problems.append(Problem("Sheet headers don’t match: " + "; ".join(bad) +
                                        ". Fix row 1 of the sheet, then check again.", fix="recheck"))
            else:
                plan = reconcile.plan(values)
                if plan.changed:
                    problems.append(Problem("The sheet needs tidying: " + " ".join(plan.changes), blocking=False,
                                            fix=f"job:{reconcile_job.PLUGIN.id}"))
        except StepError as exc:
            message = str(exc)
            offline = "Can't reach" in message or "didn't answer" in message
            problems.append(Problem(("Couldn't check the Google Sheet (no connection?): " if offline else "") + message,
                                    blocking=not offline, fix="recheck" if offline else "settings"))
        except (GoogleError, HttpError) as exc:
            problems.append(Problem(str(exc)))
        url = (settings.get("llm_url") or "").strip()
        if url and not reachable(url, 3):
            has_gemini = bool((settings.get("fallback_api_key") or "").strip())
            why = tailscale.why_unreachable(url)  # e.g. the phone isn't on Tailscale
            if why:
                text = f"The AI Workstation isn't reachable: {why}." + (" Until then Gemini parses the log."
                                                                         if has_gemini else "")
            else:
                text = "The AI Workstation isn't reachable right now" + (
                    ", so Gemini will parse the log." if has_gemini else ". Turn it on, or add a Gemini key.")
            problems.append(Problem(text, blocking=not has_gemini, fix="recheck"))
        return problems

    def build_pipeline(self):
        return Pipeline([steps.require("log"), model_configured, extract_values, calculate, preview])

    def commit(self, payload, settings):
        records = payload if isinstance(payload, list) else [payload]
        if not records or not all(isinstance(r, dict) and "date" in r for r in records):
            raise StepError("Nothing to save. Parse the log first.")
        backend = sheets.make_backend(settings)
        mpg = num(settings.get("car_mpg"))
        if len(records) == 1:
            return sheets.save_record(records[0], backend, mpg)
        done: list[str] = []  # one at a time, in order; a row that needs an OK stops here and asks
        for i, record in enumerate(records):
            try:
                done.append(sheets.save_record(record, backend, mpg))
            except NeedsConfirmation as ask:
                before = f"Saved so far: {'; '.join(done)}. " if done else ""
                raise NeedsConfirmation(before + str(ask), ask.confirm_label + (" and save the rest" if
                                        i < len(records) - 1 else ""), [ask.payload, *records[i + 1:]]) from None
            except StepError as exc:
                before = f"Saved so far: {'; '.join(done)}. " if done else ""
                raise StepError(f"{before}{_name(record)}: {exc}") from None
        return "; ".join(done)


PLUGIN = DailyLog()
PLUGINS = (PLUGIN, reconcile_job.PLUGIN)
