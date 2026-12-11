"""Import synthetic mock bank data from the challenge Excel workbook.

Reads the Data Dictionary sheet first to discover column mappings rather than
hard-coding exact column headers, then loads customers, accounts (up to 3 per
customer), deposits, loans, debit cards, credit cards, and transactions.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
from sqlalchemy import create_engine, delete
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import (
    Account,
    CreditCard,
    Customer,
    DebitCard,
    Deposit,
    Loan,
    Transaction,
)

ACCOUNT_TO_DEBIT_CARD: dict[str, str] = {
    "BSBDA": "RuPay Classic",
    "Vikaas": "RuPay Classic",
    "Digital": "RuPay Platinum",
    "Value": "Visa Gold",
    "Platinum": "Platinum Debit Card",
    "Royale": "Royale Debit Card",
}


@dataclass(frozen=True)
class ImportStats:
    customers: int
    accounts: int
    transactions: int
    deposits: int
    loans: int
    debit_cards: int
    credit_cards: int


def _norm(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")


def _to_decimal(val: Any, default: str = "0.00") -> Decimal:
    if val is None or str(val).strip() in ("", "-", "NA", "N/A", "None"):
        return Decimal(default)
    cleaned = re.sub(r"[^\d.\-]", "", str(val))
    return Decimal(cleaned) if cleaned else Decimal(default)


def _to_int(val: Any, default: int = 0) -> int:
    if val is None or str(val).strip() in ("", "-", "NA", "N/A", "None"):
        return default
    return int(float(str(val).strip()))


def _to_bool(val: Any, default: bool = True) -> bool:
    if val is None or str(val).strip() in ("", "-", "NA", "N/A", "None"):
        return default
    s = str(val).strip().lower()
    if s in ("true", "yes", "y", "1", "enabled", "active", "on"):
        return True
    if s in ("false", "no", "n", "0", "disabled", "inactive", "off"):
        return False
    return default


def _to_date(val: Any) -> date | None:
    if val is None or str(val).strip() in ("", "-", "NA", "N/A", "None"):
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    text = str(val).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d-%b-%Y", "%d %b %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognized date format: {val!r}")


def _last4(val: Any) -> str:
    digits = re.sub(r"\D", "", str(val or ""))
    if len(digits) < 4:
        return str(val or "").strip()[-4:].zfill(4)
    return digits[-4:]


def _sheet_rows(ws: openpyxl.worksheet.worksheet.Worksheet) -> list[dict[str, Any]]:
    rows_iter = ws.iter_rows(values_only=True)
    headers = next(rows_iter, None)
    if not headers:
        return []
    header_names = [str(h).strip() if h is not None else f"col_{i}" for i, h in enumerate(headers)]
    out: list[dict[str, Any]] = []
    for row in rows_iter:
        if all(cell is None or str(cell).strip() == "" for cell in row):
            continue
        out.append({header_names[i]: row[i] if i < len(row) else None for i in range(len(header_names))})
    return out


def load_data_dictionary(wb: openpyxl.Workbook) -> dict[str, dict[str, str]]:
    """Read Data Dictionary sheet and return {sheet_name_norm: {norm_field: actual_column_name}}."""
    dd_sheet_name = next((name for name in wb.sheetnames if _norm(name) == "data_dictionary"), None)
    if not dd_sheet_name:
        raise ValueError("Workbook missing required 'Data Dictionary' sheet")

    rows = _sheet_rows(wb[dd_sheet_name])
    if not rows:
        raise ValueError("'Data Dictionary' sheet is empty")

    mappings: dict[str, dict[str, str]] = {}
    for row in rows:
        norm_row = {_norm(k): v for k, v in row.items()}
        sheet = (
            norm_row.get("sheet")
            or norm_row.get("sheet_name")
            or norm_row.get("table")
            or "customer_master"
        )
        col = (
            norm_row.get("column_name")
            or norm_row.get("field_name")
            or norm_row.get("field")
            or norm_row.get("column")
        )
        if not col:
            continue
        sheet_key = _norm(sheet)
        mappings.setdefault(sheet_key, {})[_norm(col)] = str(col).strip()
    return mappings


def _pick(row: dict[str, Any], dd_map: dict[str, str], *candidates: str) -> Any:
    norm_row = {_norm(k): v for k, v in row.items()}
    for cand in candidates:
        nc = _norm(cand)
        if nc in dd_map:
            actual = _norm(dd_map[nc])
            if actual in norm_row:
                return norm_row[actual]
        if nc in norm_row:
            return norm_row[nc]
    return None


def expected_debit_card_type(account_type: str) -> str:
    for acct_key, card_type in ACCOUNT_TO_DEBIT_CARD.items():
        if acct_key.lower() == account_type.strip().lower():
            return card_type
    raise ValueError(f"Unknown account_type for debit card mapping: {account_type!r}")


def import_workbook(
    excel_path: Path,
    db: Session,
    *,
    strict_counts: bool = True,
    expected_customers: int = 100,
    expected_transactions: int = 1742,
) -> ImportStats:
    wb = openpyxl.load_workbook(excel_path, data_only=True)
    dd = load_data_dictionary(wb)

    cm_name = next((s for s in wb.sheetnames if _norm(s) == "customer_master"), None)
    tx_name = next((s for s in wb.sheetnames if _norm(s) == "last_5_transactions"), None)
    if not cm_name or not tx_name:
        raise ValueError("Workbook must contain 'Customer_Master' and 'Last_5_Transactions' sheets")

    cm_rows = _sheet_rows(wb[cm_name])
    tx_rows = _sheet_rows(wb[tx_name])
    cm_dd = dd.get("customer_master", {})
    tx_dd = dd.get("last_5_transactions", {})

    # Clear existing mock bank tables in FK-safe order
    db.execute(delete(Transaction))
    db.execute(delete(DebitCard))
    db.execute(delete(CreditCard))
    db.execute(delete(Loan))
    db.execute(delete(Deposit))
    db.execute(delete(Account))
    db.execute(delete(Customer))
    db.flush()

    acct_number_to_id: dict[str, str] = {}
    acct_id_to_type: dict[str, str] = {}

    customers_count = 0
    accounts_count = 0
    deposits_count = 0
    loans_count = 0
    debit_cards_count = 0
    credit_cards_count = 0

    for idx, row in enumerate(cm_rows, start=1):
        cif_id = str(_pick(row, cm_dd, "cif_id", "cif") or f"CIF{idx:04d}").strip()
        customer_id = str(_pick(row, cm_dd, "customer_id") or cif_id).strip()
        name = str(_pick(row, cm_dd, "customer_name", "name") or f"Customer {idx}").strip()
        mobile = str(_pick(row, cm_dd, "mobile_number", "mobile", "phone") or "").strip()
        pref_lang = str(_pick(row, cm_dd, "preferred_language", "language") or "en").strip().lower()

        db.add(
            Customer(
                customer_id=customer_id,
                cif_id=cif_id,
                name=name,
                mobile=mobile,
                preferred_language=pref_lang,
            )
        )
        db.flush()
        customers_count += 1

        primary_acct_id: str | None = None
        for slot in (1, 2, 3):
            acct_num = _pick(
                row,
                cm_dd,
                f"acct{slot}_number",
                f"account_{slot}_number",
                f"savings_account_{slot}_number",
                f"acct_{slot}_number",
                f"account_number_{slot}",
            )
            if acct_num is None or str(acct_num).strip() in ("", "-", "NA", "N/A", "None"):
                continue
            acct_num_str = str(acct_num).strip()
            acct_type = str(
                _pick(
                    row,
                    cm_dd,
                    f"acct{slot}_type",
                    f"account_{slot}_type",
                    f"savings_account_{slot}_type",
                    f"acct_{slot}_type",
                    f"account_type_{slot}",
                )
                or "Value"
            ).strip()
            acct_bal = _to_decimal(
                _pick(
                    row,
                    cm_dd,
                    f"acct{slot}_balance",
                    f"account_{slot}_balance",
                    f"savings_account_{slot}_balance",
                    f"acct_{slot}_balance",
                    f"account_balance_{slot}",
                )
            )
            acct_id = f"{customer_id}_acct_{slot}"
            db.add(
                Account(
                    account_id=acct_id,
                    customer_id=customer_id,
                    account_number=acct_num_str,
                    last4=_last4(acct_num_str),
                    account_type=acct_type,
                    balance=acct_bal,
                    status="ACTIVE",
                )
            )
            db.flush()
            acct_number_to_id[acct_num_str] = acct_id
            acct_id_to_type[acct_id] = acct_type
            if primary_acct_id is None:
                primary_acct_id = acct_id
            accounts_count += 1

        # Fixed Deposit
        fd_bal_raw = _pick(row, cm_dd, "fd_balance", "fixed_deposit_balance")
        if fd_bal_raw is not None and _to_decimal(fd_bal_raw) > 0:
            fd_rate = _to_decimal(_pick(row, cm_dd, "fd_interest_rate", "interest_rate"))
            fd_mat = _to_date(_pick(row, cm_dd, "fd_maturity_date", "maturity_date"))
            if fd_mat is None:
                raise ValueError(f"Missing FD maturity date for customer {customer_id}")
            db.add(
                Deposit(
                    deposit_id=f"{customer_id}_fd_1",
                    customer_id=customer_id,
                    balance=_to_decimal(fd_bal_raw),
                    interest_rate=fd_rate,
                    maturity_date=fd_mat,
                )
            )
            deposits_count += 1

        # Loan
        loan_bal_raw = _pick(row, cm_dd, "loan_balance", "loan_outstanding")
        if loan_bal_raw is not None and _to_decimal(loan_bal_raw) > 0:
            emi_amt = _to_decimal(_pick(row, cm_dd, "emi_amount", "loan_emi"))
            emis_paid = _to_int(_pick(row, cm_dd, "emis_paid"))
            emis_left = _to_int(_pick(row, cm_dd, "emis_left"))
            emi_due = _to_date(_pick(row, cm_dd, "emi_due_date", "loan_due_date"))
            if emi_due is None:
                raise ValueError(f"Missing EMI due date for customer {customer_id}")
            db.add(
                Loan(
                    loan_id=f"{customer_id}_loan_1",
                    customer_id=customer_id,
                    outstanding=_to_decimal(loan_bal_raw),
                    emi_amount=emi_amt,
                    emis_paid=emis_paid,
                    emis_left=emis_left,
                    emi_due_date=emi_due,
                )
            )
            loans_count += 1

        # Debit Card
        dc_last4_raw = _pick(row, cm_dd, "debit_card_last4", "debit_card_last_4", "dc_last4")
        if dc_last4_raw is not None and str(dc_last4_raw).strip() not in ("", "-", "NA", "N/A", "None"):
            if primary_acct_id is None:
                raise ValueError(f"Debit card present for {customer_id} with no savings account")
            linked_acct_raw = _pick(row, cm_dd, "debit_card_linked_account")
            linked_acct_id = (
                acct_number_to_id.get(str(linked_acct_raw).strip(), primary_acct_id)
                if linked_acct_raw
                else primary_acct_id
            )
            dc_type_raw = _pick(row, cm_dd, "debit_card_type", "dc_type")
            expected_type = expected_debit_card_type(acct_id_to_type[linked_acct_id])
            dc_type = str(dc_type_raw).strip() if dc_type_raw else expected_type
            if dc_type.lower() != expected_type.lower():
                raise ValueError(
                    f"Debit card type mismatch for {customer_id}: account={acct_id_to_type[linked_acct_id]!r} "
                    f"expects {expected_type!r}, got {dc_type!r}"
                )
            raw_status = str(_pick(row, cm_dd, "debit_card_status") or "ACTIVE").strip().upper()
            block_mode = None
            if "PERM" in raw_status:
                dc_status = "BLOCKED"
                block_mode = "permanent"
            elif "TEMP" in raw_status or "BLOCK" in raw_status:
                dc_status = "BLOCKED"
                block_mode = "temporary"
            else:
                dc_status = raw_status
            db.add(
                DebitCard(
                    card_id=f"{customer_id}_dc_1",
                    customer_id=customer_id,
                    account_id=linked_acct_id,
                    last4=_last4(dc_last4_raw),
                    card_type=expected_type,
                    status=dc_status,
                    block_mode=block_mode,
                    ecom_enabled=_to_bool(_pick(row, cm_dd, "ecom_status", "ecom_enabled", "ecom")),
                    pos_enabled=_to_bool(_pick(row, cm_dd, "pos_status", "pos_enabled", "pos")),
                    atm_enabled=_to_bool(_pick(row, cm_dd, "atm_status", "atm_enabled", "atm")),
                )
            )
            debit_cards_count += 1

        # Credit Card
        cc_last4_raw = _pick(row, cm_dd, "credit_card_last4", "credit_card_last_4", "cc_last4")
        if cc_last4_raw is not None and str(cc_last4_raw).strip() not in ("", "-", "NA", "N/A", "None"):
            cc_due = _to_date(_pick(row, cm_dd, "credit_card_due_date", "cc_due_date", "due_date"))
            cc_bill = _to_date(_pick(row, cm_dd, "credit_card_bill_date", "cc_bill_date", "bill_date"))
            if cc_due is None or cc_bill is None:
                raise ValueError(f"Missing credit card bill/due date for {customer_id}")
            db.add(
                CreditCard(
                    card_id=f"{customer_id}_cc_1",
                    customer_id=customer_id,
                    last4=_last4(cc_last4_raw),
                    card_type=str(_pick(row, cm_dd, "cc_card_type", "credit_card_type", "cc_type") or "Standard").strip(),
                    outstanding=_to_decimal(_pick(row, cm_dd, "credit_card_outstanding", "cc_outstanding")),
                    credit_limit=_to_decimal(_pick(row, cm_dd, "credit_card_limit", "cc_limit", "limit")),
                    due_date=cc_due,
                    bill_date=cc_bill,
                )
            )
            credit_cards_count += 1

    transactions_count = 0
    for row in tx_rows:
        acct_num = str(_pick(row, tx_dd, "account_number", "acct_number") or "").strip()
        if acct_num not in acct_number_to_id:
            raise ValueError(f"Transaction references unknown account_number: {acct_num!r}")
        txn_date = _to_date(_pick(row, tx_dd, "txn_date", "date", "transaction_date"))
        if txn_date is None:
            raise ValueError(f"Transaction missing date for account {acct_num!r}")
        direction_raw = str(_pick(row, tx_dd, "direction", "credit_debit", "type") or "").strip().upper()
        if direction_raw in ("CR", "CREDIT"):
            direction = "CREDIT"
        elif direction_raw in ("DR", "DEBIT"):
            direction = "DEBIT"
        else:
            raise ValueError(f"Invalid transaction direction: {direction_raw!r}")
        db.add(
            Transaction(
                account_id=acct_number_to_id[acct_num],
                txn_date=txn_date,
                description=str(_pick(row, tx_dd, "description", "narration") or "").strip(),
                direction=direction,
                amount=_to_decimal(_pick(row, tx_dd, "amount", "txn_amount")),
            )
        )
        transactions_count += 1

    if strict_counts:
        if customers_count != expected_customers:
            raise ValueError(f"Expected {expected_customers} customers, loaded {customers_count}")
        if transactions_count != expected_transactions:
            raise ValueError(
                f"Expected {expected_transactions} transactions, loaded {transactions_count}"
            )

    db.commit()
    return ImportStats(
        customers=customers_count,
        accounts=accounts_count,
        transactions=transactions_count,
        deposits=deposits_count,
        loans=loans_count,
        debit_cards=debit_cards_count,
        credit_cards=credit_cards_count,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import mock bank Excel workbook.")
    parser.add_argument("excel_path", type=Path, help="Path to the challenge Excel workbook")
    parser.add_argument("--no-strict-counts", action="store_true", help="Skip 100/1742 count assertions")
    args = parser.parse_args(argv)

    if not args.excel_path.exists():
        print(f"ERROR: Excel file not found: {args.excel_path}", file=sys.stderr)
        return 1

    settings = get_settings()
    engine = create_engine(settings.database_url_sync)
    with Session(engine) as session:
        stats = import_workbook(
            args.excel_path,
            session,
            strict_counts=not args.no_strict_counts,
        )
    print(f"Import succeeded: {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
