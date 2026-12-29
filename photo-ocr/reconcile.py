"""Bank reconciliation (PRD.md, Later): match each receipt to its bank charge.

Bank transactions come only from the budget project's store (budget.db), read-only. Budget is where bank
exports are imported; more accounts or banks are added there, not here.

Budget also names each charge's store (transactions.store, from its stores.tsv) and keeps that list in its
stores table; photo-ocr applies the same list to each receipt's store name (store_of). When both sides have a
store, the same store is a full merchant match and different stores rule the charge out; otherwise the fuzzy
name score decides, as before.

Budget also says which charges never come with a receipt (Spotify, car insurance, transfers): its categories
table, receipt = 'never', for the category it gave each transaction. Those are never matched to a receipt and
not listed as missing one; a category budget doesn't list, or no category, counts as expecting a receipt.
"""
import difflib
import re
import sqlite3
from datetime import date, timedelta

from db import now
from parsing import norm_store

DAYS_BEFORE, DAYS_AFTER = 1, 5   # the bank date may be this far before / after the purchase date
STORES_KEY = "budget_stores"     # kv: budget's stores list, [(key, store)], copied on every sync


def store_key(text):
    """budget's rule: uppercased, letters and digits only ('Wal-Mart #3608' -> 'WALMART3608')."""
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def store_of(stores, text):
    """budget's rule: the store of the first row (by position) whose key is in the text's key, or None."""
    k = store_key(text)
    return next((store for key, store in stores if key and key in k), None) if k else None


def receipt_store(store, receipt, stores=None):
    """A receipt's store by budget's list, from its store name as approved, else as read."""
    stores = store.get(STORES_KEY, []) if stores is None else stores
    return store_of(stores, receipt["merchant"]) or store_of(stores, receipt.get("merchant_raw"))
PRINTED_DATE = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?![\d/])")  # "MEIJER STORE #309 12/11 PURCHASE"
SAME_STORE = 0.1  # merchant scores this close count as the same store: then the earlier charge goes first


def purchase_date(b):
    """The day a charge was made: the date its description prints ("... 12/11 PURCHASE ..."), when there is one
    within the 10 days before it posted; else the day it posted (which can be days later, and by different
    amounts for different purchases)."""
    posted = date.fromisoformat(b["date"])
    m = PRINTED_DATE.search(b["description"] or "")
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        for year in (posted.year, posted.year - 1):  # a 12/31 purchase that posted on 01/02
            try:
                d = date(year, month, day)
            except ValueError:
                break
            if posted - timedelta(days=10) <= d <= posted:
                return d
    return posted


def add_bank_rows(store, rows, account, origin):
    """Insert, keeping rows already stored (overlapping exports are fine) but taking their category and whether
    a receipt is expected afresh, as budget's rules may have changed. -> {rows, new}."""
    with store.tx():
        before = store.one("SELECT COUNT(*) AS n FROM bank_txns")["n"]
        for r in rows:
            store.x("INSERT INTO bank_txns (account, date, description, amount, balance, origin, category, receipt, "
                    "store) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (account, date, description, amount, "
                    "balance) DO UPDATE SET category = excluded.category, receipt = excluded.receipt, "
                    "store = excluded.store",
                    account, r["date"], r["description"], r["amount"], r["balance"], origin, r.get("category"),
                    r.get("receipt"), r.get("store"))
        new = store.one("SELECT COUNT(*) AS n FROM bank_txns")["n"] - before
    return {"rows": len(rows), "new": new}


def sync_budget(store, budget_db):
    """Copy transactions from budget.db (read-only), with their category and whether a receipt is expected.
    budget replaces its categories table whole on every categorize or upload: the busy timeout waits that out."""
    src = sqlite3.connect(f"file:{budget_db}?mode=ro", uri=True, timeout=30)
    try:
        tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        receipt_of = dict(src.execute("SELECT name, receipt FROM categories")) if "categories" in tables else {}
        stores = ([[k, s] for k, s in src.execute("SELECT key, store FROM stores ORDER BY position")]
                  if "stores" in tables else [])
        cols = {r[1] for r in src.execute("PRAGMA table_info(transactions)")}
        category = "category" if "category" in cols else "NULL"
        store_col = "store" if "store" in cols else "NULL"
        rows = [{"date": d, "description": desc, "amount": amt, "balance": bal, "account": acct, "category": cat,
                 "receipt": receipt_of.get(cat, "expected") if cat else None, "store": st}
                for acct, d, desc, amt, bal, cat, st in src.execute(
                    f"SELECT account, date, description, amount, balance, {category}, {store_col} FROM transactions")]
    finally:
        src.close()
    store.put(STORES_KEY, stores)
    total = {"rows": 0, "new": 0}
    for acct in sorted({r["account"] for r in rows}):
        res = add_bank_rows(store, [r for r in rows if r["account"] == acct], acct, "budget")
        total = {k: total[k] + res[k] for k in total}
    return total


def _merchant_score(merchant, description):
    """How well a receipt's store name fits a bank description (0..1)."""
    m, d = norm_store(merchant), norm_store(description)
    if not m or not d:
        return 0.0
    if m in d:
        return 1.0
    words = [w for w in re.findall(r"[a-z0-9]+", (merchant or "").lower()) if len(w) >= 4]
    if words and any(w in d for w in words):
        return 0.8
    return difflib.SequenceMatcher(None, m, d[: len(m) + 6]).ratio()


def candidates(store, receipt, bank_rows=None):
    """[(merchant score, purchase date, bank row)] a receipt could match: the same amount, a purchase date in
    range, a similar merchant, a charge that may have a receipt. Best store first, then earliest."""
    if receipt["total"] is None or not receipt["purchase_date"]:
        return []
    d = date.fromisoformat(receipt["purchase_date"])
    rows = bank_rows if bank_rows is not None else store.q(
        "SELECT * FROM bank_txns WHERE id NOT IN (SELECT bank_id FROM reconcile_matches)")
    shop = receipt_store(store, receipt)
    out = []
    for b in rows:
        if b["amount"] != -receipt["total"] or b.get("receipt") == "never" or b.get("no_receipt_at"):
            continue
        bd = purchase_date(b)
        if not d - timedelta(days=DAYS_BEFORE) <= bd <= d + timedelta(days=DAYS_AFTER):
            continue
        if shop and b.get("store"):  # both named by budget's list: the same store or not this charge
            if shop != b["store"]:
                continue
            ms = 1.0
        else:
            ms = _merchant_score(receipt["merchant"], b["description"])
        if ms >= 0.5:
            out.append((ms, bd, b))
    best = max((ms for ms, _, _ in out), default=0)
    return sorted(out, key=lambda c: (c[0] < best - SAME_STORE, c[1], c[2]["id"]))


def run(store):
    """Match approved receipts to charges in date order: the earliest receipt takes the earliest charge that fits
    it (of the best-fitting store), then the next, so two purchases of the same amount a few days apart pair the
    right way round. Matches made by hand stay; the automatic ones are worked out afresh each time, so a charge
    freed (a duplicate receipt deleted) is taken up. -> how many automatic matches are new."""
    before = {(m["receipt_id"], m["bank_id"]) for m in store.q(
        "SELECT receipt_id, bank_id FROM reconcile_matches WHERE method = 'auto'")}
    with store.tx():
        store.x("DELETE FROM reconcile_matches WHERE method = 'auto'")
        receipts = store.q("SELECT * FROM receipts WHERE status = 'approved' AND purchase_date IS NOT NULL AND "
                           "paid_cash_at IS NULL AND id NOT IN (SELECT receipt_id FROM reconcile_matches) "
                           "ORDER BY purchase_date, id")
        bank = store.q("SELECT * FROM bank_txns WHERE id NOT IN (SELECT bank_id FROM reconcile_matches)")
        used, n = set(), 0
        for r in receipts:
            fits = [b for _, _, b in candidates(store, r, bank) if b["id"] not in used]
            if not fits:
                continue
            bid = fits[0]["id"]
            store.x("INSERT INTO reconcile_matches (receipt_id, bank_id, method, at) VALUES (?, ?, 'auto', ?)",
                    r["id"], bid, now())
            used.add(bid)
            n += (r["id"], bid) not in before
    return n


def match(store, receipt_id, bank_id=None, unmatch=False):
    store.x("DELETE FROM reconcile_matches WHERE receipt_id = ?", receipt_id)
    if not unmatch:
        store.x("DELETE FROM reconcile_matches WHERE bank_id = ?", bank_id)
        store.x("INSERT INTO reconcile_matches (receipt_id, bank_id, method, at) VALUES (?, ?, 'manual', ?)",
                receipt_id, bank_id, now())


def report(store, since=None):
    """Receipts with no bank match, money-out charges with no receipt, and the matches."""
    since = since or (date.today() - timedelta(days=120)).isoformat()
    receipts = store.q("SELECT * FROM receipts WHERE status = 'approved' AND (purchase_date IS NULL OR purchase_date >= ?) "
                       "AND paid_cash_at IS NULL AND id NOT IN (SELECT receipt_id FROM reconcile_matches) "
                       "ORDER BY purchase_date DESC", since)
    bank = store.q("SELECT id, date, description, amount, account, category FROM bank_txns WHERE amount < 0 "
                   "AND date >= ? AND receipt IS NOT 'never' AND no_receipt_at IS NULL "
                   "AND id NOT IN (SELECT bank_id FROM reconcile_matches) ORDER BY date DESC", since)
    matched = store.q("SELECT receipt_id, bank_id, method FROM reconcile_matches ORDER BY at DESC")
    return receipts, bank, matched


def mark_no_receipt(store, bank_id, undo=False):
    """One charge marked by hand as having no receipt (a cash withdrawal, an online order), or the mark undone.
    Kept here, as a reconciliation decision about this charge; what kind of charge never has a receipt is
    budget's to say (its categories). -> {"id", "marked", "marked_before": how many charges with the same
    description were marked before (a hint that a budget rule would do it every month)}."""
    row = store.one("SELECT id, description FROM bank_txns WHERE id = ?", bank_id)
    if not row:
        raise KeyError(f"no bank charge {bank_id}")
    store.x("UPDATE bank_txns SET no_receipt_at = ? WHERE id = ?", None if undo else now(), bank_id)
    if not undo:
        store.x("DELETE FROM reconcile_matches WHERE bank_id = ?", bank_id)
    before = store.one("SELECT COUNT(*) AS n FROM bank_txns WHERE id != ? AND no_receipt_at IS NOT NULL AND "
                       "description = ?", bank_id, row["description"])["n"]
    return {"id": bank_id, "marked": not undo, "marked_before": before}


def marked_no_receipt(store, since=None):
    """Charges marked by hand as having no receipt, newest first."""
    since = since or (date.today() - timedelta(days=120)).isoformat()
    return store.q("SELECT id, date, description, amount, account, category, no_receipt_at FROM bank_txns "
                   "WHERE no_receipt_at IS NOT NULL AND date >= ? ORDER BY date DESC", since)


def mark_paid_cash(store, receipt_id, undo=False):
    """A receipt paid in cash: no bank charge will come, so it leaves reconciliation (any match it had is let
    go), and budget's Update budget puts it on the Cash tab (cash_receipts). Undo puts it back in reconciliation;
    a Cash tab row already written stays (budget's to remove)."""
    if not store.one("SELECT id FROM receipts WHERE id = ?", receipt_id):
        raise KeyError(f"no receipt {receipt_id}")
    with store.tx():
        store.x("UPDATE receipts SET paid_cash_at = ? WHERE id = ?", None if undo else now(), receipt_id)
        if not undo:
            store.x("DELETE FROM reconcile_matches WHERE receipt_id = ?", receipt_id)
    return {"id": receipt_id, "paid_cash": not undo}


def cash_receipts(store):
    """Every receipt marked Paid cash, for budget: [{id, purchase_date, merchant, total (cents)}], oldest first."""
    return store.q("SELECT id, purchase_date, merchant, total FROM receipts WHERE paid_cash_at IS NOT NULL "
                   "ORDER BY purchase_date, id")


def suggested_store_line(store, receipt_id, bank_id):
    """A receipt matched by hand whose store name doesn't map to the charge's store: the stores.tsv line that
    would ("WALMART SUPERCTR<TAB>Walmart"), for budget's file (budget owns it; photo-ocr only suggests). None
    when it maps already, the charge has no store, or the name has fewer than 3 letters or digits."""
    r = store.one("SELECT merchant, merchant_raw FROM receipts WHERE id = ?", receipt_id)
    b = store.one("SELECT store FROM bank_txns WHERE id = ?", bank_id)
    if not r or not b or not b["store"] or receipt_store(store, r) == b["store"]:
        return None
    name = (r["merchant_raw"] or r["merchant"] or "").strip().upper()
    name = re.sub(r"\s*#?\s*\d+\s*$", "", name).strip()  # a store number at the end varies between stores
    return f"{name}\t{b['store']}" if len(store_key(name)) >= 3 else None


def splits(store):
    """For budget's Update budget, which splits a charge by its receipt's items: every approved receipt matched
    to a bank charge, or marked Paid cash, with the total of its items on each budget Line (the Line of the
    product each item is linked to), in cents. Items not linked to a product with a Line, items marked not a
    product, and tax are left out (budget keeps them in the charge's own category), as is a Line totaling 0 or
    less. A discount line linked to a product counts against that product's Line. A receipt with no Line left is
    left out. "bank" is the matched charge as budget.db has it (absent for Paid cash)."""
    out = []
    rows = store.q("SELECT r.id, r.paid_cash_at, b.account, b.date, b.description, b.amount FROM receipts r "
                   "LEFT JOIN reconcile_matches m ON m.receipt_id = r.id LEFT JOIN bank_txns b ON b.id = m.bank_id "
                   "WHERE r.status = 'approved' AND (r.paid_cash_at IS NOT NULL OR b.id IS NOT NULL) ORDER BY r.id")
    for r in rows:
        lines = {x["line"]: x["cents"] for x in store.q(
            "SELECT p.budget_line AS line, SUM(i.line_total) AS cents FROM receipt_items i JOIN products p ON "
            "p.id = i.product_id WHERE i.receipt_id = ? AND i.match IS NOT 'skip' AND p.budget_line IS NOT NULL AND "
            "i.line_total IS NOT NULL GROUP BY p.budget_line ORDER BY p.budget_line", r["id"]) if x["cents"] > 0}
        if not lines:
            continue
        one = {"receipt_id": r["id"], "paid_cash": r["paid_cash_at"] is not None}
        if r["paid_cash_at"] is None:
            one["bank"] = {"account": r["account"], "date": r["date"], "description": r["description"],
                           "amount": r["amount"]}
        one["lines"] = lines
        out.append(one)
    return out
