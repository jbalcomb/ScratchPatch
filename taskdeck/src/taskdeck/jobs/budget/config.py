"""Settings of the budget job."""

from taskdeck.core import Field

DEFAULT_SHEET_ID = "1qVRjt1BA1VpbfzYN8dxxiJA8cziUkX6baMXHa0bm8fY"
DEFAULT_URL = "https://budget.tailc54221.ts.net"  # the Tailscale Service "budget" on the AI Workstation
DEFAULT_PHOTO_OCR = "https://imustai.tailc54221.ts.net:8444"  # photo-ocr on the AI Workstation (Tailscale Serve)

SETTINGS = (
    Field.text("budget_url", "Budget service address", default=DEFAULT_URL, required=True,
               help="The budget upload page's address (the bank transactions come from there)."),
    Field.text("sheet_id", "Budget sheet ID", default=DEFAULT_SHEET_ID, required=True),
    Field.text("snapshot_tab", "Budget list tab", default="SnapShot",
               help="The tab listing income and expenses: Income and Expense sections, each with Account, "
                    "Periodicity, Day of Period, Monthly, Weekly, Annually."),
    Field.text("exceptions_tab", "Exceptions tab", default="Exceptions",
               help="Charges set aside or disputed: Match, Date, Amount, Status, Note. Optional."),
    Field.text("timeline_tab", "TimeLine tab", default="TimeLine",
               help="Every real transaction, newest first. Rows you type there are kept until the bank (or the Cash "
                    "tab) has them."),
    Field.text("projected_tab", "Projected tab", default="Projected",
               help="TimeLine's history, then what's expected through the end of next month."),
    Field.text("thisweek_tab", "ThisWeek tab", default="ThisWeek",
               help="This budget week item by item, then the three weeks after. Written by the job alone."),
    Field.text("reconcile_tab", "Reconcile tab", default="Reconcile (auto)",
               help="Every month against SnapShot, with a Month column to filter by. Written by the job alone."),
    Field.text("cash_tab", "Cash tab", default="Cash",
               help="Cash in and out that the bank can't see: Date, Description, Amount, Line, Note. Optional."),
    Field.text("photo_ocr_url", "Photo OCR service address", default=DEFAULT_PHOTO_OCR,
               help="Receipts marked Paid cash in photo-ocr's Reconciliation are added to the Cash tab. Blank: none."),
    Field.text("savings_tab", "Savings tab", default="Savings",
               help="Saved against the weekly goal (SnapShot's transfer line into Save). The job writes columns A-J; "
                    "you type the stretch goal, the start and the qualified uses in columns L-O."),
    Field.text("service_account_json", "Google service account key (JSON)", secret=True, importable=True, required=True,
               credential="google_service_account",
               help="The same key as Daily Log works: import the same .json. Share the budget sheet with the key's "
                    "client_email as Editor."),
)
