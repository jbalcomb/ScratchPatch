"""Upload bank exports: Bank of America CSV downloads to the budget service, which works out each file's account
from its running balance (the file name only breaks a tie) and stores the whole batch or none of it. Every
match is logged on the service (matches.log) to see later where matching went wrong. See docs/jobs/budget.md."""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path

from taskdeck.core import Field, JobPlugin, Pipeline, Problem, Result, Stage, StepError, step
from taskdeck.shared.http import HttpError, post_json

from . import data
from .config import SETTINGS

MAX_BYTES = 10 * 1024 * 1024  # the service's limit per file
# Field -> the account it is for (None: the service works it out).
PICKED = {"daily": "checking", "bills": "bills", "save": "savings"}
FIELD_FOR = {account: name for name, account in PICKED.items()}
GROUP = "Bank exports"


def _send(settings, files, force, dry_run):
    """POST the batch; returns the service's answer {ok, results} (a refused batch is an answer, not an error)."""
    url = data.service_url(settings.get("budget_url") or "") + "/api/upload"
    try:
        return post_json(url, {"files": files, "force": force, "dry_run": dry_run}, timeout=120)
    except HttpError as exc:
        if exc.status == 409:
            try:
                return json.loads(exc.body)
            except ValueError:
                pass
        raise StepError(f"The budget service didn't take the upload: {exc}") from None


def _line(r):
    """One file's outcome: (file name, what happened), with the accounts by their names on the sheet."""
    text = re.sub(r"\b(checking|bills|savings)\b", lambda m: data.ACCOUNT_LABELS[m.group(1)], r["message"])
    return r["name"], text


@step(Stage.VALIDATE, name="read the exports")
def read(ctx):
    picked = [(Path(ctx[name]), account) for name, account in PICKED.items() if ctx[name]]
    paths = picked + [(Path(p), None) for p in ctx["more"]]
    if not paths:
        raise StepError("Choose at least one export.")
    seen, files, sources = set(), [], []
    for path, account in paths:
        path = path.expanduser()
        if path.resolve() in seen:
            raise StepError(f"{path.name} is chosen twice.")
        seen.add(path.resolve())
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise StepError(f"Couldn't read {path}: {exc.strerror or exc}") from None
        if not raw or len(raw) > MAX_BYTES:
            raise StepError(f"{path.name} is empty or larger than 10 MB.")
        files.append({"name": path.name, "account": account, "data": base64.b64encode(raw).decode("ascii")})
        sources.append((FIELD_FOR.get(account), str(path)))
    ctx["files"], ctx["sources"] = files, sources


@step(Stage.EXECUTE, name="check them with the budget service (nothing stored yet)")
def check(ctx):
    ctx["answer"] = _send(ctx.settings, ctx["files"], ctx["skip_check"], dry_run=True)


def sorted_inputs(sources, results):
    """Each unsorted file the service placed in an account, moved to that account's field when it's free; the
    rest (not placed, a second file for an account) stay unsorted. {} when nothing moves."""
    if len(results) != len(sources):  # the answer doesn't line up with what was sent: leave the form alone
        return {}
    rows = {name: "" for name in PICKED}
    for field, path in sources:
        if field:
            rows[field] = path
    unsorted, moved = [], False
    for (field, path), r in zip(sources, results):
        if field:
            continue
        target = FIELD_FOR.get(r.get("account")) if r.get("status") in ("ok", "stored") else None
        if target and not rows[target]:
            rows[target], moved = path, True
        else:
            unsorted.append(path)
    return {**rows, "more": "\n".join(unsorted)} if moved else {}


@step(Stage.PRESENT)
def show(ctx):
    answer, files = ctx["answer"], ctx["files"]
    results = answer.get("results") or []
    lines = [_line(r) for r in results]
    inputs = sorted_inputs(ctx["sources"], results)
    if answer.get("ok"):
        storing = sum(1 for r in results if r["status"] == "ok")
        ctx.result = Result(title=f"Ready to upload {storing} of {len(results)} exports", table=lines,
                            payload={"files": files, "force": ctx["skip_check"]} if storing else None,
                            warning=None if storing else "Nothing to store: no transactions in these downloads.",
                            inputs=inputs)
    else:
        ctx.result = Result(title="Not uploaded: every file has to fit before any is stored", table=lines,
                            warning="Fix the files marked above (pick a file's account in Daily, Bills or Save, "
                                    "or turn on Skip the balance check), then run again.", inputs=inputs)


class UploadExports(JobPlugin):
    id = "budget_upload"
    title = "Upload bank exports"
    description = ("Send Bank of America CSV downloads to the budget service. Each file's account is worked out "
                   "from its running balance; all files are stored, or none.")
    icon = "UPLOAD_FILE_OUTLINED"
    tags = ("budget", "bank", "upload", "csv", "export", "bank of america", "transactions", "money")
    category = "Money"
    settings = SETTINGS
    settings_from = "budget_reconcile"
    run_label = "Check files"
    commit_label = "Upload"
    committed_label = "Uploaded"
    after_commit_job = "budget_reconcile"
    on_drop = "commit"  # dropped on the desktop: checked, and uploaded when every file fits
    fields = (
        Field.file("daily", "Daily", extensions=(".csv",), group=GROUP),
        Field.file("bills", "Bills", extensions=(".csv",), group=GROUP),
        Field.file("save", "Save", extensions=(".csv",), group=GROUP),
        Field.files("more", "Not sorted yet", extensions=(".csv",), lines=2, group=GROUP,
                    help="Add the downloads (stmt.csv, stmt 2.csv, ...) to the box: Check files works out each "
                         "one's account from its running balance and moves it to its row. Browse on a row picks "
                         "that account's file yourself."),
        Field.toggle("skip_check", "Skip the balance check",
                     help="Only for a file whose account you picked above that doesn't carry on from what's stored "
                          "(days missing between downloads)."),
    )

    def build_pipeline(self):
        return Pipeline([read, check, show])

    def check_ready(self, settings):
        # Just the address: Google isn't used, so the sheet key isn't needed.
        if not str(settings.get("budget_url") or "").strip():
            return [Problem("Set “Budget service address” in this job's settings.", fix="settings")]
        return []

    def commit(self, payload, settings):
        if not isinstance(payload, dict) or "files" not in payload:
            raise StepError("Nothing to upload. Check the files first.")
        answer = _send(settings, payload["files"], payload.get("force", False), dry_run=False)
        results = answer.get("results") or []
        if not answer.get("ok"):
            raise StepError("Nothing stored. " + "; ".join("{}: {}".format(*_line(r)) for r in results
                                                           if r["status"] == "error"))
        return "Stored " + "; ".join(f"{data.ACCOUNT_LABELS[r['account']]}: {r['new']} new transactions"
                                     for r in results if r["status"] == "stored") + "."


PLUGINS = (UploadExports(),)
