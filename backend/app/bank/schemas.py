"""Pydantic schemas for the mock bank layer.

Note: Only app/bank/ touches full account_number or internal customer_id.
Responses returned to the gateway/LLM use opaque refs (acct_1, card_1) and last4 only.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel


class CustomerProfileOut(BaseModel):
    name: str
    preferred_language: str
    masked_mobile: str


class AccountOut(BaseModel):
    account_ref: str
    account_type: str
    last4: str
    balance: Decimal
    status: str


class DepositOut(BaseModel):
    deposit_ref: str
    balance: Decimal
    interest_rate: Decimal
    maturity_date: date


class LoanOut(BaseModel):
    loan_ref: str
    outstanding: Decimal
    emi_amount: Decimal
    emis_paid: int
    emis_left: int
    emi_due_date: date


class CreditCardOut(BaseModel):
    card_ref: str
    last4: str
    card_type: str
    outstanding: Decimal
    credit_limit: Decimal
    due_date: date
    bill_date: date


class TransactionOut(BaseModel):
    txn_date: date
    description: str
    direction: Literal["CREDIT", "DEBIT"]
    amount: Decimal


class DebitCardOut(BaseModel):
    card_ref: str
    account_ref: str
    last4: str
    card_type: str
    status: str
    ecom_enabled: bool
    pos_enabled: bool
    atm_enabled: bool
    block_mode: str | None = None


class CardActionResult(BaseModel):
    card_ref: str
    last4: str
    status: str
    block_mode: str | None = None
    ecom_enabled: bool
    pos_enabled: bool
    atm_enabled: bool
