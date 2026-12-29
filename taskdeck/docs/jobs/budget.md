# Budget job

**Update budget** (in the **Money** category) brings together:

* the budget sheet's tabs you edit in Google Sheets: **SnapShot** (income and expense lines), **Exceptions**
  (charges set aside or disputed), **Cash** (cash the bank can't see) and the rows you type on **TimeLine**, and
* the **bank transactions** of the three Bank of America accounts, which the budget service on the AI Workstation
  collects from uploaded exports ([budget/README.md](../../../budget/README.md)).

The sheet's design, tab by tab, is in the **BudgetManagerGoogleSheetDesign** doc (Google Drive,
Projects/ScratchPatch/BudgetManager): Part 1 is the sheet, Part 2 this job. This page is how the code follows it.

One run reads everything once and works out all four tabs from that one snapshot of the data; the result on the
phone shows this week, each account's balances ahead, and the latest month against SnapShot. **Write to sheet**
then replaces:

| Tab | What |
|---|---|
| **TimeLine** | every real transaction since the 1st of the month 3 months back, newest first, with each account's balance |
| **Projected** | the same history, then what's coming through the end of next month |
| **ThisWeek** | this budget week (Wednesday to Tuesday) item by item, then the 3 weeks after, summed |
| **Reconcile (auto)** | every month in the TimeLine window against SnapShot, newest month first, with a **Month** column to filter or slice by |

Running only reads. Each tab is created the first time. TimeLine is shared: rows you type there are kept until
the bank or the Cash tab has them (see below).

## Accounts

The nicknames from the sheet's Accounts tab: **Daily** (the budget service's `checking`), **Bills**, **Save**
(`savings`) and **Cash**. Cash isn't a bank account: an ATM withdrawal (category `Cash` in rules.txt) moves money
from its account into it, an ATM deposit moves it back, and the **Cash** tab records the rest by hand.
The Cash side is dated the day it was made, from the date in the bank's description ("ATM 11/04"), while the
bank side keeps its posting date so it stays in step with the bank's running balance. (No date there, or one
after the posting date or more than 10 days before it: the posting date.) Within a day, cash comes in before
it goes out, so cash withdrawn and spent the same day never shows as negative. Pending rows typed on TimeLine
are ordered the same way (a pending deposit before the transfers it pays for).
Rent's money is kept in **Bills** and its cash comes out of **Daily** (its ATM card): on each rent day the
projection moves it from Bills to Daily and withdraws it, unless an ATM withdrawal for it (at least the rent)
already happened in the week before.

**Cash tab** (hand-entered): Date, Description, Amount (+ in, − out), Line, Note. Line is the SnapShot line it
counts against (Rent, Groceries…), or blank. Its first row is the cash on hand when you start it, whatever the
dates of the rows below it; from that day on, Cash is that plus every entry and every ATM withdrawal (minus
deposits). With no entries Cash starts at $0. A row dated before the first row's (a cash receipt from before you
started the tab) counts as spending in its month but not in cash on hand, which the first row already gives; the
preview's notes list them.
A cash bill (rent) counts as paid only when the Cash tab has it on its line (Rent, or Back Rent). A Note that names a
month ("October's") says which month it pays, whenever it was paid; without one, the month it's dated in. A month
paid after its day (plus 3 days) shows *paid late*; one not paid shows *late: not paid* and isn't projected (it's a
debt: the **Debts** tab, which the code doesn't read). Entries count
everywhere bank transactions do: against their line, in the weekly targets, and as actual rows on the timeline.

**Cash reconciliation** rows (Description exactly that) are the adjustments that make cash on hand match what was
there when you counted it: the amount is whatever does that, + or −. Reconcile lists them as their own line under
Not on SnapShot, neither income nor spending.

**Cash receipts.** A receipt marked **Paid cash** in photo-ocr's Reconciliation has no bank charge. Update budget
gets them from photo-ocr (`GET /api/reconcile/cash`, the *Photo OCR service address* setting) and Write to sheet
adds each one not on the Cash tab yet, below the last row: its date, the store as Description, the total as money
out, a Line from rules.txt (budget's `GET /api/categorize`), and `receipt #id (photo-ocr)` in the Note, so it's
added once. Deleting or changing that row later is up to you; it isn't added again.
A receipt dated before the Cash tab's first row changes no reconciliation (see above). One dated on or before a
Cash reconciliation was spent inside it: that money is already in its amount. So the
first reconciliation on or after the receipt's date grows by the receipt's total, and its Note says so
(*was +$47.00; +$8.47 for receipt #123 Giant Eagle 12/5*): cash on hand on that date stays what you counted, and
the receipt still counts against its line. That amount and Note are the only cells on the Cash tab the job changes.
The preview lists the receipts and reconciliations first; the Cash tab is written first, and only if it's still as
it was when the preview was made. When photo-ocr doesn't answer, the rest of the budget still updates and the
warning says no receipts were added.

## How a transaction is tied to a budget line

By name. A SnapShot line's name is also a **category** in the budget service's `budget/rules.txt`:
`EXETERFINA = Car Payment` makes the Exeter Finance loan payment the "Car Payment" line, and
`INSTACART = Instacart` the Instacart income line. To add a line: add the row to SnapShot, then a rule with
exactly the same name, then `categorize` on the workstation (or upload anything). A rule can be limited to one
account, e.g. `[bills] Monthly Maintenance Fee = BofA Fee - Bills`.

**A charge split by its receipt.** One charge can hold more than one line's spending: a Walmart trip of
groceries, paper towels and beer. photo-ocr knows each receipt's charge (its Reconciliation) and each item's
product, and each product has a SnapShot line. Update budget gets each matched receipt's item totals by line
(`GET /api/reconcile/splits` on photo-ocr) and counts the charge in parts: one per line other than the charge's own
category, and what's left (tax, and items with no line yet) in its own category. A receipt marked Paid cash splits
its Cash tab row the same way. The parts count in the weekly targets, on ThisWeek and in Reconcile (auto);
TimeLine still has one row per charge, at the bank's amount and balance. The preview lists each charge split. A
receipt whose lines come to more than its charge (a misread total) isn't split, and the preview says so.

SnapShot's top rows: **Expense totals**, **Bills total** (the lines whose Account is Bills), **Bills funding** (the
weekly transfer from Daily to Bills) and any other weekly transfer, such as **Savings** (`Daily → Save`, `Weekly`,
`Fri`, amount in the Weekly column). A top row is a transfer when its Account cell names two accounts with an arrow
(`→` or `->`); its Day of Period is the weekday (Wednesday when blank). The totals rows are ignored.
A transfer row can have a condition in a cell after its amount (Savings has it in Status):
**`When Instacart ≥ $700`**. The transfer is then projected only in a week whose Instacart reaches that: the
deposit once it's in (from the bank, or typed on TimeLine as pending), else the baseline. At the $600 baseline the
weeks ahead have none; ThisWeek says why for each week left out. The Savings tab's goal still counts every week.

SnapShot: an **Income** section, then an **Expense** section, each starting with a header row whose first cell is
"Income" or "Expense". Columns used, found by their header: **Status**, **Account**, **Periodicity**,
**Day of Period**, **Monthly**, **Weekly**, **Annually**. A line whose Status is **Cancelled** is cancelled (its
strikethrough is for people; strikethrough only counts on a sheet without a Status column).

| Line looks like | Treated as |
|---|---|
| *Monthly*, a day of the month | a **bill**: expected once a month, about the Monthly amount, around that day |
| *Weekly*, a weekday (Instacart: Wed) | every week on that weekday, the Weekly amount (income: the baseline) |
| *Weekly*, Day "-" (Groceries, Motor Fuel) | **spending**: the Weekly amount is each week's target |
| *Annually*, a month/day (Amazon Prime: 4/15) | once a year on that day, the Annually amount |
| Status *Cancelled* | **cancelled**: not projected; reported if it still charges |

Budget weeks run **Wednesday to Tuesday** (payday to the day before); a week belongs to the month its Wednesday
is in.

Exceptions: rows of Match (text in the bank description), Date and Amount (optional, to pick out one charge),
Status (**Set aside** or **Disputed**), Note. A disputed charge is paired with the later credit for the same amount
in the same account (the bank's Temporary Credit Adjustment).

## Reconcile (auto)

Each month in the window, newest first; the Month column (`2026-11`) is for a filter or slicer.


* **Income**: each income line, weekly ones week by week against the baseline ("so far" for a week the bank data
  hasn't finished, "not yet" for one that hasn't started); then other income (e.g. Income: Paycheck).
* **Bills**: each one *paid* (date, amount), *paid +$X vs the budget* (amount changed by more than 2% or $1),
  *due 10/25* (not past its day + 3 days in the bank data yet), **missing**, *disputed* (with the temporary credit),
  *cancelled* or *cancelled, but still charged*, or *paid in cash* for a Cash line. When a category has two charges
  (Claude's $106.75 and $21.35), the one closest to the budget amount is the bill and the other is listed below as
  an extra charge.
  A **yearly** bill's payment counts for its due date from a month before to a month after it (*paid, late* when
  more than 3 days after). In the other months it shows as *paid 11/10/2026; next due 11/10/2027* until it's due
  again (*paid 3/20/2027 for 4/15/2027* when paid early), or, when its last due date is before the bank data
  starts, *next due 4/15/2027 (the 4/15/2026 payment is from before the bank data starts)*.
* **Spending**: each weekly line week by week; the month's target is Weekly × the Wednesdays in the month.
* **Not on SnapShot**: every other expense, grouped by category (or by store when no rule matches), with the stores it was bought at (the store from budget's `stores.tsv`, else the start of the description). *Repeats*
  means it was also charged in 2 of the 3 months before. Transfers, ATM moves to Cash, income and Exceptions are
  left out.
* **Disputed** and **Set aside**: the Exceptions tab's charges in the month.

## TimeLine and Projected

**TimeLine**: every real transaction, from the 1st of the month three months back up to now, newest first, with
each account's balance: Date, Account, Description, Category, Amount, Daily, Bills, Save, Cash, Total. Total
(on Projected too) is a formula, `=SUM(F:I)` of its own row, so a row you copy to type a new one brings it along. It comes
from four places, and the more official one replaces the other:

1. the **bank exports** (and the cash side of each ATM withdrawal or deposit);
2. the **bank's pending rows**: the "Processing" rows on each account's activity page, read by Flow Maker
   (through Chromer's Odyssey) and stored by the budget service (`POST /api/pending`). Each capture of an
   account replaces its last one. They're written on TimeLine with "(pending)" after the description, and
   counted like rows typed there (below). On the next run, an account's "(pending)" rows give way to its new
   capture, so a charge the bank posted has its posted row, and one it dropped is gone;
3. the **Cash tab**;
4. **rows typed on TimeLine** itself: a transaction still pending at the bank that wasn't captured,
   or cash spent that isn't on the Cash tab.

**The bank's balance check.** A capture also keeps each account's balance on the page. When it's from the same
day as the latest export or later, the export's balance plus the pending rows still held should equal it; if not,
the preview's warning says by how much (a posted or pending transaction is missing).

A row is replaced when a more official one is in the same account for the same amount, dated the same day or
later (a purchase posts a day or two after it's made). The rows the job wrote last time match their own bank
transactions, so they're replaced too; whatever is left over is yours and stays. A Cash row on TimeLine with the
same date and description as a Cash tab entry but another amount is that entry from before its amount was
changed, so it's dropped too.

**Write to sheet checks TimeLine first.** It reads TimeLine again and writes nothing if TimeLine has changed since
the preview was made (run Update budget again), and the run itself stops if a row typed there that nothing
replaced would be missing from what it writes. A typed row's balance carries on
top of the bank's running balance, so the balances match the bank's screen rather than the export. A typed row
counts like any other transaction: against its SnapShot line (its Category, or a Description that is a line's
name) and in the weekly targets. Dated after the bank data ends, it also stands in for what would be expected that
week: a pending Instacart deposit for the baseline, a pending transfer from Daily to Bills for Bills funding (Daily to Save for Savings), and
pending spending comes off the week's target. On Projected and ThisWeek it's marked **Pending** (not Actual) until
the bank posts it. Rows older than the window drop off.

**Projected**: the same history, then the expected rows through the end of next month (newest first), with an
**Actual / Expected** column:
* bills on their day, unless already paid (or disputed) that month; yearly lines on their date, unless paid in the
  month either side of it; a cash bill due
  and not paid isn't projected (it's a debt);
* income lines on their weekday at the baseline;
* **Bills funding**, **Savings** and any other transfer line on its weekday: a row out of one account and a row
  into the other (a week's only when no transfer between those accounts is in that week yet, from the bank or typed
  as pending), and for a line with a condition (`When Instacart ≥ $700`) only in a week that meets it;
* spending: each week's target on its Wednesday, and for the current week only what's left of it;
* rent: its money is kept in Bills, so it's moved from Bills to Daily, withdrawn at the ATM (Daily's card) into
  Cash, then paid from Cash (unless an ATM withdrawal for it already happened that week);
* cancelled lines and lines without an amount are left out.

The result on the phone says each account's lowest point, and for one that goes negative, the day and how much to move in (or
take out in cash) before then.

## Upload bank exports

A second job in **Money**, using the same settings (only the budget service address). The downloads go in one
**Bank exports** box with a row each for **Daily**, **Bills** and **Save**:

* **Add files…** (on the box) takes any number of downloads (`stmt.csv`, `stmt 2.csv`, ...). They're listed under
  the rows as *Not sorted yet* until **Check files**, which has the service work out each one's account from its
  running balance (the file name only deciding a tie) and moves it to its row.
* **Browse…** on a row picks that account's file yourself (checked against its running balance).
* **Skip the balance check**: for a file in Daily, Bills or Save that doesn't carry on from what's stored (days
  missing between downloads).

Check files stores nothing; it shows what each file is. If any file is refused, nothing is uploaded and the files
it could place are still moved to their rows. A download with no transactions is shown as such and stores
nothing. **Upload** stores the checked files; then the **Update budget** button opens Update budget and runs it.
Every match is logged on the service ([budget/README.md](../../../budget/README.md), Upload from TaskDeck).

On TaskDeck Desktop, drag the downloads from Explorer onto the box: it lights up while they're over it, and the
drop runs Check files and, when every file fits, Upload, with no button to press (`on_drop = "commit"`). A file
dropped right on a row is that account's.

## ThisWeek

Run the job after the Wednesday-morning update (exports uploaded with **Upload bank exports**). This budget week, Wednesday to Tuesday: each income,
expense and transfer with every account's balance (actual where the bank has it, expected otherwise), then the
three weeks after: income, expenses and the balances at the end of each week. It is a slice of the same projection as Projected.

**Coming up**, between the two: each yearly bill due in the next 8 weeks and not paid yet, with its amount, due
date, how long until then, and whether its account is projected to have it that day ("Bills will be $48.38 short:
move it in before 4/15"). A shortfall is also a warning on the preview.

## Savings

What has been saved toward the weekly goal, week by week. The goal is SnapShot's transfer line into Save
(Savings, `Daily → Save`). Columns A to J are written by the job; the rest of the tab is yours:

| L | M | N | O |
|---|---|---|---|
| Stretch goal | $200.00 | | |
| Started | 11/25/2026 | | |
| Date | Amount | Used for | Note |
| 12/16/2026 | $450.00 | Back rent | November's |

* **Money into Save** counts as saved. **Money out of Save** counts against it (borrowed: owed back), unless it's
  listed under Date/Amount as a **qualified use** (back rent catch-up; the new cell phone on 11/30). A listed use is matched to a withdrawal
  from Save of the same amount within a week of its date; one with no withdrawal yet shows as "not in Save yet".
* **Started** is the first budget week counted (blank: the earliest week with Save data). **Stretch goal** is
  optional.
* Each week (newest first): Saved (since Started), Goal (the weekly goal times the weeks), Ahead / behind,
  Deposited, Borrowed, Qualified uses, Saved that week, then the stretch goal's columns.
* Pending transfers typed on TimeLine count, like everywhere else.

## One-time setup

1. **Share the budget sheet** with the service account's `client_email` (inside its `.json` key: the same one
   Daily Log uses) as **Editor**.
2. On the phone, open **Update budget** → settings (tune icon):

   | Setting | Value |
   |---|---|
   | Budget service address | pre-filled: `https://budget.tailc54221.ts.net` (the upload page's address) |
   | Budget sheet ID | pre-filled with the Budget-2026-TimeLine sheet |
   | Budget list tab | `SnapShot` |
   | Photo OCR service address | pre-filled: `https://imustai.tailc54221.ts.net:8444` (cash receipts; blank: none) |
   | Exceptions tab | `Exceptions` |
   | Google service account key | Import the same `.json` as Daily Log |

   The tab names (TimeLine, Projected, ThisWeek, Reconcile, Cash) are settings too, pre-filled. The phone needs
   Tailscale on to reach the budget service.
   Tap **Test settings** to see that the service, SnapShot, Exceptions and Cash all work.

## Finding the service

The upload page and the job use the same address; the job reads `/api/transactions` there. The service only
answers through Tailscale: the Tailscale Service `https://budget.<tailnet>.ts.net`, or Tailscale Serve on the
workstation's own name. What can be fixed is fixed:

* **Save** in settings adds a missing `https://` and drops a pasted path (`/upload`, `/api/...`).
* **Test settings** checks what's entered, without saving: the budget service (✓ with its accounts and how far
  the bank data goes) and the budget sheet (✓ with the SnapShot tab's expenses), or what's wrong and why. An
  address it can correct is filled in.
* **Save** runs the same test first. Settings that pass are saved; ones that don't are listed with the reason
  and only saved after **Save anyway**, so working settings aren't replaced by broken ones by accident.
* When the job opens and the saved address doesn't answer, it finds the one that does and **saves it** in
  place of the old one (the job says so). For the workstation's Tailscale IP, short name or the service's own
  port (`http://100.83.88.59:8092`), the phone asks Tailscale's DNS for the workstation's `*.ts.net` name, then
  tries `budget.<tailnet>.ts.net` and the workstation's name, on 443 and 8443. An old address on the
  workstation's own name moves to the `budget` service the same way.

What it can't fix, it says:

* the phone isn't on Tailscale: open the Tailscale app;
* the workstation runs an older budget service without the feed: run there
  `cd ~/develai/ScratchPatch && git checkout main && git pull && cd budget && docker compose up -d --build`;
* nothing answers: check `tailscale serve status` on the AI Workstation.
