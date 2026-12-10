"""Generate deterministic synthetic Excel data matching docs/SPEC.md Section 11.

Produces:
- Data Dictionary sheet
- Customer_Master: 100 synthetic customers (up to 3 savings accounts each, FD, loan, debit/credit cards)
- Last_5_Transactions: 1,742 synthetic transactions mapped to those accounts
"""

from __future__ import annotations

import argparse
import random
from datetime import date, timedelta
from pathlib import Path

import openpyxl

from app.bank.import_data import ACCOUNT_TO_DEBIT_CARD

FIRST_NAMES = [
    "Aarav", "Asha", "Riya", "Vikram", "Priya", "Rohan", "Neha", "Karan", "Ananya", "Siddharth",
    "Meera", "Arjun", "Kavita", "Rahul", "Pooja", "Aditya", "Sneha", "Nikhil", "Divya", "Amit",
]
LAST_NAMES = [
    "Sharma", "Verma", "Patel", "Rao", "Nair", "Iyer", "Gupta", "Singh", "Mehta", "Kulkarni",
]
ACCOUNT_TYPES = list(ACCOUNT_TO_DEBIT_CARD.keys())
LANGUAGES = ["en", "hi", "hinglish"]
TX_DESCRIPTIONS = [
    ("UPI/SWIGGY/ORDER-4821", "DEBIT", 240, 1450),
    ("UPI/ZOMATO/FOOD-9182", "DEBIT", 180, 1200),
    ("UPI/BIGBASKET/GROC-3019", "DEBIT", 650, 4200),
    ("NEFT/SALARY/TECHCORP INDIA", "CREDIT", 42000, 135000),
    ("ATM/WDL/HDFC-MUMBAI-04", "DEBIT", 1000, 10000),
    ("POS/RELIANCE SMART/POS882", "DEBIT", 450, 5800),
    ("ECS/AIRTEL POSTPAID BILL", "DEBIT", 499, 1499),
    ("IMPS/RENT/LANDLORD-7721", "DEBIT", 12000, 32000),
    ("UPI/AMAZON PAY/ECOM-5510", "DEBIT", 350, 8900),
    ("IMPS/FREELANCE-PAYOUT", "CREDIT", 5500, 28000),
    ("UPI/BESCOM/ELECTRICITY", "DEBIT", 850, 4600),
    ("POS/APOLLO PHARMACY/MED", "DEBIT", 220, 2400),
    ("NEFT/DIVIDEND/MF-REDEMP", "CREDIT", 1200, 15000),
    ("UPI/IRCTC/RAIL-TICKET", "DEBIT", 480, 3400),
]


def generate_excel(out_path: Path, *, seed: int = 42) -> Path:
    rng = random.Random(seed)
    wb = openpyxl.Workbook()

    # 1. Data Dictionary
    dd = wb.active
    dd.title = "Data Dictionary"
    dd.append(["Sheet", "Column Name", "Description"])
    cm_cols = [
        ("CIF_ID", "Unique synthetic CIF identifier"),
        ("Customer_Name", "Synthetic customer full name"),
        ("Mobile_Number", "Synthetic 10-digit mobile number"),
        ("Preferred_Language", "Preferred language: en, hi, or hinglish"),
        ("Account_1_Number", "Primary savings account number"),
        ("Account_1_Type", "Primary savings account type"),
        ("Account_1_Balance", "Primary savings account balance (INR)"),
        ("Account_2_Number", "Secondary savings account number (optional)"),
        ("Account_2_Type", "Secondary savings account type"),
        ("Account_2_Balance", "Secondary savings account balance (INR)"),
        ("Account_3_Number", "Tertiary savings account number (optional)"),
        ("Account_3_Type", "Tertiary savings account type"),
        ("Account_3_Balance", "Tertiary savings account balance (INR)"),
        ("FD_Balance", "Fixed deposit principal (INR)"),
        ("FD_Interest_Rate", "Fixed deposit annual rate (%)"),
        ("FD_Maturity_Date", "Fixed deposit maturity date"),
        ("Loan_Balance", "Outstanding loan principal (INR)"),
        ("EMI_Amount", "Monthly EMI amount (INR)"),
        ("EMIs_Paid", "Count of EMIs paid"),
        ("EMIs_Left", "Count of EMIs remaining"),
        ("EMI_Due_Date", "Next EMI due date"),
        ("Debit_Card_Last4", "Debit card last 4 digits"),
        ("Debit_Card_Type", "Mapped debit card product name"),
        ("ECOM_Status", "E-commerce channel enabled/disabled"),
        ("POS_Status", "POS channel enabled/disabled"),
        ("ATM_Status", "ATM channel enabled/disabled"),
        ("Credit_Card_Last4", "Credit card last 4 digits"),
        ("Credit_Card_Type", "Credit card variant"),
        ("Credit_Card_Outstanding", "Credit card outstanding amount (INR)"),
        ("Credit_Card_Limit", "Credit card limit (INR)"),
        ("Credit_Card_Due_Date", "Credit card payment due date"),
        ("Credit_Card_Bill_Date", "Credit card statement bill date"),
    ]
    for col, desc in cm_cols:
        dd.append(["Customer_Master", col, desc])

    tx_cols = [
        ("Account_Number", "Savings account number"),
        ("Txn_Date", "Transaction date"),
        ("Description", "Transaction narration"),
        ("Credit_Debit", "CREDIT or DEBIT"),
        ("Amount", "Transaction amount (INR)"),
    ]
    for col, desc in tx_cols:
        dd.append(["Last_5_Transactions", col, desc])

    # 2. Customer_Master (100 customers)
    cm = wb.create_sheet("Customer_Master")
    cm.append([c for c, _ in cm_cols])

    all_accounts: list[str] = []
    for i in range(1, 101):
        cif = f"CIF{i:04d}"
        name = f"{FIRST_NAMES[(i - 1) % len(FIRST_NAMES)]} {LAST_NAMES[((i - 1) // len(FIRST_NAMES)) % len(LAST_NAMES)]}"
        mobile = f"98{i:08d}"
        lang = LANGUAGES[(i - 1) % len(LANGUAGES)]

        num_accts = 1 + (i % 3)  # 1, 2, or 3 savings accounts
        acct_slots: list[tuple[str | None, str | None, str | None]] = []
        primary_type = ACCOUNT_TYPES[(i - 1) % len(ACCOUNT_TYPES)]
        for s in range(1, 4):
            if s <= num_accts:
                acct_num = f"1000{i:04d}{s:04d}"
                acct_type = primary_type if s == 1 else ACCOUNT_TYPES[(i + s) % len(ACCOUNT_TYPES)]
                bal = f"{rng.randint(2500, 250000)}.{rng.randint(0, 99):02d}"
                acct_slots.append((acct_num, acct_type, bal))
                all_accounts.append(acct_num)
            else:
                acct_slots.append((None, None, None))

        has_fd = i % 2 == 0
        fd_bal = f"{rng.randint(25000, 500000)}.00" if has_fd else None
        fd_rate = "7.10" if has_fd else None
        fd_mat = date(2027, 4, 23) + timedelta(days=i * 3) if has_fd else None

        has_loan = i % 3 == 0
        loan_bal = f"{rng.randint(50000, 900000)}.00" if has_loan else None
        emi_amt = f"{rng.randint(4500, 28000)}.00" if has_loan else None
        emis_paid = rng.randint(6, 24) if has_loan else None
        emis_left = rng.randint(12, 48) if has_loan else None
        emi_due = date(2026, 5, 5) if has_loan else None

        dc_last4 = f"{1000 + i:04d}"
        dc_type = ACCOUNT_TO_DEBIT_CARD[primary_type]
        ecom = "Enabled"
        pos = "Enabled"
        atm = "Enabled" if i % 5 != 0 else "Disabled"

        has_cc = i % 2 == 1
        cc_last4 = f"{5000 + i:04d}" if has_cc else None
        cc_type = "Platinum Rewards" if has_cc else None
        cc_out = f"{rng.randint(1200, 45000)}.00" if has_cc else None
        cc_lim = "150000.00" if has_cc else None
        cc_due = date(2026, 5, 18) if has_cc else None
        cc_bill = date(2026, 4, 28) if has_cc else None

        cm.append([
            cif,
            name,
            mobile,
            lang,
            *acct_slots[0],
            *acct_slots[1],
            *acct_slots[2],
            fd_bal,
            fd_rate,
            fd_mat,
            loan_bal,
            emi_amt,
            emis_paid,
            emis_left,
            emi_due,
            dc_last4,
            dc_type,
            ecom,
            pos,
            atm,
            cc_last4,
            cc_type,
            cc_out,
            cc_lim,
            cc_due,
            cc_bill,
        ])

    # 3. Last_5_Transactions (exact 1,742 rows distributed across all_accounts)
    tx = wb.create_sheet("Last_5_Transactions")
    tx.append([c for c, _ in tx_cols])
    base_date = date(2026, 4, 20)
    for t_idx in range(1742):
        acct_num = all_accounts[t_idx % len(all_accounts)]
        desc, direction, min_amt, max_amt = TX_DESCRIPTIONS[t_idx % len(TX_DESCRIPTIONS)]
        t_date = base_date - timedelta(days=rng.randint(0, 45))
        amt = f"{rng.randint(min_amt, max_amt)}.{rng.randint(0, 99):02d}"
        tx.append([acct_num, t_date, desc, direction, amt])

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return out_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate synthetic mock bank Excel workbook.")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("../data/raw/Inbound_Voice_Agent_Dummy_Data.xlsx"),
    )
    args = parser.parse_args()
    out = generate_excel(args.out)
    print(f"Generated synthetic workbook: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
