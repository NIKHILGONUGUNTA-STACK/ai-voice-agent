from datetime import date
from pathlib import Path

import openpyxl
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.bank.import_data import ACCOUNT_TO_DEBIT_CARD, expected_debit_card_type, import_workbook
from app.db.models import Account, CreditCard, Customer, DebitCard, Deposit, Loan, Transaction


def _build_sample_workbook(path: Path, *, bad_card_type: bool = False, bad_tx_acct: bool = False) -> None:
    wb = openpyxl.Workbook()
    dd = wb.active
    dd.title = "Data Dictionary"
    dd.append(["Sheet", "Column Name", "Description"])
    for col in [
        "CIF_ID",
        "Customer_Name",
        "Mobile_Number",
        "Preferred_Language",
        "Account_1_Number",
        "Account_1_Type",
        "Account_1_Balance",
        "Account_2_Number",
        "Account_2_Type",
        "Account_2_Balance",
        "Debit_Card_Last4",
        "Debit_Card_Type",
        "ECOM_Status",
        "POS_Status",
        "ATM_Status",
    ]:
        dd.append(["Customer_Master", col, "desc"])
    for col in ["Account_Number", "Txn_Date", "Description", "Credit_Debit", "Amount"]:
        dd.append(["Last_5_Transactions", col, "desc"])

    cm = wb.create_sheet("Customer_Master")
    cm.append([
        "CIF_ID",
        "Customer_Name",
        "Mobile_Number",
        "Preferred_Language",
        "Account_1_Number",
        "Account_1_Type",
        "Account_1_Balance",
        "Account_2_Number",
        "Account_2_Type",
        "Account_2_Balance",
        "Debit_Card_Last4",
        "Debit_Card_Type",
        "ECOM_Status",
        "POS_Status",
        "ATM_Status",
    ])
    cm.append([
        "CIF0001",
        "Asha Sharma",
        "9876543210",
        "hi",
        "100000001234",
        "Digital",
        "45200.50",
        "100000005678",
        "Royale",
        "120000.00",
        "9988",
        "Visa Gold" if bad_card_type else "RuPay Platinum",
        "Enabled",
        "Enabled",
        "Disabled",
    ])

    tx = wb.create_sheet("Last_5_Transactions")
    tx.append(["Account_Number", "Txn_Date", "Description", "Credit_Debit", "Amount"])
    tx.append([
        "999999999999" if bad_tx_acct else "100000001234",
        date(2026, 4, 20),
        "UPI Payment",
        "DEBIT",
        "500.00",
    ])
    wb.save(path)


def _sqlite_session() -> Session:
    engine = create_engine("sqlite:///:memory:")
    for tbl in [
        Customer.__table__,
        Account.__table__,
        Deposit.__table__,
        Loan.__table__,
        DebitCard.__table__,
        CreditCard.__table__,
        Transaction.__table__,
    ]:
        tbl.create(engine)
    return Session(engine)


def test_account_to_debit_card_mapping():
    assert expected_debit_card_type("BSBDA") == "RuPay Classic"
    assert expected_debit_card_type("Vikaas") == "RuPay Classic"
    assert expected_debit_card_type("Digital") == "RuPay Platinum"
    assert expected_debit_card_type("Value") == "Visa Gold"
    assert expected_debit_card_type("Platinum") == "Platinum Debit Card"
    assert expected_debit_card_type("Royale") == "Royale Debit Card"
    assert len(ACCOUNT_TO_DEBIT_CARD) == 6


def test_import_workbook_success(tmp_path: Path):
    xlsx = tmp_path / "mock_bank.xlsx"
    _build_sample_workbook(xlsx)
    db = _sqlite_session()

    stats = import_workbook(xlsx, db, strict_counts=False)
    assert stats.customers == 1
    assert stats.accounts == 2
    assert stats.debit_cards == 1
    assert stats.transactions == 1

    dc = db.scalar(select(DebitCard))
    assert dc is not None
    assert dc.card_type == "RuPay Platinum"
    assert dc.ecom_enabled is True
    assert dc.atm_enabled is False


def test_import_rejects_mismatched_debit_card_type(tmp_path: Path):
    xlsx = tmp_path / "bad_card.xlsx"
    _build_sample_workbook(xlsx, bad_card_type=True)
    db = _sqlite_session()

    with pytest.raises(ValueError, match="Debit card type mismatch"):
        import_workbook(xlsx, db, strict_counts=False)


def test_import_rejects_unknown_transaction_account(tmp_path: Path):
    xlsx = tmp_path / "bad_tx.xlsx"
    _build_sample_workbook(xlsx, bad_tx_acct=True)
    db = _sqlite_session()

    with pytest.raises(ValueError, match="unknown account_number"):
        import_workbook(xlsx, db, strict_counts=False)


def test_generated_synthetic_workbook_strict_import():
    xlsx = Path(__file__).resolve().parents[2] / "data" / "raw" / "Inbound_Voice_Agent_Dummy_Data.xlsx"
    assert xlsx.exists()
    db = _sqlite_session()
    stats = import_workbook(xlsx, db, strict_counts=True)
    assert stats.customers == 100
    assert stats.transactions == 1742
    assert stats.debit_cards == 100
    assert stats.accounts >= 100
