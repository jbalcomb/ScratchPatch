"""Budget jobs: SnapShot and Exceptions parsing, the month reconcile, the balance timeline and ThisWeek.
No network or Google needed."""

import dataclasses
from datetime import date

import pytest

from taskdeck.core import StepError
from taskdeck.jobs import budget
from taskdeck.jobs.budget import cashbook, cashreceipts, data, exceptions, ledger, reconcile, savings, snapshot, thisweek, timeline

H = ["Account", "Periodicity", "Day of Period", "Monthly", "Weekly", "Annually", "Rounded"]
# The budget sheet's SnapShot tab as the Sheets API returns it: a totals row, Income section, Expense section.
SNAPSHOT = [
    ["Expense totals", "", "", "", "$1,156.97", "$289.24"],
    ["Bills total", "Bills", "", "", "$674.03", "$168.51"],
    ["Bills funding", "Daily → Bills", "Weekly", "Wed", "$1,200.00", "$300.00"],
    ["Income", *H],
    ["Instacart", "Daily", "Weekly", "Wed", "$2,000.00", "$500.00"], [],
    ["Expense", *H],
    ["Rent", "Cash", "Monthly", "1", "$450.00"],
    ["Phone Payment", "Bills", "Monthly", "7", "$71.15"],
    ["Car Payment", "Bills", "Monthly", "18", "$338.58"],
    ["Claude AI Subscription", "Bills", "Monthly", "17", "$106.75"],
    ["LinkedIn", "Daily", "Monthly", "8", "$44.19"],
    ["Amazon Prime", "Daily", "Annually", "4/15", "$12.37", "$3.09", "$148.38"],
    ["Groceries", "Daily", "Weekly", "-", "$240.00", "$60.00"],
    ["Motor Fuel", "Daily", "Weekly", "-", "$0.00", ""],
]
LINKEDIN_ROW = 11  # struck through: cancelled


def txn(day, account, description, amount, balance, category):
    return {"account": account, "date": day, "description": description, "amount": amount,
            "balance": balance, "category": category}


def feed(*txns, balances=None):
    accounts = balances or {}
    for t in txns:
        accounts[t["account"]] = {"balance": t["balance"], "as_of": t["date"]}
    return data.parse_feed({"accounts": accounts, "transactions": list(txns)})


@pytest.fixture(autouse=True)
def no_receipt_splits(monkeypatch):
    """photo-ocr has no receipts split by line, unless a test says otherwise (no network in tests)."""
    from taskdeck.jobs.budget import splits
    monkeypatch.setattr(splits, "get_json", lambda url, timeout: {"receipts": []})


@pytest.fixture
def items():
    return snapshot.parse(SNAPSHOT, struck={LINKEDIN_ROW})


def test_snapshot_sections_accounts_and_periods(items):
    by = {i.name: i for i in items}
    assert by["Instacart"] == snapshot.Item("Instacart", "income", "checking", "weekly", 2, 50000)
    assert by["Rent"] == snapshot.Item("Rent", "expense", "cash", "monthly", 1, 45000)
    assert by["Rent"].kind == "bill" and by["Phone Payment"].account == "bills"
    assert by["Amazon Prime"].kind == "annual" and by["Amazon Prime"].day == (4, 15) and by["Amazon Prime"].amount == 14838
    assert by["Groceries"].kind == "spending" and by["Groceries"].amount == 6000 and by["Groceries"].weekly
    assert by["Motor Fuel"].amount is None
    assert by["LinkedIn"].cancelled and not by["Car Payment"].cancelled
    assert by["Bills funding"] == snapshot.Item("Bills funding", "transfer", "bills", "weekly", 2, 30000,
                                                       source="checking")
    assert "Bills total" not in by and "Expense totals" not in by


def test_status_column_decides_cancelled():
    rows = [["Expense", "Status", *H], ["YMCA", "Cancelled", "Daily", "Monthly", "8", "$52.68"],
            ["Netflix", "Active", "Bills", "Monthly", "25", "$21.34"]]
    by = {i.name: i for i in snapshot.parse(rows, struck={2})}  # strikethrough is only for people now
    assert by["YMCA"].cancelled and not by["Netflix"].cancelled
    assert by["YMCA"].account == "checking" and by["Netflix"].amount == 2134


def test_snapshot_needs_an_expense_section():
    with pytest.raises(StepError, match="Expense"):
        snapshot.parse([["Rent", "Monthly"]])


def test_week_helpers():
    assert data.week_start(date(2026, 11, 10)) == date(2026, 11, 4)  # Tuesday -> that week's Wednesday
    assert data.week_start(date(2026, 11, 4)) == date(2026, 11, 4)
    assert [d.day for d in data.wednesdays(date(2026, 9, 1))] == [2, 9, 16, 23, 30]  # five Wednesdays


def test_exceptions_tab():
    rows = exceptions.parse([["Match", "Date", "Amount", "Status", "Note"], ["KLARNA", "", "", "Set aside", "?"],
                             ["ASHTABULA COUNTY", "10/8/2026", "$82.68", "Disputed", "claim 1"], ["X", "", "", "maybe", ""]])
    assert rows == [exceptions.Entry("KLARNA", "set aside", note="?"),
                    exceptions.Entry("ASHTABULA COUNTY", "disputed", date(2026, 10, 8), 8268, "claim 1")]


SEPT = feed(
    txn("2026-08-07", "bills", "VERIZON WIRELESS", -7115, 50000, "Phone Payment"),
    txn("2026-08-12", "checking", "NETFLIX.COM", -2134, 10000, "Netflix"),
    txn("2026-07-12", "checking", "NETFLIX.COM", -2134, 12134, "Netflix"),
    txn("2026-09-08", "bills", "VERIZON WIRELESS", -14831, 35169, "Phone Payment"),
    txn("2026-09-08", "checking", "GOOGLE *Linked", -4419, 5581, "LinkedIn"),
    txn("2026-09-09", "checking", "STRIPE DES:Instacart", 40000, 50000, "Instacart"),
    txn("2026-09-10", "checking", "GIANT EAGLE #4 09/10 PURCHASE", -5000, 45000, "Groceries"),
    txn("2026-09-12", "checking", "NETFLIX.COM", -2134, 42866, "Netflix"),
    txn("2026-09-13", "checking", "SQ *LEVY @ CLEVEL 09/13 PURCHASE", -1164, 41702, None),
    txn("2026-09-14", "checking", "Online Banking transfer to CHK 2389", -20000, 21702, "Transfer"),
    txn("2026-09-15", "checking", "BKOFAMERICA ATM 09/15 WITHDRWL", -10000, 11702, "Cash"),
    txn("2026-09-15", "checking", "KLARNA*KLARNA 09/15 PURCHASE", -580, 11122, "Buy now pay later"),
    txn("2026-09-16", "checking", "STRIPE DES:Instacart", 61000, 72122, "Instacart"),
    txn("2026-09-17", "bills", "ANTHROPIC* CLAUDE", -2135, 33034, "Claude AI Subscription"),
    txn("2026-09-17", "bills", "ANTHROPIC* CLAUDE", -10675, 22359, "Claude AI Subscription"),
    txn("2026-09-18", "bills", "EXETERFINA DES:LOAN PMNT", -33858, -11499, "Car Payment"),
    txn("2026-09-19", "bills", "Temporary Credit Adjustment on 09/19/26 Claim # 1", 33858, 22359, "Refunds"),
)
EXCEPTIONS = [exceptions.Entry("KLARNA", "set aside", note="look into later"),
              exceptions.Entry("EXETERFINA", "disputed", date(2026, 9, 18), 33858, "claim 1")]


def test_reconcile_month(items):
    report = reconcile.reconcile(items, SEPT, date(2026, 9, 1), EXCEPTIONS)
    bills = {l.name: l for l in report.section(reconcile.BILLS)}
    assert bills["Rent"].status == "late: not paid"  # September's rent: a debt now
    assert bills["Phone Payment"].status == "paid +$77.16 vs the budget"
    # The $106.75 charge is the budget line; the $21.35 one is listed as an extra.
    assert bills["Claude AI Subscription"].amount == -10675
    assert bills["Car Payment"].status == "disputed $338.58, temporary credit received 9/19"
    assert bills["LinkedIn"].status == "cancelled, but still charged"
    assert bills["Amazon Prime"].status == ("next due 4/15/2027 (the 4/15/2026 payment is from before the bank "
                                            "data starts, 7/12/2026)")

    # Weekly lines week by week: September has five Wednesdays.
    groceries = [l for l in report.section(reconcile.SPENDING) if l.name == "Groceries" or l.detail]
    assert groceries[0].status == "$50.00 of $300.00 (5 weeks × $60.00 target)"
    assert [l.name for l in groceries[1:6]] == ["week of 9/2", "week of 9/9", "week of 9/16", "week of 9/23",
                                                "week of 9/30"]
    assert groceries[2].status == "$50.00 of $60.00" and groceries[5].status == "not yet"
    income = report.section(reconcile.INCOME)
    assert income[0].status == "$1,010.00 of $2,500.00 (5 weeks × $500.00 baseline)"
    assert [l.status for l in income[1:4]] == ["$0.00 of $500.00", "$400.00 of $500.00", "$610.00 of $500.00 so far"]

    listed = {l.name: l.status for l in report.section(reconcile.NOT_LISTED)}
    assert listed["Netflix"].endswith("repeats: also in earlier months")
    assert listed["Claude AI Subscription"] == "1× extra charge, beyond the budget line"
    assert listed["Uncategorized: SQ *LEVY @ CLEVEL"] == "1× one-off"
    for gone in ("Transfer", "Cash", "Instacart", "Buy now pay later", "Refunds"):
        assert gone not in listed  # moves, income, set aside, or a dispute's credit
    assert [(l.name, l.status) for l in report.section(reconcile.SET_ASIDE)] == [
        ("KLARNA", "set aside: look into later")]
    assert report.section(reconcile.DISPUTED)[0].status == ("disputed $338.58, temporary credit received 9/19 "
                                                             "(claim 1)")
    assert reconcile.as_rows(report)[0] == ["Section", "Item", "Status", "Date", "Amount", "Budget"]


def test_bill_not_yet_due_vs_missing(items):
    f = feed(txn("2026-10-08", "bills", "VERIZON", -7115, 1000, "Phone Payment"),
             txn("2026-09-18", "bills", "EXETERFINA", -33858, 8115, "Car Payment"))
    early = {l.name: l.status for l in reconcile.reconcile(items, f, date(2026, 10, 1)).section(reconcile.BILLS)}
    assert early["Car Payment"] == "due 10/18"  # data only goes to 10/8
    assert early["LinkedIn"] == "cancelled"
    late = feed(txn("2026-10-22", "checking", "GIANT EAGLE", -100, 500, "Groceries"),
                txn("2026-09-18", "bills", "EXETERFINA", -33858, 8115, "Car Payment"))
    report = reconcile.reconcile(items, late, date(2026, 10, 1))
    assert [l.name for l in report.missing] == ["Car Payment"]


OCT = feed(
    txn("2026-09-25", "bills", "EXETERFINA", -33858, 20000, "Car Payment"),
    txn("2026-10-07", "bills", "VERIZON", -7115, 12885, "Phone Payment"),
    txn("2026-10-14", "checking", "STRIPE DES:Instacart", 40000, 40000, "Instacart"),
    txn("2026-10-15", "checking", "BKOFAMERICA ATM 10/15 WITHDRWL", -10000, 30000, "Cash"),
    txn("2026-10-16", "checking", "GIANT EAGLE", -1000, 29000, "Groceries"),
    balances={"savings": {"balance": 500, "as_of": "2026-10-16"}},
)


def test_timeline(items):
    items = [i for i in items if i.section != "transfer"]  # Bills funding has its own test
    tl = timeline.build(items, OCT)  # Friday 10/16 is the last day of bank data
    assert (tl.start, tl.through, tl.end) == (date(2026, 10, 1), date(2026, 10, 16), date(2026, 11, 30))
    actual = [r for r in tl.rows if r.kind == timeline.ACTUAL]
    # October's rent (cash, due 10/1) isn't in the Cash tab: not paid, so not on the timeline (it's a debt now).
    assert not any(r.category == "Rent" and r.date.month == 10 for r in tl.rows)
    assert tl.rows[0].category == "Phone Payment"
    assert tl.rows[0].balances == {"checking": 0, "bills": 12885, "savings": 500, "cash": 0}
    # The ATM withdrawal moves $100 from Daily into Cash.
    atm = [r for r in actual if r.category == "Cash"]
    assert [(r.account, r.amount) for r in atm] == [("checking", -10000), ("cash", 10000)]
    assert actual[-1].balances == {"checking": 29000, "bills": 12885, "savings": 500, "cash": 10000}

    coming = [(r.date, r.account, r.description, r.amount) for r in tl.rows if r.kind == timeline.PROJECTED]
    assert (date(2026, 10, 18), "bills", "Car Payment", -33858) in coming  # not paid yet in October
    assert not any(c[2] == "Phone Payment" and c[0].month == 10 for c in coming)  # already paid
    assert (date(2026, 11, 1), "cash", "Rent", -45000) in coming
    assert (date(2026, 10, 21), "checking", "Instacart (baseline)", 50000) in coming  # $500 every Wednesday
    assert (date(2026, 10, 17), "checking", "Groceries (rest of this week)", -5000) in coming  # $60 - $10 spent
    assert (date(2026, 10, 21), "checking", "Groceries (week)", -6000) in coming
    assert not any(c[2].startswith(("LinkedIn", "Amazon Prime", "Motor Fuel")) for c in coming)
    assert "Motor Fuel: no amount set" in " ".join(tl.notes)

    # Rent's money is kept in Bills: moved to Daily, withdrawn there (its ATM card), then paid in cash.
    assert sorted((c[1], c[3]) for c in coming if c[0] == date(2026, 11, 1)) == sorted([
        ("bills", -45000), ("checking", 45000), ("checking", -45000), ("cash", 45000), ("cash", -45000)])
    negative = tl.first_negative()
    assert set(negative) == {"bills"} and negative["bills"].date == date(2026, 10, 18)
    assert "move at least" in timeline.as_text(tl)
    rows = timeline.as_rows(tl)
    assert rows[0][-6:] == ["Daily", "Bills", "Save", "Cash", "Total", "Actual / Expected"]


def test_income_without_a_day_is_not_projected_as_spending():
    items = snapshot.parse([["Income", *H], ["Tips", "Daily", "Weekly", "-", "$400.00", "$100.00"], ["Expense", *H],
                            ["Rent", "Cash", "Monthly", "1", "$450.00"]])
    tl = timeline.build(items, OCT)
    assert not any(r.category == "Tips" for r in tl.rows) and "Tips: income with no Day of Period" in tl.notes[0]


def test_timeline_shows_bills_funding_every_wednesday(items):
    tl = timeline.build(items, OCT)  # bank data ends Friday 10/16; no transfer to Bills since Wednesday 10/14
    funding = [(r.date, r.account, r.amount) for r in tl.rows if r.description.startswith("Bills funding")]
    assert sorted(funding[:4]) == [(date(2026, 10, 17), "bills", 30000), (date(2026, 10, 17), "checking", -30000),
                                   (date(2026, 10, 21), "bills", 30000), (date(2026, 10, 21), "checking", -30000)]
    assert all(c == "Transfer" for c in [r.category for r in tl.rows if r.description.startswith("Bills funding")])
    # This week's transfer already in the bank data: not projected again.
    paid = feed(txn("2026-10-14", "checking", "Online Banking transfer to CHK 2389", -30000, 10000, "Transfer"),
                txn("2026-10-14", "bills", "Online Banking transfer from CHK 2392", 30000, 30000, "Transfer"),
                txn("2026-10-16", "checking", "GIANT EAGLE", -1000, 9000, "Groceries"))
    days = [r.date for r in timeline.build(items, paid).rows if r.description == "Bills funding (to Bills)"]
    assert days[0] == date(2026, 10, 21)
    # Data ending on a Tuesday: the next one is Wednesday's, not an extra one.
    tuesday = feed(txn("2026-10-20", "checking", "GIANT EAGLE", -1000, 9000, "Groceries"))
    days = [r.date for r in timeline.build(items, tuesday).rows if r.description == "Bills funding (to Bills)"]
    assert days[0] == date(2026, 10, 21) and days.count(date(2026, 10, 21)) == 1


def test_a_savings_line_moves_money_to_save_every_week():
    rows = [["Bills funding", "Daily → Bills", "Weekly", "Wed", "$1,200.00", "$300.00"],
            ["Savings", "Daily → Save", "Weekly", "Fri", "$400.00", "$100.00"],
            ["Income", *H], ["Instacart", "Daily", "Weekly", "Wed", "$2,400.00", "$600.00"],
            ["Expense", *H], ["Rent", "Cash", "Monthly", "1", "$450.00"]]
    items = snapshot.parse(rows)
    assert snapshot.Item("Savings", "transfer", "savings", "weekly", 4, 10000, source="checking") in items
    tl = timeline.build(items, OCT, end=date(2026, 10, 31))  # bank data ends Friday 10/16
    moves = [(r.date, r.account, r.amount) for r in tl.rows if r.description.startswith("Savings")]
    assert sorted(moves) == [(date(2026, 10, 17), "checking", -10000), (date(2026, 10, 17), "savings", 10000),
                     (date(2026, 10, 23), "checking", -10000), (date(2026, 10, 23), "savings", 10000),
                     (date(2026, 10, 30), "checking", -10000), (date(2026, 10, 30), "savings", 10000)]
    assert [r.description for r in tl.rows if r.account == "savings"][:1] == ["Savings (from Daily)"]
    # A transfer to Save typed on TimeLine while it's pending covers that week's.
    pending = [typed("2026-10-21", "checking", "TRANSFER TO ACCT #0235", -20000, "Transfer"),
               typed("2026-10-21", "savings", "TRANSFER FROM ACCT #2392", 20000, "Transfer")]
    tl = timeline.build(items, data.with_cash(OCT, pending), end=date(2026, 10, 31))
    assert [r.date for r in tl.rows if r.description == "Savings (to Save)"] == [date(2026, 10, 17), date(2026, 10, 30)]


def test_a_savings_line_can_wait_for_a_good_instacart_week():
    rows = [["Savings", "Daily → Save", "Weekly", "Wed", "$400.00", "$100.00", "", "", "When Instacart ≥ $700"],
            ["Income", *H], ["Instacart", "Daily", "Weekly", "Wed", "$2,400.00", "$600.00"],
            ["Expense", *H], ["Rent", "Cash", "Monthly", "1", "$450.00"]]
    items = snapshot.parse(rows)
    assert next(i for i in items if i.name == "Savings").when == ("Instacart", 70000)

    def moves(f, **kw):
        tl = timeline.build(items, f, end=date(2026, 10, 31), **kw)
        return [r.date for r in tl.rows if r.description == "Savings (to Save)"], tl

    def week(amount):  # bank data through Friday 10/16, this week's Instacart in on Wednesday 10/14
        return feed(txn("2026-10-14", "checking", "STRIPE DES:Instacart", amount, 80000, "Instacart"),
                    txn("2026-10-16", "checking", "GIANT EAGLE", -1000, 79000, "Groceries"))

    # A good week: this week's is expected; the weeks after, at the $600 baseline, have none.
    days, tl = moves(week(75000))
    assert days == [date(2026, 10, 17)]
    assert tl.held == ["Savings: not projected from the week of 10/21 on: it's made only in a week with Instacart "
                       "of $700.00 or more, and the baseline is $600.00."]
    # A short week: none this week either, and the tab says why.
    days, tl = moves(week(65000))
    assert days == [] and tl.held[0] == "Savings: Instacart $650.00 the week of 10/14, under $700.00, so no transfer that week."
    tw = thisweek.build(items, week(65000), date(2026, 10, 16))
    assert [tl.held[0]] in thisweek.as_rows(tw) and tl.held[0] in thisweek.as_text(tw)
    # A good deposit typed on TimeLine while it's pending counts for its week.
    pending = [typed("2026-10-21", "checking", "STRIPE DES:Instacart", 80000, "Instacart")]
    days, _ = moves(data.with_cash(week(65000), pending))
    assert days == [date(2026, 10, 21)]


def test_a_top_row_without_an_account_move_is_not_a_transfer():
    items = snapshot.parse([["Expense totals", "", "", "", "$1,156.97", "$289.24"],
                            ["Bills total", "Bills", "", "", "$674.03", "$168.51"],
                            ["Income", *H], ["Expense", *H], ["Rent", "Cash", "Monthly", "1", "$450.00"]])
    assert not any(i.section == "transfer" for i in items)


def test_thisweek_leaves_transfers_out_of_income_and_expenses(items):
    tw = thisweek.build(items, OCT, date(2026, 10, 20))
    assert tw.weeks[0].income == 50000 and tw.weeks[0].expenses == 6000  # the $300 to Bills moves balances only


def test_rent_withdrawn_early_is_not_expected_again(items):
    items = [i for i in items if i.section != "transfer"]
    f = feed(txn("2026-10-29", "bills", "BKOFAMERICA ATM 10/29 WITHDRWL", -45000, 10000, "Cash"))
    tl = timeline.build(items, f)
    nov1 = [(r.account, r.amount) for r in tl.rows if r.date == date(2026, 11, 1)]
    assert nov1 == [("cash", -45000)]  # withdrawn on 10/29 already: no second withdrawal
    assert not any(r.account == "cash" and r.balances["cash"] < 0 for r in tl.rows if r.date <= date(2026, 11, 30))
    report = reconcile.reconcile(items, feed(txn("2026-11-02", "checking", "X", -1, 1, None),
                                             txn("2026-10-29", "bills", "BKOFAMERICA ATM 10/29 WITHDRWL", -45000,
                                                 10000, "Cash")), date(2026, 11, 1))
    rent = next(l for l in report.section(reconcile.BILLS) if l.name == "Rent")
    assert rent.status == "due 11/1; ATM withdrawal from Bills 10/29"


CASH_TAB = [["Date", "Description", "Amount", "Line", "Note"],
            ["10/10/2026", "Cash on hand", "$80.00", "", "counted"],
            ["10/12/2026", "Tip", "$15.00", "", ""],
            ["10/13/2026", "Farm stand", "-$12.00", "Groceries", ""],
            ["10/14/2026", "", "", "", "a blank row"],
            ["10/20/2026", "Rent to landlord", "-$450.00", "Rent", "late"],
            ["11/1/2026", "Rent to landlord", "-$450.00", "Rent", ""]]


def test_cash_tab():
    cash = cashbook.parse(CASH_TAB)
    assert [(t.date, t.amount, t.category) for t in cash] == [
        (date(2026, 10, 10), 8000, None), (date(2026, 10, 12), 1500, None), (date(2026, 10, 13), -1200, "Groceries"),
        (date(2026, 10, 20), -45000, "Rent"), (date(2026, 11, 1), -45000, "Rent")]
    assert all(t.account == "cash" and t.balance is None for t in cash)


def test_cash_tab_feeds_the_reconcile_and_timeline(items):
    items = [i for i in items if i.section != "transfer"]
    f = data.with_cash(OCT, cashbook.parse(CASH_TAB))
    report = reconcile.reconcile(items, f, date(2026, 10, 1))
    rent = next(l for l in report.section(reconcile.BILLS) if l.name == "Rent")
    assert (rent.status, rent.date) == ("paid late, 10/20", date(2026, 10, 20))  # in cash
    groceries = next(l for l in report.section(reconcile.SPENDING) if l.name == "Groceries")
    assert groceries.amount == -2200  # $10 at Giant Eagle + $12 cash at the farm stand
    income = {l.name: l.amount for l in report.section(reconcile.INCOME)}
    assert income["Cash received (no Line)"] == 1500  # the tip; the first row is the cash on hand, not income

    tl = timeline.build(items, f)
    cash_rows = [(r.date, r.description, r.balances["cash"]) for r in tl.rows if r.account == "cash"]
    # $80 on hand, +$15 tip, -$12, +$100 from the ATM (10/15), -$450 rent paid 10/20 (after the bank data).
    assert cash_rows[:5] == [(date(2026, 10, 10), "Cash on hand", 8000), (date(2026, 10, 12), "Tip", 9500),
                             (date(2026, 10, 13), "Farm stand", 8300), (date(2026, 10, 15), "ATM withdrawal", 18300),
                             (date(2026, 10, 20), "Rent to landlord", -26700)]
    # November's rent is already in the Cash tab: no projected withdrawal or payment for it.
    assert not any(r.kind == timeline.PROJECTED and r.date == date(2026, 11, 1) for r in tl.rows)
    assert any(r.kind == timeline.ACTUAL and r.date == date(2026, 11, 1) and r.category == "Rent" for r in tl.rows)


RECONCILED = [["Date", "Description", "Amount", "Line", "Note"],
              ["11/4/2026", "Cash on hand", "2", "", ""],
              ["11/30/2026", "Cash reconciliation", "$23.75", "", ""],
              ["12/2/2026", "Bus fare", "-$3.00", "", ""],
              ["12/9/2026", "Cash reconciliation", "$47.00", "", "Wallet"]]


def test_cash_receipts_go_on_the_cash_tab_and_keep_the_reconciled_balance():
    receipts = [cashreceipts.Receipt(7, date(2026, 12, 5), "Giant Eagle", 847),
                cashreceipts.Receipt(8, date(2026, 12, 12), "Corner Store", 300),
                cashreceipts.Receipt(9, date(2026, 11, 20), "Farm stand", 500),
                cashreceipts.Receipt(10, date(2026, 12, 6), "Bakery", 200)]
    plan = cashreceipts.plan(RECONCILED, receipts, {7: "Groceries", 9: "Groceries"})
    assert plan.add == [["11/20/2026", "Farm stand", -5.0, "Groceries", "receipt #9 (photo-ocr)"],
                        ["12/5/2026", "Giant Eagle", -8.47, "Groceries", "receipt #7 (photo-ocr)"],
                        ["12/6/2026", "Bakery", -2.0, "", "receipt #10 (photo-ocr)"],
                        ["12/12/2026", "Corner Store", -3.0, "", "receipt #8 (photo-ocr)"]]
    # Before a reconciliation: the first one on or after the receipt's date grows by its amount.
    assert [(f.row, f.amount, f.note) for f in plan.fixes] == [
        (3, 2875, "was +$23.75; +$5.00 for receipt #9 Farm stand 11/20"),
        (5, 5747, "Wallet; was +$47.00; +$8.47 for receipt #7 Giant Eagle 12/5; +$2.00 for receipt #10 Bakery 12/6")]
    assert plan.lines[1] == "12/5 Giant Eagle -$8.47 (receipt #7): the 12/9 cash reconciliation becomes +$55.47"

    def on_hand(values):
        cash = cashbook.parse(values)
        return {d: sum(t.amount for t in cash if t.date <= d) for d in (date(2026, 11, 30), date(2026, 12, 9))}

    written = cashreceipts.apply(RECONCILED, plan)
    assert on_hand(written) == on_hand(RECONCILED) == {date(2026, 11, 30): 2575, date(2026, 12, 9): 6975}
    assert written[2][2] == 28.75 and written[4][4].startswith("Wallet; was +$47.00")
    # Once written, the same receipts change nothing, and a later one notes the reconciliation's first amount.
    assert not cashreceipts.plan(written, receipts, {}).changes
    later = cashreceipts.plan(written, receipts + [cashreceipts.Receipt(11, date(2026, 12, 1), "Diner", 1000)], {})
    assert [(f.amount, f.note) for f in later.fixes] == [
        (6747, written[4][4] + "; +$10.00 for receipt #11 Diner 12/1")]


def test_a_cash_receipt_from_before_the_cash_tab_starts_is_spending_not_cash_on_hand(items):
    receipts = [cashreceipts.Receipt(80, date(2026, 9, 18), "walmart", 2169),
                cashreceipts.Receipt(38, date(2026, 11, 15), "meijer", 780)]
    plan = cashreceipts.plan(RECONCILED, receipts, {80: "Groceries", 38: "Groceries"}, {80: "Walmart", 38: "Meijer"})
    assert [r[:2] for r in plan.add] == [["9/18/2026", "Walmart"], ["11/15/2026", "Meijer"]]
    assert plan.lines[0] == ("9/18 Walmart -$21.69 (receipt #80): before the Cash tab's start (11/4), so it counts "
                             "as spending, not in cash on hand")
    assert [(f.row, f.amount, f.note) for f in plan.fixes] == [(3, 3155, "was +$23.75; +$7.80 for receipt #38 Meijer 11/15")]

    tab = cashreceipts.apply(RECONCILED, plan)  # the receipts below the opening row, as written
    bank = feed(txn("2026-09-21", "checking", "BKOFAMERICA ATM 09/20 #000006424 DEPOSIT MENTOR", 20000, 30000, "Cash"),
                txn("2026-12-10", "checking", "GIANT EAGLE", -1000, 29000, "Groceries"))
    f = data.with_cash(bank, cashbook.parse(tab))
    tl = timeline.build([i for i in items if i.section != "transfer"], f, start=date(2026, 9, 1))
    cash = [(r.date, r.description, r.balances["cash"]) for r in tl.rows if r.account == "cash"]
    # Cash starts at the opening row's $2.00 on 11/4: not the 9/18 receipt, nor the 9/20 ATM deposit before it.
    assert cash[:3] == [(date(2026, 11, 4), "Cash on hand", 200), (date(2026, 11, 15), "Meijer", -580),
                        (date(2026, 11, 30), "Cash reconciliation", 2575)]
    assert any("9/18 Walmart -$21.69" in n for n in tl.notes)
    sept = reconcile.reconcile(items, f, date(2026, 9, 1))
    assert next(l for l in sept.section(reconcile.SPENDING) if l.name == "Groceries").amount == -2169


def test_a_cash_reconciliation_is_its_own_line_in_reconcile(items):
    f = data.with_cash(feed(txn("2026-12-01", "checking", "GIANT EAGLE", -1000, 50000, "Groceries")),
                       cashbook.parse(RECONCILED))
    report = reconcile.reconcile([i for i in items if i.section != "transfer"], f, date(2026, 12, 1))
    assert "Cash received (no Line)" not in {l.name for l in report.section(reconcile.INCOME)}
    line = next(l for l in report.section(reconcile.NOT_LISTED) if l.name == "Cash reconciliation")
    assert (line.status, line.amount) == ("cash on hand set to what was there (12/9): +$47.00", 4700)


def test_not_on_snapshot_names_each_store_once(items):
    rows = data.parse_feed({"accounts": {}, "transactions": [
        {"account": "checking", "date": "2026-12-03", "description": "WAL-MART #3608 12/03 PURCHASE MADISON OH",
         "amount": -1000, "balance": 1, "category": "Hardware", "store": "Walmart"},
        {"account": "checking", "date": "2026-12-07", "description": "WM SUPERCENTER 12/07 PURCHASE MADISON OH",
         "amount": -500, "balance": 2, "category": "Hardware", "store": "Walmart"},
        {"account": "checking", "date": "2026-12-08", "description": "ACE HARDWARE 12/08 PURCHASE",
         "amount": -300, "balance": 3, "category": "Hardware"}]})
    report = reconcile.reconcile(items, rows, date(2026, 12, 1))
    line = next(l for l in report.section(reconcile.NOT_LISTED) if l.name == "Hardware")
    assert line.status == "3× one-off (ACE HARDWARE, Walmart)"


def test_cash_starts_at_zero_without_cash_tab_entries(items):
    tl = timeline.build([i for i in items if i.section != "transfer"], OCT)
    assert [r.balances["cash"] for r in tl.rows if r.account == "cash"][0] == 10000  # just the ATM withdrawal


def test_a_yearly_bill_paid_this_year_shows_paid_until_it_is_due_again(items):
    def prime(f, month):
        return next(l for l in reconcile.reconcile(items, f, month).section(reconcile.BILLS) if l.name == "Amazon Prime")

    phone = txn("2027-01-02", "bills", "VERIZON", -7115, 2885, "Phone Payment")
    paid = feed(txn("2026-04-15", "bills", "Amazon Prime*AB12", -14838, 10000, "Amazon Prime"), phone)
    assert prime(paid, date(2026, 4, 1)).status == "paid"  # its own month
    line = prime(paid, date(2026, 12, 1))
    assert line.status == "paid 4/15/2026; next due 4/15/2027" and line.amount == -14838
    # Paid 10 days after its due date, in the next month (the PO Box): that year's, late, in both months.
    late = feed(txn("2026-04-25", "bills", "Amazon Prime*AB12", -14838, 10000, "Amazon Prime"), phone)
    assert prime(late, date(2026, 4, 1)).status == "paid, late"
    assert prime(late, date(2026, 12, 1)).status == "paid 4/25/2026, late; next due 4/15/2027"
    # Paid early, the month before: shown as paid for its due date, not as last year's.
    early = feed(txn("2026-03-20", "bills", "Amazon Prime*AB12", -14838, 10000, "Amazon Prime"), phone)
    assert prime(early, date(2026, 3, 1)).status == "paid 3/20/2026 for 4/15/2026"
    assert prime(early, date(2026, 4, 1)).status == "paid"
    # Not paid for last year's due date, with the bank data going back past it.
    unpaid = feed(txn("2026-01-05", "bills", "VERIZON", -7115, 10000, "Phone Payment"), phone)
    assert prime(unpaid, date(2026, 12, 1)).status == "not paid 4/15/2026; next due 4/15/2027"
    # An early payment isn't projected again on its due date.
    tl = timeline.build(items, feed(txn("2026-03-20", "bills", "Amazon Prime*AB12", -14838, 10000, "Amazon Prime")),
                        end=date(2026, 4, 30))
    assert not any(r.category == "Amazon Prime" for r in tl.rows if r.projected)


def test_thisweek_lists_yearly_bills_8_weeks_ahead(items):
    f = feed(txn("2026-02-25", "bills", "VERIZON", -7115, 10000, "Phone Payment"))
    tw = thisweek.build(items, f, date(2026, 2, 25))  # Amazon Prime $148.38 on 4/15: 7 weeks away
    assert [(u.item.name, u.due) for u in tw.upcoming] == [("Amazon Prime", date(2026, 4, 15))]
    text = thisweek.upcoming_text(tw.upcoming[0], tw.today)
    assert text == "Amazon Prime $148.38, due 4/15 (in 7 weeks): Daily will have it ($771.62 left after)"
    short = thisweek.Upcoming(tw.upcoming[0].item, date(2026, 4, 15), "bills", -4838)
    assert thisweek.upcoming_text(short, date(2026, 4, 10)).endswith(
        "(in 5 days): Bills will be $48.38 short: move it in before 4/15")
    assert [text] in thisweek.as_rows(tw) and "COMING UP" in thisweek.as_text(tw)
    # Beyond 8 weeks: not yet. Paid: not listed.
    assert thisweek.build(items, f, date(2026, 2, 11)).upcoming == []
    paid = feed(txn("2026-03-20", "checking", "Amazon Prime*AB12", -14838, 10000, "Amazon Prime"))
    assert thisweek.build(items, paid, date(2026, 3, 20)).upcoming == []


def test_timeline_includes_yearly_lines_on_their_day(items):
    f = feed(txn("2026-03-20", "checking", "GIANT EAGLE", -1000, 29000, "Groceries"))
    coming = [(r.date, r.description) for r in timeline.build(items, f).rows if r.kind == timeline.PROJECTED]
    assert (date(2026, 4, 15), "Amazon Prime") in coming


def test_thisweek(items):
    tw = thisweek.build(items, OCT, date(2026, 10, 20))  # a Tuesday: the week started Wednesday 10/14
    assert tw.start == date(2026, 10, 14)
    assert [r.date for r in tw.rows] == sorted(r.date for r in tw.rows)
    assert all(date(2026, 10, 14) <= r.date <= date(2026, 10, 20) for r in tw.rows)
    assert {r.description for r in tw.rows} >= {"STRIPE DES:Instacart", "Car Payment", "Groceries (rest of this week)"}
    assert [w.start for w in tw.weeks] == [date(2026, 10, 21), date(2026, 10, 28), date(2026, 11, 4)]
    assert tw.weeks[0].income == 50000 and tw.weeks[0].expenses == 6000  # Instacart, and the groceries week
    rows = thisweek.as_rows(tw)
    assert rows[0] == ["Week of Wednesday 10/14 to Tuesday 10/20"]
    assert ["Next 3 weeks"] in rows
    assert "NEXT 3 WEEKS" in thisweek.as_text(tw)


def test_merchant():
    assert data.merchant("WAL-MART #3608 02/14 PURCHASE MADISON OH") == "WAL-MART"
    assert data.merchant("VERIZON WIRELESS DES:PAYMENTS ID:0686") == "VERIZON WIRELESS"


def test_default_address_is_the_budget_service():
    assert budget.PLUGIN.resolve_settings({})["budget_url"] == "https://budget.tailc54221.ts.net"


def test_one_job_keeps_the_saved_settings():
    assert budget.PLUGINS[0] is budget.PLUGIN and budget.PLUGIN.id == "budget_reconcile"  # settings stay under it
    assert all(p.settings_id == "budget_reconcile" for p in budget.PLUGINS)
    problems = budget.PLUGIN.check_ready(budget.PLUGIN.resolve_settings({}))
    assert [p.message for p in problems] == ["Set “Google service account key (JSON)” in this job's settings."]


def test_one_run_updates_every_tab(monkeypatch, items):
    class Today(date):
        @classmethod
        def today(cls):
            return date(2026, 10, 20)

    monkeypatch.setattr(budget, "date", Today)
    monkeypatch.setattr(budget.sheets, "read_items", lambda settings: items)
    monkeypatch.setattr(budget.sheets, "read_exceptions", lambda settings: EXCEPTIONS)
    monkeypatch.setattr(budget.sheets, "read_cash_values", lambda settings: CASH_TAB)
    monkeypatch.setattr(budget.sheets, "read_timeline", lambda settings, names: [])
    monkeypatch.setattr(budget.sheets, "read_savings", lambda settings: savings.Plan())
    monkeypatch.setattr(budget.data, "fetch", lambda url, since: OCT)
    monkeypatch.setattr(cashreceipts, "fetch", lambda url: ([], None))  # no cash receipts
    report = budget.PLUGIN.run({}, settings={"budget_url": "https://x.ts.net"})
    assert report.ok, report.error
    tabs = report.result.payload["tabs"]
    assert list(tabs) == ["timeline_tab", "projected_tab", "thisweek_tab", "reconcile_tab", "savings_tab"]
    rec = tabs["reconcile_tab"]
    assert rec[0] == ["Month", "Section", "Item", "Status", "Date", "Amount", "Budget"]
    assert [m for m in dict.fromkeys(r[0] for r in rec[1:])] == ["2026-10", "2026-09", "2026-08", "2026-07"]
    assert "ThisWeek" not in report.result.text and "AGAINST SNAPSHOT" in report.result.text

    written = []
    monkeypatch.setattr(budget.sheets, "write_tab", lambda settings, tab, note, rows: written.append((tab, note)) or tab)
    monkeypatch.setattr(budget.sheets, "write_columns",
                        lambda settings, tab, columns, note, rows: written.append((tab, columns)) or tab)
    assert budget.PLUGIN.try_commit(report.result.payload, budget.PLUGIN.resolve_settings({}))[0]
    assert [(tab, note is not None) for tab, note in written] == [
        ("TimeLine", False), ("Projected", False), ("ThisWeek", True), ("Reconcile (auto)", True), ("Savings", True)]
    assert written[-1][1] == "A:J"  # the typed columns are left alone

    # TimeLine changed after the preview (a row typed there since): nothing is written.
    written.clear()
    monkeypatch.setattr(budget.sheets, "read_timeline",
                        lambda settings, names: [typed("2026-10-20", "checking", "GAS", -2000)])
    ok, message = budget.PLUGIN.try_commit(report.result.payload, budget.PLUGIN.resolve_settings({}))[:2]
    assert not ok and "TimeLine has changed" in message and written == []


def test_paid_cash_receipts_are_written_to_the_cash_tab_first(monkeypatch, items):
    class Today(date):
        @classmethod
        def today(cls):
            return date(2026, 10, 20)

    tab = [r[:] for r in CASH_TAB] + [["10/16/2026", "Cash reconciliation", "$5.00", "", ""]]
    monkeypatch.setattr(budget, "date", Today)
    monkeypatch.setattr(budget.sheets, "read_items", lambda settings: items)
    monkeypatch.setattr(budget.sheets, "read_exceptions", lambda settings: [])
    monkeypatch.setattr(budget.sheets, "read_cash_values", lambda settings: tab)
    monkeypatch.setattr(budget.sheets, "read_timeline", lambda settings, names: [])
    monkeypatch.setattr(budget.sheets, "read_savings", lambda settings: savings.Plan())
    monkeypatch.setattr(budget.data, "fetch", lambda url, since: OCT)
    monkeypatch.setattr(budget.data, "service_url", lambda typed, timeout=5: typed)
    asked = []
    monkeypatch.setattr(cashreceipts, "get_json", lambda url, timeout: asked.append(url) or (
        {"receipts": [{"id": 4, "purchase_date": "2026-10-14", "merchant": "Giant Eagle", "total": 650}]}
        if "photo" in url else {"categories": ["Groceries"]}))
    settings = {"budget_url": "https://budget.x.ts.net", "photo_ocr_url": "https://photo.x.ts.net:8444"}
    report = budget.PLUGIN.run({}, settings=settings)
    assert report.ok, report.error
    assert asked == ["https://photo.x.ts.net:8444/api/reconcile/cash",
                     "https://budget.x.ts.net/api/categorize?d=Giant+Eagle&account=cash"]
    assert report.result.text.startswith("CASH RECEIPTS TO ADD TO THE CASH TAB\n10/14 Giant Eagle -$6.50 (receipt #4): "
                                         "the 10/16 cash reconciliation becomes +$11.50")
    groceries = [r for r in report.result.payload["tabs"]["timeline_tab"] if "Giant Eagle" in r and "Cash" in r]
    assert groceries  # TimeLine already counts it

    class Sheet:  # the Cash tab, written cell by cell
        def __init__(self):
            self.writes, self.fail = [], 1

        def write_rows(self, rng, rows):
            if self.fail:  # one dropped connection: tried again
                self.fail -= 1
                raise budget.sheets.GoogleError("Google Sheets: 503")
            self.writes.append((rng, rows))

    sheet = Sheet()
    monkeypatch.setattr(budget.sheets, "client", lambda settings: sheet)
    monkeypatch.setattr(budget.sheets.time, "sleep", lambda s: None)
    monkeypatch.setattr(budget.sheets, "write_tab", lambda settings, tab, note, rows: tab)
    monkeypatch.setattr(budget.sheets, "write_columns", lambda settings, tab, columns, note, rows: tab)
    ok, message = budget.PLUGIN.try_commit(report.result.payload, settings)[:2]
    assert ok and message.startswith("Added to the “Cash” tab: 1 cash receipt, 1 cash reconciliation adjusted;")
    assert sheet.writes == [("'Cash'!C8", [[11.5]]),
                            ("'Cash'!E8", [["was +$5.00; +$6.50 for receipt #4 Giant Eagle 10/14"]]),
                            ("'Cash'!A9:E9", [["10/14/2026", "Giant Eagle", -6.5, "Groceries",
                                               "receipt #4 (photo-ocr)"]])]

    # The Cash tab changed after the preview: nothing is written.
    sheet.writes.clear()
    tab.append(["10/19/2026", "Tip", "$2.00", "", ""])
    ok, message = budget.PLUGIN.try_commit(report.result.payload, settings)[:2]
    assert not ok and "Cash tab has changed" in message and sheet.writes == []


def test_candidates_turn_what_was_typed_into_the_serve_address(monkeypatch):
    monkeypatch.setattr(data.tailscale, "full_name",
                        lambda host, timeout=2: "ai-workstation.tail1234.ts.net" if host in ("100.83.88.59", "ai-workstation")
                        else host if host.endswith(".ts.net") else None)
    assert data.candidates("http://100.83.88.59:8092/upload") == [
        "http://100.83.88.59:8092", "https://budget.tail1234.ts.net", "https://budget.tail1234.ts.net:8443",
        "https://ai-workstation.tail1234.ts.net", "https://ai-workstation.tail1234.ts.net:8443",
        "https://100.83.88.59", "https://100.83.88.59:8443"]
    # An old Serve address on the workstation's own name also finds the Tailscale Service.
    assert data.candidates("ai-workstation.tail1234.ts.net/")[:3] == [
        "https://ai-workstation.tail1234.ts.net", "https://budget.tail1234.ts.net", "https://budget.tail1234.ts.net:8443"]
    assert data.candidates("ai-workstation")[1] == "https://budget.tail1234.ts.net"
    assert data.candidates("https://budget.tail1234.ts.net")[:2] == [
        "https://budget.tail1234.ts.net", "https://budget.tail1234.ts.net:8443"]
    assert data.candidates("") == []


def answering(monkeypatch, answers):
    """get_json that answers per base address: a dict, or an HTTP status to fail with."""
    from taskdeck.shared.http import HttpError

    def get_json(url, timeout=30):
        base = url.split("/api/")[0]
        answer = answers.get(base, None)
        if isinstance(answer, dict):
            return answer
        raise HttpError(f"HTTP {answer}" if answer else f"Can't reach {base}", answer)
    monkeypatch.setattr(data, "get_json", get_json)
    monkeypatch.setattr(data, "candidates", lambda typed: ["http://ip:8092", "https://ws.ts.net", "https://ws.ts.net:8443"])
    monkeypatch.setattr(data.tailscale, "why_unreachable", lambda url: "")
    monkeypatch.setattr(budget.sheets, "read_items", lambda settings: snapshot.parse(SNAPSHOT, struck={LINKEDIN_ROW}))
    monkeypatch.setattr(budget.sheets, "read_exceptions", lambda settings: EXCEPTIONS)
    monkeypatch.setattr(budget.sheets, "read_cash", lambda settings: cashbook.parse(CASH_TAB))
    data._answered.clear()


FEED = {"accounts": {"bills": {"balance": 642, "as_of": "2026-10-19"}}, "transactions": []}


def test_service_url_uses_the_address_that_answers_and_says_so(monkeypatch):
    answering(monkeypatch, {"https://ws.ts.net:8443": FEED})
    assert data.service_url("http://ip:8092") == "https://ws.ts.net:8443"
    note, service, sheet, excepted, cash = budget.PLUGIN.check_ready_online({"budget_url": "http://ip:8092"})
    assert not note.blocking and note.settings == {"budget_url": "https://ws.ts.net:8443"}
    assert note.message.startswith("Budget service address updated to https://ws.ts.net:8443")
    assert service.ok and service.message == ("Budget service at https://ws.ts.net:8443: 1 accounts, bank data "
                                              "through 10/19/2026.")
    assert sheet.ok and sheet.message == "Budget sheet: the SnapShot tab lists 1 income and 8 expense lines (1 cancelled)."  # Bills funding isn't one
    assert excepted.ok and excepted.message == "Exceptions tab: 2 charges set aside or disputed."
    assert cash.ok and cash.message == "Cash tab: 5 entries."
    assert all(p.ok for p in budget.PLUGIN.check_ready_online({"budget_url": "https://ws.ts.net:8443"}))  # already right


def test_saving_tidies_the_address():
    tidy = budget.PLUGIN.clean_settings
    assert tidy({"budget_url": " ai.tail1.ts.net/api/transactions?since=x "})["budget_url"] == "https://ai.tail1.ts.net"
    assert tidy({"budget_url": "https://ai.tail1.ts.net:8443/"})["budget_url"] == "https://ai.tail1.ts.net:8443"
    assert tidy({"budget_url": ""})["budget_url"] == ""


def test_service_url_explains_an_older_service_or_no_answer(monkeypatch):
    answering(monkeypatch, {"https://ws.ts.net": 404})
    with pytest.raises(StepError, match="older budget service.*docker compose up -d --build"):
        data.service_url("http://ip:8092")
    answering(monkeypatch, {})
    problem, sheet, excepted, cash = budget.PLUGIN.check_ready_online({"budget_url": "http://ip:8092"})
    assert problem.blocking and "http://ip:8092, https://ws.ts.net" in problem.message
    assert sheet.ok and excepted.ok and cash.ok  # the sheet is checked (and reported) even when the service isn't there


def test_settings_test_reports_both_halves_and_applies_fixes(monkeypatch):
    from taskdeck.core import check_settings

    answering(monkeypatch, {"https://ws.ts.net": FEED})

    def no_sheet(settings):
        raise StepError("Google Sheets refused access. Share the sheet with x@y.iam.gserviceaccount.com as Editor.")
    monkeypatch.setattr(budget.sheets, "read_items", no_sheet)
    monkeypatch.setattr(budget.sheets, "setup_problems", lambda settings: [])
    result = check_settings(budget.PLUGIN, {"budget_url": "100.83.88.59:8092/upload", "service_account_json": "{}"})
    assert result.fixes == {"budget_url": "https://ws.ts.net"} and result.settings["budget_url"] == "https://ws.ts.net"
    assert result.passed == ["Budget service at https://ws.ts.net: 1 accounts, bank data through 10/19/2026."]
    assert not result.ok and "Share the sheet" in result.problems[-1].message


def test_reverse_lookup_asks_tailscale_dns(monkeypatch):
    import socket
    import threading

    from taskdeck.shared import tailscale

    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0))

    def answer():
        query, client = server.recvfrom(1500)
        name = b"".join(bytes([len(p)]) + p for p in b"ai-workstation.tail1234.ts.net.".split(b".")[:-1]) + b"\x00"
        # Same id, response flags, 1 question, 1 answer; the answer's name points back at the question (0xC00C).
        reply = (query[:2] + b"\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00" + query[12:]
                 + b"\xc0\x0c\x00\x0c\x00\x01\x00\x00\x02\x58" + len(name).to_bytes(2, "big") + name)
        server.sendto(reply, client)

    threading.Thread(target=answer, daemon=True).start()
    monkeypatch.setattr(tailscale, "QUAD100", server.getsockname())
    try:
        assert tailscale.full_name("100.83.88.59") == "ai-workstation.tail1234.ts.net"
    finally:
        server.close()
    assert tailscale.full_name("192.168.1.50") is None
    assert tailscale.full_name("ai-workstation.tail1234.ts.net") == "ai-workstation.tail1234.ts.net"


def test_why_the_address_changed():
    assert "443, which addresses leave out" in data.why_address("http://100.83.88.59:8092", "https://ws.ts.net")
    assert "port 8092 doesn't answer" in data.why_address("https://ws.ts.net:8092", "https://ws.ts.net")
    assert data.why_address("https://ws.ts.net", "https://ws.ts.net:8443").endswith("port 8443; port 443 doesn't answer.")
    assert "certificate" in data.why_address("https://ai-workstation", "https://ai-workstation.tail1.ts.net")
    assert "Tailscale Service" in data.why_address("https://ai-workstation.tail1.ts.net", "https://budget.tail1.ts.net")


# ---- TimeLine: the bank, the Cash tab and rows typed on TimeLine, merged -----------------------------------

TL_HEADER = ["Date", "Account", "Description", "Category", "Amount", "Daily", "Bills", "Save", "Cash", "Total"]


def test_timeline_tab_rows():
    rows = ledger.parse([TL_HEADER,
                         ["11/6/2026", "Bills", "Google Play Pass", "", "-5.51", "188.06", "442.47", "0.2", "2", "632.73"],
                         ["11/4/2026", "Daily", "Pizza", "Dining Out", "-$12.00"],
                         ["11/4/2026", "Nowhere", "Bad account", "", "-1"], ["", "Daily", "No date", "", "-1"]],
                        {"Google Play Pass", "Dining Out"})
    assert [(t.date, t.account, t.amount, t.category, t.source) for t in rows] == [
        (date(2026, 11, 6), "bills", -551, "Google Play Pass", "timeline"),  # its Description is a SnapShot line
        (date(2026, 11, 4), "checking", -1200, "Dining Out", "timeline")]


def bank(day, account, description, amount, balance, category=None):
    return data.Txn(account, date.fromisoformat(day), description, amount, balance, category)


def typed(day, account, description, amount, category=None):
    return data.Txn(account, date.fromisoformat(day), description, amount, None, category, data.TIMELINE)


def cash_entry(day, description, amount, category=None):
    return data.Txn("cash", date.fromisoformat(day), description, amount, None, category, data.CASH_TAB)


def test_timeline_header_lost_or_changed_stops_the_job():
    with pytest.raises(StepError, match="header row is missing"):
        ledger.parse([["11/6/2026", "Bills", "Google Play Pass", "", "-5.51"]])
    with pytest.raises(StepError, match="changed.*missing: Category"):
        ledger.parse([["Date", "Account", "Description", "Type", "Amount"], ["11/6/2026", "Bills", "X", "", "-1"]])
    assert ledger.parse([]) == [] and ledger.parse([[], [""]]) == []  # an empty tab: the first run


def test_merge_keeps_only_what_the_bank_and_cash_tab_dont_have():
    exported = [bank("2026-11-06", "bills", "GOOGLE *Play P 11/04 PURCHASE", -551, 44196, "Google Play Pass"),
                bank("2026-11-04", "checking", "BKOFAMERICA ATM 11/04 WITHDRWL", -45000, 10000, "Cash")]
    cash = [cash_entry("2026-11-04", "Cash On-Hand", 200), cash_entry("2026-11-04", "From Daily, To Cash", 45000),
            cash_entry("2026-11-04", "Landlord - Rent", -45000, "Back Rent")]
    rows = [typed("2026-11-04", "bills", "Google Play Pass", -551),          # pending, posted on 11/6: replaced
            typed("2026-11-07", "bills", "Netflix", -2134),                  # still pending: kept
            typed("2026-11-04", "cash", "Rent", -45000),                     # the Cash tab has it: replaced
            typed("2026-11-02", "checking", "ATM for rent", -45000),         # typed before it posted 11/4: replaced
            typed("2026-07-30", "checking", "Old row", -100)]                # before the window: scrolled off
    kept = ledger.merge(exported, cash, rows, date(2026, 8, 1))
    # The Cash tab's +$450 is the cash side of the ATM withdrawal: covered. The other two stay.
    assert [(t.description, t.source) for t in kept] == [
        ("Cash On-Hand", "cash tab"), ("Landlord - Rent", "cash tab"), ("Netflix", "timeline")]


def test_merge_matches_the_earliest_typed_row_and_needs_the_bank_on_or_after_it():
    exported = [bank("2026-11-06", "checking", "SUNOCO 11/05", -4000, 100)]
    rows = [typed("2026-11-05", "checking", "Gas", -4000), typed("2026-11-07", "checking", "Gas again", -4000)]
    kept = ledger.merge(exported, [], rows, date(2026, 8, 1))
    assert [t.description for t in kept] == ["Gas again"]  # the bank's 11/6 can't be a purchase made on 11/7


def test_last_runs_rows_are_replaced_by_the_same_transactions():
    exported = [bank("2026-11-02", "bills", "VERIZON", -15128, 14798, "Phone Payment"),
                bank("2026-10-28", "checking", "BKOFAMERICA ATM", -10000, 5000, "Cash")]
    cash = [cash_entry("2026-11-04", "Cash On-Hand", 200)]
    previous = [typed("2026-11-02", "bills", "VERIZON", -15128), typed("2026-10-28", "cash", "ATM withdrawal", 10000),
                typed("2026-11-04", "cash", "Cash On-Hand", 200)]
    assert ledger.merge(exported, cash, previous, date(2026, 8, 1)) == cash  # nothing typed is left over


def test_pending_rows_carry_on_top_of_the_bank_balance(items):
    items = [i for i in items if i.section != "transfer"]
    f = data.with_cash(OCT, [typed("2026-10-15", "checking", "Pizza", -1200, "Dining Out")])
    tl = timeline.build(items, f)
    daily = [(r.date, r.description, r.balances["checking"]) for r in tl.rows
             if r.account == "checking" and r.kind == timeline.ACTUAL]
    # The bank says $290 after Giant Eagle on 10/16; with the pending $12 pizza (10/15) it's $278.
    assert daily[-1] == (date(2026, 10, 16), "GIANT EAGLE", 27800)
    assert (date(2026, 10, 15), "Pizza", 28800) in daily


def test_timeline_and_projected_tabs(items):
    tl = timeline.build([i for i in items if i.section != "transfer"], OCT, start=date(2026, 8, 1))
    tab = timeline.timeline_rows(tl)
    assert tab[0] == TL_HEADER
    dates = [r[0] for r in tab[1:]]
    assert dates[0] == "10/16/2026" and dates[-1] == "9/25/2026"  # newest first, history from 8/1 on
    projected = timeline.projected_rows(tl)
    assert projected[0] == TL_HEADER + ["Actual / Expected"]
    assert projected[1][-1] == "Expected" and projected[-1][-1] == "Actual"
    assert projected[1][0].startswith("11/")  # the furthest projection, at the top
    assert len(projected) - 1 == len(tl.rows) and len(tab) - 1 == sum(r.kind == timeline.ACTUAL for r in tl.rows)
    # Total is a formula on its own row (header in row 1), so a row copied by hand carries it along.
    assert tab[1][9] == "=SUM(F2:I2)" and tab[-1][9] == f"=SUM(F{len(tab)}:I{len(tab)})"
    assert projected[3][9] == "=SUM(F4:I4)"


def test_made_on_reads_the_date_in_the_description():
    made = lambda day, description: data.made_on(bank(day, "checking", description, -45000, 0, "Cash"))
    assert made("2026-11-05", "BKOFAMERICA ATM 11/04 #000008465 WITHDRWL MENTOR OH") == date(2026, 11, 4)
    assert made("2027-01-02", "BKOFAMERICA ATM 12/31 #000001 WITHDRWL") == date(2026, 12, 31)  # the year before
    assert made("2026-11-05", "Online Banking transfer Confirmation# 4678681553") == date(2026, 11, 5)  # no date
    assert made("2026-11-05", "ATM 11/09 WITHDRWL") == date(2026, 11, 5)   # after it posted: not the day it was made
    assert made("2026-11-05", "ATM 10/20 WITHDRWL") == date(2026, 11, 5)   # more than 10 days before
    assert made("2026-11-05", "ATM 13/45 WITHDRWL") == date(2026, 11, 5)   # not a date


def test_atm_cash_arrives_the_day_it_was_withdrawn(items):
    """Rent paid in cash on 11/4 with money withdrawn on 11/4 that posted 11/5: Cash never dips below zero."""
    exported = [bank("2026-11-05", "checking", "BKOFAMERICA ATM 11/04 #000008465 WITHDRWL", -45000, 18806, "Cash")]
    cash = [cash_entry("2026-11-04", "Cash On-Hand", 200),
            cash_entry("2026-11-04", "Landlord - Rent", -45000, "Back Rent"),
            cash_entry("2026-11-04", "From Bills, To Cash", 45000, "Transfer")]
    kept = ledger.merge(exported, cash, [], date(2026, 8, 1))
    assert [t.description for t in kept] == ["Cash On-Hand", "Landlord - Rent"]  # the ATM covers the +$450
    f = data.with_cash(data.Feed({"checking": (18806, date(2026, 11, 5))}, exported), kept)
    tl = timeline.build([i for i in items if i.section != "transfer"], f, start=date(2026, 11, 1))
    on_hand = [(r.date, r.description, r.balances["cash"]) for r in tl.rows
               if r.account == "cash" and r.kind == timeline.ACTUAL]
    assert on_hand == [(date(2026, 11, 4), "ATM withdrawal", 45000), (date(2026, 11, 4), "Cash On-Hand", 45200),
                       (date(2026, 11, 4), "Landlord - Rent", 200)]
    # The Daily side keeps its posting date and the bank's balance.
    daily = [(r.date, r.balances["checking"]) for r in tl.rows if r.account == "checking" and r.kind == timeline.ACTUAL]
    assert daily == [(date(2026, 11, 5), 18806)]


# ---------- Upload bank exports ----------

def test_upload_checks_first_then_stores_and_offers_update_budget(tmp_path, monkeypatch):
    from taskdeck.jobs.budget import upload
    sent = []

    def post_json(url, body, timeout):
        sent.append((url, body))
        r = [{"name": f["name"], "account": f["account"] or "bills", "status": "ok",
              "message": f"2 rows for {f['account'] or 'bills'}: its running balance fits bills"} for f in body["files"]]
        if not body["dry_run"]:
            for x in r:
                x.update(status="stored", rows=2, new=2)
        return {"ok": True, "results": r}

    monkeypatch.setattr(upload, "post_json", post_json)
    monkeypatch.setattr(upload.data, "service_url", lambda typed: typed.rstrip("/"))
    (tmp_path / "stmt.csv").write_bytes(b"made-up export")
    (tmp_path / "stmt 2.csv").write_bytes(b"another")
    plugin = upload.UploadExports()
    settings = {"budget_url": "https://budget.example/"}
    report = plugin.run({"daily": str(tmp_path / "stmt.csv"), "more": str(tmp_path / "stmt 2.csv")}, settings=settings)
    assert report.ok, report.error
    assert sent[0][0] == "https://budget.example/api/upload" and sent[0][1]["dry_run"] is True
    assert [(f["name"], f["account"]) for f in sent[0][1]["files"]] == [("stmt.csv", "checking"), ("stmt 2.csv", None)]
    assert report.result.table[1] == ("stmt 2.csv", "2 rows for Bills: its running balance fits Bills")
    assert plugin.commit(report.result.payload, settings) == "Stored Daily: 2 new transactions; Bills: 2 new transactions."
    assert sent[1][1]["dry_run"] is False
    assert plugin.after_commit_job == budget.PLUGIN.id and plugin.settings_id == budget.PLUGIN.id


def test_upload_refused_batch_offers_no_upload(tmp_path, monkeypatch):
    from taskdeck.jobs.budget import upload
    answer = {"ok": False, "results": [
        {"name": "stmt.csv", "account": None, "status": "error", "message": "which account? its running balance fits "
         "no account. Days missing between downloads? Pick its account and skip the balance check"}]}
    monkeypatch.setattr(upload, "post_json", lambda url, body, timeout: answer)
    monkeypatch.setattr(upload.data, "service_url", lambda typed: typed)
    (tmp_path / "stmt.csv").write_bytes(b"x")
    report = upload.UploadExports().run({"more": str(tmp_path / "stmt.csv")}, settings={"budget_url": "u"})
    assert report.ok and report.result.payload is None
    assert report.result.title.startswith("Not uploaded")
    assert not upload.UploadExports().run({}, settings={"budget_url": "u"}).ok  # nothing chosen


def test_back_rent_pays_the_month_its_note_names(items):
    # Two months behind: paid September's on 11/4 and October's on 12/1 (as Back Rent, or Rent with the month).
    cash = cashbook.parse([["Date", "Description", "Amount", "Line", "Note"],
                           ["9/1/2026", "Cash On-Hand", "$900.00", "", ""],
                           ["11/4/2026", "Landlord - Rent", "-$450.00", "Back Rent", "September's"],
                           ["12/1/2026", "Landlord - Rent", "-$450.00", "Rent", "October's"]])
    f = data.with_cash(feed(txn("2026-12-08", "checking", "X", 1, 1, None)), cash)
    status = {m: next(l for l in reconcile.reconcile(items, f, date(2026, m, 1)).section(reconcile.BILLS)
                      if l.name == "Rent").status for m in (9, 10, 11, 12)}
    assert status == {9: "paid late, 11/4", 10: "paid late, 12/1", 11: "late: not paid", 12: "late: not paid"}
    dec = reconcile.reconcile(items, f, date(2026, 12, 1))
    assert not [l for l in dec.section(reconcile.NOT_LISTED) if "Rent" in l.name]  # October's rent, paid in December, isn't spending off the list
    assert data.month_named("Jan's", date(2026, 12, 1)) == date(2026, 1, 1)
    assert data.month_named("December", date(2027, 1, 3)) == date(2026, 12, 1)
    assert data.month_named("", date(2026, 12, 1)) is None


def test_upload_check_moves_each_file_to_its_accounts_row(tmp_path, monkeypatch):
    from taskdeck.jobs.budget import upload
    placed = {"a.csv": "savings", "b.csv": "checking", "c.csv": None, "d.csv": "checking"}

    def post_json(url, body, timeout):
        r = [{"name": f["name"], "account": f["account"] or placed[f["name"]],
              "status": "ok" if (f["account"] or placed[f["name"]]) else "error", "message": "m"} for f in body["files"]]
        return {"ok": False, "results": r}

    monkeypatch.setattr(upload, "post_json", post_json)
    monkeypatch.setattr(upload.data, "service_url", lambda typed: typed)
    for name in ("a.csv", "b.csv", "c.csv", "d.csv", "picked.csv"):
        (tmp_path / name).write_bytes(b"x")
    more = "\n".join(str(tmp_path / n) for n in ("a.csv", "b.csv", "c.csv", "d.csv"))
    report = upload.UploadExports().run({"bills": str(tmp_path / "picked.csv"), "more": more},
                                        settings={"budget_url": "u"})
    assert report.ok, report.error
    # a and b go to their rows; c fits no account and d is a second Daily: they stay unsorted.
    assert report.result.inputs == {"daily": str(tmp_path / "b.csv"), "bills": str(tmp_path / "picked.csv"),
                                    "save": str(tmp_path / "a.csv"),
                                    "more": str(tmp_path / "c.csv") + "\n" + str(tmp_path / "d.csv")}
    assert upload.UploadExports.on_drop == "commit"
    assert {f.group for f in upload.UploadExports.fields if f.name != "skip_check"} == {upload.GROUP}


def test_upload_check_leaves_sorted_forms_alone(tmp_path, monkeypatch):
    from taskdeck.jobs.budget import upload
    monkeypatch.setattr(upload, "post_json", lambda url, body, timeout: {"ok": True, "results": [
        {"name": "stmt.csv", "account": "checking", "status": "ok", "message": "m"}]})
    monkeypatch.setattr(upload.data, "service_url", lambda typed: typed)
    (tmp_path / "stmt.csv").write_bytes(b"x")
    report = upload.UploadExports().run({"daily": str(tmp_path / "stmt.csv")}, settings={"budget_url": "u"})
    assert report.result.inputs == {}


def test_pending_rows_typed_after_the_bank_data_replace_what_was_expected(items):
    # Bank data through Tuesday 12/8; Wednesday's deposit, Bills funding and a purchase typed on TimeLine.
    bank = feed(txn("2026-12-08", "checking", "MEIJER", -2160, 5592, "Groceries"),
                txn("2026-12-08", "bills", "X", -1, 8918, None))
    pending = [typed("2026-12-09", "checking", "ACH CREDIT STRIPE Instacart", 85395, "Instacart"),
               typed("2026-12-09", "checking", "TRANSFER TO ACCT #2389", -30000, "Transfer"),
               typed("2026-12-09", "bills", "TRANSFER FROM ACCT #2392", 30000, "Transfer"),
               typed("2026-12-09", "checking", "GIANT EAGLE", -4000, "Groceries")]
    f = data.with_cash(bank, pending)
    tl = timeline.build(items, f, end=date(2026, 12, 22))
    week = [(r.description, r.amount) for r in tl.rows if date(2026, 12, 9) <= r.date <= date(2026, 12, 15)]
    assert ("Instacart (baseline)", 50000) not in week                # the deposit is in
    assert not any(d.startswith("Bills funding") for d, _ in week)   # so is this week's transfer
    assert ("Groceries (rest of week)", -2000) in week                 # $60 target, $40 spent
    assert ("Instacart (baseline)", 50000) in [(r.description, r.amount) for r in tl.rows if r.date == date(2026, 12, 16)]
    kinds = {r[2]: r[-1] for r in timeline.as_rows(tl)[1:]}
    assert kinds["ACH CREDIT STRIPE Instacart"] == "Pending" and kinds["MEIJER"] == "Actual"
    assert kinds["Groceries (rest of week)"] == "Expected"


SAVINGS_HAND = [["Stretch goal", "$200.00"], ["Started", "12/2/2026"], [],
                ["Date", "Amount", "Used for", "Note"],
                ["12/7/2026", "$450.00", "Back rent", "November's"],
                ["12/20/2026", "$50.00", "Back rent", "not taken out yet"]]


def test_savings_counts_deposits_less_borrowing_and_leaves_qualified_uses_out():
    plan = savings.parse(SAVINGS_HAND)
    assert plan.stretch == 20000 and plan.started == date(2026, 12, 2) and len(plan.uses) == 2
    items = snapshot.parse([["Savings", "Daily → Save", "Weekly", "Wed", "$400.00", "$100.00"],
                            ["Income", *H], ["Expense", *H], ["Rent", "Cash", "Monthly", "1", "$450.00"]])
    f = feed(txn("2026-11-25", "savings", "From CHK", 50000, 50000, "Transfer"),   # before Started: not counted
             txn("2026-12-02", "savings", "From CHK", 10000, 60000, "Transfer"),
             txn("2026-12-06", "savings", "To CHK", -45000, 15000, "Transfer"),     # back rent: qualified
             txn("2026-12-07", "savings", "To CHK", -10000, 5000, "Transfer"),      # borrowed
             txn("2026-12-09", "savings", "From CHK", 30000, 35000, "Transfer"),
             txn("2026-12-10", "savings", "Monthly Maintenance Fee", -500, 34500, "BofA Fee - Save"))
    s = savings.build(items, f, plan, date(2026, 12, 10))
    assert [(w.start, w.deposited, w.borrowed, w.qualified, w.total, w.goal) for w in s.weeks] == [
        (date(2026, 12, 2), 10000, 10000, 45000, 0, 10000),
        (date(2026, 12, 9), 30000, 500, 0, 29500, 20000)]
    assert [u.amount for u in s.unmatched] == [5000]
    assert savings.summary(s) == ("Saved $295.00 since 12/2. Goal $100.00 a week: $95.00 ahead. "
                                  "Stretch $200.00 a week: $105.00 behind.")
    rows = savings.as_rows(s)
    assert rows[2][:4] == ["Week of", "Saved", "Goal", "Ahead / behind"]
    assert rows[3][:4] == ["12/9/2026", 295.0, 200.0, 95.0]
    assert ["12/20/2026", 50.0, "Back rent", "not in Save yet"] in rows


def test_savings_without_a_goal_line_says_so():
    items = snapshot.parse([["Income", *H], ["Expense", *H], ["Rent", "Cash", "Monthly", "1", "$450.00"]])
    s = savings.build(items, feed(txn("2026-12-09", "savings", "From CHK", 10000, 10000, "Transfer")),
                      savings.Plan(), date(2026, 12, 10))
    assert s.weekly == 0 and s.weeks[-1].total == 10000
    assert "No transfer line into Save" in savings.as_text(s)


def test_a_cash_tab_amount_changed_after_a_write_leaves_no_old_row_behind():
    cash = [cash_entry("2026-12-09", "Found money", 4700)]
    previous = [typed("2026-12-09", "cash", "Found money", 6800),   # written from the Cash tab before the change
                typed("2026-12-09", "cash", "Bus fare", -300)]      # typed on TimeLine: kept
    kept = ledger.merge([], cash, previous, date(2026, 9, 1))
    assert [(t.description, t.amount) for t in kept] == [("Found money", 4700), ("Bus fare", -300)]


def test_pending_money_in_comes_first_within_a_day(items):
    bank = feed(txn("2026-12-08", "checking", "MEIJER", -2160, 18370, "Groceries"))
    pending = [typed("2026-12-09", "checking", "TRANSFER TO ACCT #2389", -30000, "Transfer"),
               typed("2026-12-09", "bills", "TRANSFER FROM ACCT #2392", 30000, "Transfer"),
               typed("2026-12-09", "checking", "ACH CREDIT STRIPE Instacart", 85395, "Instacart")]
    tl = timeline.build(items, data.with_cash(bank, pending), end=date(2026, 12, 10))
    day = [r for r in tl.rows if r.date == date(2026, 12, 9) and r.kind == timeline.ACTUAL]
    assert day[0].description == "ACH CREDIT STRIPE Instacart"
    assert min(r.balances["checking"] for r in day) >= 0


def test_a_cash_row_still_at_its_own_amount_is_not_taken_for_a_changed_one():
    cash = [cash_entry("2026-12-09", "Found money", 4700)]
    previous = [typed("2026-12-09", "cash", "Found money", 4700), typed("2026-12-09", "cash", "Found money", 6800)]
    assert ledger.merge([], cash, previous, date(2026, 9, 1)) == cash  # one $47, no old $68


def test_pending_rows_typed_on_timeline_are_written_back():
    rows = [["Date", "Account", "Description", "Category", "Amount"],
            ["12/9/2026", "Daily", "ACH CREDIT STRIPE Instacart (pending)", "Instacart", 853.95]]
    assert ledger.row_keys(rows) == ledger.keys([typed("2026-12-09", "checking", "x", 85395)])


def test_text_that_looks_like_a_formula_is_written_as_text():
    assert budget.sheets._cells([["+$47.00: cash", "=SUM(F5:I5)", "+5", "-16.06", 3, ""]]) == [
        ["'+$47.00: cash", "=SUM(F5:I5)", "+5", "-16.06", 3, ""]]


def test_the_banks_pending_rows_are_pending_until_posted_and_each_capture_replaces_the_last(monkeypatch, items):
    class Today(date):
        @classmethod
        def today(cls):
            return date(2026, 10, 20)

    raw = {"accounts": {"checking": {"balance": 29000, "as_of": "2026-10-16"}},
           "transactions": [txn("2026-10-16", "checking", "GIANT EAGLE", -1000, 29000, "Groceries")],
           "pending": [{"account": "checking", "date": "2026-10-18", "description": "PURCHASE 10/18 MEIJER #309",
                        "amount": -1544, "balance": 27456, "category": "Groceries", "store": "Meijer"},
                       {"account": "checking", "date": "2026-10-19", "description": "PURCHASE 10/19 GET GO #3357",
                        "amount": -4296, "balance": 23160, "category": "Motor Fuel", "store": "GetGo"}],
           "pending_captured": {"checking": {"captured_at": "2026-10-19T20:40:00-04:00", "rows": 2,
                                             "balance": 23160}}}
    timeline_now = [
        typed("2026-10-18", "checking", "MEIJER STORE #309", -1544),       # typed by hand, now captured
        typed("2026-10-17", "checking", "PURCHASE 10/17 SHEETZ (pending)", -2500),  # last capture's; dropped
        typed("2026-10-19", "checking", "Pizza", -1200, "Dining Out")]     # typed, not at the bank yet
    monkeypatch.setattr(budget, "date", Today)
    monkeypatch.setattr(budget.sheets, "read_items", lambda settings: [])
    monkeypatch.setattr(budget.sheets, "read_exceptions", lambda settings: [])
    monkeypatch.setattr(budget.sheets, "read_cash_values", lambda settings: [])
    monkeypatch.setattr(budget.sheets, "read_timeline", lambda settings, names: timeline_now)
    monkeypatch.setattr(budget.sheets, "read_savings", lambda settings: savings.Plan())
    monkeypatch.setattr(budget.data, "fetch", lambda url, since: data.parse_feed(raw))
    monkeypatch.setattr(cashreceipts, "fetch", lambda url: ([], None))
    report = budget.PLUGIN.run({}, settings={"budget_url": "https://x.ts.net"})
    assert report.ok, report.error
    rows = report.result.payload["tabs"]["timeline_tab"]
    daily = [(r[0], r[2], r[4], r[5]) for r in rows[1:] if r[1] == "Daily"]
    assert daily == [("10/19/2026", "PURCHASE 10/19 GET GO #3357 (pending)", -42.96, 219.6),
                     ("10/19/2026", "Pizza", -12.0, 262.56),
                     ("10/18/2026", "PURCHASE 10/18 MEIJER #309 (pending)", -15.44, 274.56),
                     ("10/16/2026", "GIANT EAGLE", -10.0, 290.0)]
    # The page's $231.60 is the export's $290.00 less the two pending: nothing missing, so no warning. (The
    # pizza typed by hand isn't at the bank yet.)
    assert not report.result.warning or "bank showed" not in report.result.warning

    # Next capture: Meijer has posted, Get Go hasn't, and the page's balance doesn't add up.
    raw["transactions"].append(txn("2026-10-20", "checking", "MEIJER STORE #309 MENTOR OH", -1544, 27456, "Groceries"))
    raw["accounts"]["checking"] = {"balance": 27456, "as_of": "2026-10-20"}
    raw["pending"] = raw["pending"][1:]
    raw["pending_captured"]["checking"] = {"captured_at": "2026-10-20T05:10:00-04:00", "rows": 1, "balance": 22160}
    timeline_now[:] = ledger.parse(rows)  # what the first run wrote, read back
    report = budget.PLUGIN.run({}, settings={"budget_url": "https://x.ts.net"})
    assert report.ok, report.error
    daily = [(r[2], r[5]) for r in report.result.payload["tabs"]["timeline_tab"][1:] if r[1] == "Daily"]
    # Meijer has its posting date now (10/20); the Sheetz row from an earlier capture is gone.
    assert daily == [("MEIJER STORE #309 MENTOR OH", 219.6), ("PURCHASE 10/19 GET GO #3357 (pending)", 235.04),
                     ("Pizza", 278.0), ("GIANT EAGLE", 290.0)]
    assert ("Daily: the bank showed $221.60 on 10/20 05:10; the export through 10/20 plus pending gives "
            "$231.60 ($10.00 more).") in report.result.warning


def test_a_charge_split_by_its_receipt_counts_toward_each_line(monkeypatch):
    from taskdeck.jobs.budget import splits
    got = {"receipts": [
        {"receipt_id": 7, "bank": {"account": "checking", "date": "2026-10-16", "description": "WAL-MART #1857",
                                   "amount": -6100}, "lines": {"Groceries": 4210, "Household": 1200, "Beer": 700}},
        {"receipt_id": 8, "paid_cash": True, "lines": {"Beer": 441}},
        {"receipt_id": 9, "bank": {"account": "checking", "date": "2026-10-17", "description": "MEIJER",
                                   "amount": -1000}, "lines": {"Household": 1500}},   # more than the charge
        {"receipt_id": 10, "lines": {}}]}                                             # nothing to split
    monkeypatch.setattr(splits, "get_json", lambda url, timeout: got)
    found, problem = splits.fetch("https://photo.x.ts.net:8444")
    assert problem is None and [s.receipt for s in found] == [7, 8, 9]
    walmart = data.Txn("checking", date(2026, 10, 16), "WAL-MART #1857", -6100, 23900, "Groceries", store="Walmart")
    meijer = data.Txn("checking", date(2026, 10, 17), "MEIJER", -1000, 22900, "Groceries")
    cash = data.Txn("cash", date(2026, 10, 15), "Giant Eagle", -441, None, "Groceries", data.CASH_TAB,
                    note="receipt #8 (photo-ocr)")
    other = data.Txn("checking", date(2026, 10, 16), "WAL-MART #1857", -6100, 17800, "Groceries")  # a second one
    out, lines = splits.apply([cash, walmart, other, meijer], found)
    assert [(t.category, t.amount) for t in out] == [
        ("Beer", -441),                                                    # the cash receipt: all beer
        ("Beer", -700), ("Household", -1200), ("Groceries", -4200),       # groceries keep the rest, tax included
        ("Groceries", -6100), ("Groceries", -1000)]                        # only one charge per receipt
    # The parts follow no bank balance; what's left of the charge keeps it (and its description).
    assert out[1].balance is None and (out[3].balance, out[3].description) == (23900, "WAL-MART #1857")
    assert lines == [
        "10/15 Giant Eagle $4.41: Beer $4.41 (receipt #8).",
        "10/16 Walmart $61.00: Beer $7.00, Household $12.00, the rest $42.00 Groceries (receipt #7).",
        "10/17 MEIJER $10.00: receipt #9's lines come to more than the charge, so it counts whole as Groceries."]

    # photo-ocr without the update: charges count whole, and the preview says why.
    def missing(url, timeout):
        raise splits.HttpError("404 Not Found", status=404)
    monkeypatch.setattr(splits, "get_json", missing)
    assert splits.fetch("https://photo.x.ts.net:8444") == (
        [], "photo-ocr doesn't split receipts by line yet (it needs its splits update).")


def test_split_charges_count_by_line_in_reconcile_and_the_weekly_targets(items):
    from taskdeck.jobs.budget import splits
    giant = next(t for t in OCT.txns if t.description == "GIANT EAGLE")  # $10 of Groceries on 10/16
    s = splits.Split(1, "checking", giant.date, giant.description, giant.amount, {"Dining Out": 400})
    parts, _ = splits.apply(OCT.txns, [s])
    split = dataclasses.replace(OCT, split=parts)
    assert sorted((t.category, t.amount) for t in split.by_line if t.date == giant.date) == [
        ("Dining Out", -400), ("Groceries", -600)]
    assert split.txns == OCT.txns  # TimeLine still has the one charge

    def rest(feed, name):
        return sum(r.amount for r in timeline.build(items, feed).rows if r.description == f"{name} (rest of this week)")
    assert rest(split, "Groceries") - rest(OCT, "Groceries") == -400   # $4 less groceries spent: $4 more left

    def spent(feed, name):
        return next(l.amount for l in reconcile.reconcile(items, feed, date(2026, 10, 1)).lines
                    if l.name == name and not l.detail)
    assert abs(spent(split.counted_by_line(), "Groceries")) == abs(spent(OCT, "Groceries")) - 400
