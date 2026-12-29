"""Bank transactions from the budget service on the AI Workstation (GET /api/transactions)."""

from __future__ import annotations

import calendar
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from taskdeck.core import StepError
from taskdeck.shared import tailscale
from taskdeck.shared.http import HttpError, get_json

# The budget service files exports as checking / bills / savings; everywhere else they go by their nicknames
# (the budget sheet's Accounts tab). Cash isn't a bank account: ATM withdrawals and deposits move money in
# and out of it.
ACCOUNT_LABELS = {"checking": "Daily", "bills": "Bills", "savings": "Save", "cash": "Cash"}
NICKNAMES = {label.lower(): account for account, label in ACCOUNT_LABELS.items()}
CASH = "cash"
TRANSFER = "Transfer"  # money moved between the bank accounts: never spending
ATM = "Cash"           # rules.txt category of ATM withdrawals and deposits: a move to or from Cash
CASH_FROM = "checking"  # cash bills (rent) are withdrawn at the ATM from Daily (its card)...
CASH_KEPT_IN = "bills"  # ...but their money is kept in Bills: moved to Daily first
BANK, CASH_TAB, TIMELINE, PENDING = "bank", "cash tab", "timeline", "pending"  # where a transaction came from
PENDING_MARK = " (pending)"  # ends the description of a pending row the bank listed (written so on TimeLine)


@dataclass(frozen=True)
class Txn:
    account: str
    date: date
    description: str
    amount: int            # cents; negative = money out
    balance: int | None    # the bank's running balance after it
    category: str | None
    source: str = BANK     # BANK (an export), CASH_TAB, TIMELINE (a row typed on the TimeLine tab), or PENDING
                           # (the bank's pending "Processing" rows, read off its activity page)
    note: str = ""         # the Cash tab's Note column
    store: str | None = None  # the store, from budget's stores.tsv (bank transactions only)
    opening: bool = False     # the Cash tab's first row: the cash on hand when the tab was started

    @property
    def shop(self) -> str:
        """The store, or else the leading part of the description."""
        return self.store or merchant(self.description)

    @property
    def is_income(self) -> bool:
        """Income by category name ("Income: Paycheck"); lines in SnapShot's Income section count too, see
        :func:`income_names`."""
        return (self.category or "").startswith("Income")


@dataclass(frozen=True)
class Capture:
    """When an account's pending rows were last read off the bank's page, and its balance there then."""
    at: datetime
    rows: int
    balance: int | None


@dataclass(frozen=True)
class Feed:
    balances: dict[str, tuple[int, date]]   # account -> (latest balance, as of)
    txns: list[Txn]                          # oldest first
    pending: list[Txn] = field(default_factory=list)  # the last capture's pending rows (not in txns)
    captured: dict[str, Capture] = field(default_factory=dict)
    split: list[Txn] | None = None  # txns with charges split by line from their receipts (splits.py), if any

    @property
    def by_line(self) -> list[Txn]:
        """The transactions to count spending by line from: split charges in their parts."""
        return self.txns if self.split is None else self.split

    def counted_by_line(self) -> "Feed":
        """This feed with its split charges in parts, for what only counts by line (Reconcile)."""
        return Feed(self.balances, self.by_line, self.pending, self.captured)

    @property
    def through(self) -> date | None:
        """The latest day there is bank data for."""
        return max((d for _, d in self.balances.values()), default=None)


def parse_feed(data: dict[str, Any]) -> Feed:
    return Feed(
        {a: (v["balance"], date.fromisoformat(v["as_of"])) for a, v in data.get("accounts", {}).items()},
        [Txn(t["account"], date.fromisoformat(t["date"]), t["description"], t["amount"], t.get("balance"),
             t.get("category"), store=t.get("store")) for t in data.get("transactions", [])],
        [Txn(t["account"], date.fromisoformat(t["date"]), t["description"] + PENDING_MARK, t["amount"], None,
             t.get("category"), PENDING, store=t.get("store")) for t in data.get("pending", [])],
        {a: Capture(datetime.fromisoformat(c["captured_at"].replace("Z", "+00:00")), c.get("rows") or 0,
                    c.get("balance"))
         for a, c in data.get("pending_captured", {}).items()},
    )


UPDATE_SERVICE = ("cd ~/develai/ScratchPatch && git checkout main && git pull && cd budget && "
                  "docker compose up -d --build")
SERVICE = "budget"  # its Tailscale Service name: https://budget.<tailnet>.ts.net
_answered: dict[str, str] = {}  # address as typed in settings -> the address that answered


def tidy_url(typed: str) -> str:
    """What was typed, as a base address: https:// added when missing, any pasted path dropped."""
    text = (typed or "").strip()
    if not text:
        return ""
    parts = urllib.parse.urlsplit(text if "://" in text else "https://" + text)
    return f"{parts.scheme}://{parts.netloc}"


def candidates(typed: str) -> list[str]:
    """Addresses to try for what was typed, in order. The service only answers through Tailscale:
    as the Tailscale Service https://budget.<tailnet>.ts.net, or Tailscale Serve on the workstation's own
    name (https://<machine>.<tailnet>.ts.net, 443 or 8443). So a missing https://, a pasted path, the
    workstation's IP or short name, the service's own port, or an old address are all turned into those."""
    base = tidy_url(typed)
    if not base:
        return []
    host = urllib.parse.urlsplit(base).hostname or ""
    out = [base]
    names = [n for n in (tailscale.full_name(host), host) if n]
    tailnets = [n.split(".", 1)[1] for n in names if n.endswith(".ts.net") and n.count(".") >= 3]
    names[:0] = [f"{SERVICE}.{t}" for t in tailnets]  # the Tailscale Service first
    for name in dict.fromkeys(names):
        out += [f"https://{name}", f"https://{name}:8443"]
    return list(dict.fromkeys(out))


def why_address(typed: str, used: str) -> str:
    """One sentence on why the address that answers differs from the one typed (port, name)."""
    before, after = urllib.parse.urlsplit(tidy_url(typed)), urllib.parse.urlsplit(used)
    if after.scheme == "https" and before.port != after.port and after.port in (None, 8443):
        door = "the standard HTTPS port, 443, which addresses leave out" if after.port is None else "port 8443"
        old = before.port or (443 if before.scheme == "https" else 80)
        return f"The phone reaches the budget service through Tailscale Serve, on {door}; port {old} doesn't answer."
    if before.hostname != after.hostname and (after.hostname or "").startswith(SERVICE + "."):
        return f"The budget service is now the Tailscale Service “{SERVICE}”, with its own address."
    if before.hostname != after.hostname:
        return "Tailscale Serve's HTTPS certificate is only valid for the workstation's full .ts.net name."
    return ""


def service_url(typed: str, timeout: float = 5) -> str:
    """The first candidate address where the budget service's feed answers (remembered per typed address).
    Raises StepError saying what was tried, or what to run when the workstation has an older service."""
    if typed in _answered:
        return _answered[typed]
    tried, outdated = [], None
    for base in candidates(typed):
        try:
            data = get_json(f"{base}/api/transactions?since={date.today().isoformat()}", timeout=timeout)
        except HttpError as exc:
            if exc.status == 404:
                outdated = outdated or base
            tried.append(base)
            continue
        if isinstance(data, dict) and "accounts" in data:
            _answered[typed] = base
            return base
        tried.append(base)
    if not tried:
        raise StepError("Set the budget service address in this job's settings (https://….ts.net).")
    if outdated:
        raise StepError(f"{outdated} is an older budget service, without the transactions feed. Update it on the "
                        f"AI Workstation: {UPDATE_SERVICE}")
    why = tailscale.why_unreachable(tried[0])
    raise StepError(f"The budget service didn't answer at {', '.join(tried)}"
                    + (f": {why}." if why else ". Check `tailscale serve status` on the AI Workstation."))


def fetch(typed_url: str, since: date, timeout: float = 30) -> Feed:
    base = service_url(typed_url)
    url = f"{base}/api/transactions?" + urllib.parse.urlencode({"since": since.isoformat()})
    try:
        return parse_feed(get_json(url, timeout=timeout))
    except HttpError as exc:
        _answered.pop(typed_url, None)
        raise StepError(f"Couldn't get the bank transactions from the budget service: {exc}") from None


def merchant(description: str) -> str:
    """The leading part of a bank description, without dates and reference numbers:
    'WAL-MART #3608 02/14 PURCHASE MADISON OH' -> 'WAL-MART'."""
    head = re.split(r"\s\d\d/\d\d\s|\d{4,}|#| ID:| DES:", description)[0].strip(" -*")
    return head or description.split(" ")[0]


def money(c: int | None, sign: bool = False) -> str:
    if c is None:
        return ""
    text = f"${abs(c) / 100:,.2f}"
    return ("-" if c < 0 else "+" if sign and c > 0 else "") + text


def md(d: date) -> str:
    """5/7: month and day without leading zeros (portable, unlike strftime: see shared/dates.py)."""
    return f"{d.month}/{d.day}"


def mdy(d: date) -> str:
    """5/7/2026."""
    return f"{d.month}/{d.day}/{d.year}"


def add_months(d: date, n: int) -> date:
    """The first day of the month n months from d's month."""
    m = d.year * 12 + d.month - 1 + n
    return date(m // 12, m % 12 + 1, 1)


def month_end(d: date) -> date:
    """The last day of d's month."""
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def sheet_date(text: str) -> date | None:
    """A date as the sheet shows it: 11/3/2026, 11/3/26 or 2026-11-03; None if it isn't one."""
    text = str(text or "").strip()
    try:
        parts = text.split("/")
        if len(parts) == 3:
            m, d, y = (int(p) for p in parts)
            return date(y + 2000 if y < 100 else y, m, d)
        if "-" in text:
            return date.fromisoformat(text)
    except ValueError:
        return None
    return None


def cash_opening(txns: list[Txn]) -> Txn | None:
    """The Cash tab's first row (the cash on hand it starts from); else the earliest cash entry."""
    cash = [t for t in txns if t.account == CASH]
    return next((t for t in cash if t.opening), cash[0] if cash else None)


def before_opening(t: Txn, opening: Txn | None) -> bool:
    """A Cash tab row dated before the cash on hand it starts from (a receipt from before then): it counts as
    spending in its month, but not in cash on hand, which the opening row already gives."""
    return opening is not None and t.account == CASH and t is not opening and t.date < opening.date


def with_cash(feed: Feed, cash: list[Txn]) -> Feed:
    """The bank transactions plus the Cash tab's, in date order (the bank's own order kept within a day)."""
    return Feed(feed.balances, sorted(feed.txns + cash, key=lambda t: t.date), feed.pending, feed.captured)


MADE_ON = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?![\d/])")  # "ATM 11/04": the day it was made
MADE_ON_LIMIT = 10  # days: an earlier "date" in a description is something else


def made_on(t: Txn) -> date:
    """The day a bank transaction was made, from the date in its description ("ATM 11/04 ..."); its posting
    date when there's none, or when the one there is after the posting date or more than 10 days before it.
    The year is the posting date's, or the year before for one made 12/31 and posted 1/2."""
    m = MADE_ON.search(t.description or "")
    if not m:
        return t.date
    month, day = int(m.group(1)), int(m.group(2))
    for year in (t.date.year, t.date.year - 1):
        try:
            made = date(year, month, day)
        except ValueError:
            return t.date
        if made <= t.date:
            return made if (t.date - made).days <= MADE_ON_LIMIT else t.date
    return t.date


def is_atm(t: Txn) -> bool:
    """An ATM withdrawal or deposit in a bank export: it moves money between its account and Cash."""
    return t.category == ATM and t.source == BANK and t.account != CASH


def cash_side(t: Txn) -> Txn:
    """The Cash side of an ATM withdrawal (cash in) or deposit (cash out), dated the day it was made: Cash has
    no bank balance to keep in step with, and the bank side keeps its posting date."""
    return Txn(CASH, made_on(t), "ATM " + ("withdrawal" if t.amount < 0 else "deposit"), -t.amount, None, ATM)


def cash_withdrawal(txns: list[Txn], due: date, amount: int) -> Txn | None:
    """The ATM withdrawal that pays a cash bill: at least ``amount``, in the week up to its day (or 3 days after)."""
    return next((t for t in txns if t.category == ATM and -t.amount >= amount
                 and date.fromordinal(due.toordinal() - 7) <= t.date <= date.fromordinal(due.toordinal() + 3)), None)


MONTH_NAMES = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b", re.I)


def month_named(note: str, paid: date) -> date | None:
    """The month a note names ("October's"), on or before the month it was paid in; None if it names none."""
    m = MONTH_NAMES.search(note or "")
    if not m:
        return None
    month = "jan feb mar apr may jun jul aug sep oct nov dec".split().index(m.group(1).lower()) + 1
    return date(paid.year - (month > paid.month), month, 1)


def cash_payments(txns: list[Txn], name: str) -> dict[date, Txn]:
    """A cash bill's payments (Cash tab rows with Line `name` or `Back name`) by the month each one pays (its
    first day): the month its Note names ("October's"), else the month it's dated in. A second payment for a
    month already paid goes to the first unpaid month after it."""
    paid: dict[date, Txn] = {}
    for t in sorted((t for t in txns if t.account == CASH and t.amount < 0 and t.category in (name, f"Back {name}")),
                    key=lambda t: t.date):
        month = month_named(t.note, t.date) or t.date.replace(day=1)
        while month in paid:
            month = add_months(month, 1)
        paid[month] = t
    return paid


def week_start(d: date) -> date:
    """The Wednesday a budget week starts on (weeks run Wednesday to Tuesday: payday to the day before)."""
    return date.fromordinal(d.toordinal() - (d.weekday() - 2) % 7)


def wednesdays(month: date) -> list[date]:
    """The Wednesdays in d's month: the budget weeks that belong to it."""
    first = month.replace(day=1)
    day = date.fromordinal(first.toordinal() + (2 - first.weekday()) % 7)
    out = []
    while day.month == first.month:
        out.append(day)
        day = date.fromordinal(day.toordinal() + 7)
    return out


def due_date(year: int, month: int, day: int) -> date:
    """Day ``day`` of the month, or its last day when the month is shorter."""
    first = date(year, month, 1)
    return first.replace(day=min(day, month_end(first).day))
