"""Mock bank service acting as the simulated core banking system.

Maps internal DB IDs (customer_id, account_id, card_id) to per-customer
opaque refs (acct_1, card_1, loan_1, fd_1) so the LLM never sees real IDs
or full account/card numbers.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bank.schemas import (
    AccountOut,
    CardActionResult,
    CreditCardOut,
    CustomerProfileOut,
    DebitCardOut,
    DepositOut,
    LoanOut,
    TransactionOut,
)
from app.db.models import (
    Account,
    CreditCard,
    Customer,
    DebitCard,
    Deposit,
    Loan,
    Transaction,
)
from app.policy.masking import mask_last4, mask_mobile


class BankNotFoundError(Exception):
    """Raised when a customer or opaque ref does not exist for that customer."""


class BankPolicyError(Exception):
    """Raised when a bank-level business rule rejects the operation."""


class MockBankService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def find_customer_by_mobile(self, mobile: str) -> Customer | None:
        digits = "".join(ch for ch in mobile if ch.isdigit())[-10:]
        result = await self.db.scalars(select(Customer))
        for cust in result:
            cust_digits = "".join(ch for ch in cust.mobile if ch.isdigit())[-10:]
            if cust_digits and cust_digits == digits:
                return cust
        return None

    async def get_customer_profile(self, customer_id: str) -> CustomerProfileOut:
        cust = await self.db.scalar(select(Customer).where(Customer.customer_id == customer_id))
        if cust is None:
            raise BankNotFoundError("Customer not found")
        return CustomerProfileOut(
            name=cust.name,
            preferred_language=cust.preferred_language,
            masked_mobile=mask_mobile(cust.mobile),
        )

    async def _ordered_accounts(self, customer_id: str) -> list[Account]:
        rows = await self.db.scalars(
            select(Account)
            .where(Account.customer_id == customer_id)
            .order_by(Account.account_id)
        )
        return list(rows)

    async def _ordered_debit_cards(self, customer_id: str) -> list[DebitCard]:
        rows = await self.db.scalars(
            select(DebitCard)
            .where(DebitCard.customer_id == customer_id)
            .order_by(DebitCard.card_id)
        )
        return list(rows)

    async def resolve_account_ref(self, customer_id: str, account_ref: str) -> Account:
        accounts = await self._ordered_accounts(customer_id)
        for idx, acct in enumerate(accounts, start=1):
            if f"acct_{idx}" == account_ref:
                return acct
        raise BankNotFoundError(f"Unknown account_ref {account_ref!r} for customer")

    async def resolve_debit_card_ref(self, customer_id: str, card_ref: str) -> DebitCard:
        cards = await self._ordered_debit_cards(customer_id)
        for idx, card in enumerate(cards, start=1):
            if f"card_{idx}" == card_ref:
                return card
        raise BankNotFoundError(f"Unknown card_ref {card_ref!r} for customer")

    async def get_accounts(self, customer_id: str) -> list[AccountOut]:
        accounts = await self._ordered_accounts(customer_id)
        return [
            AccountOut(
                account_ref=f"acct_{idx}",
                account_type=acct.account_type,
                last4=mask_last4(acct.last4),
                balance=acct.balance,
                status=acct.status,
            )
            for idx, acct in enumerate(accounts, start=1)
        ]

    async def get_fd_details(self, customer_id: str) -> list[DepositOut]:
        rows = await self.db.scalars(
            select(Deposit)
            .where(Deposit.customer_id == customer_id)
            .order_by(Deposit.deposit_id)
        )
        return [
            DepositOut(
                deposit_ref=f"fd_{idx}",
                balance=dep.balance,
                interest_rate=dep.interest_rate,
                maturity_date=dep.maturity_date,
            )
            for idx, dep in enumerate(rows, start=1)
        ]

    async def get_loan_details(self, customer_id: str) -> list[LoanOut]:
        rows = await self.db.scalars(
            select(Loan).where(Loan.customer_id == customer_id).order_by(Loan.loan_id)
        )
        return [
            LoanOut(
                loan_ref=f"loan_{idx}",
                outstanding=loan.outstanding,
                emi_amount=loan.emi_amount,
                emis_paid=loan.emis_paid,
                emis_left=loan.emis_left,
                emi_due_date=loan.emi_due_date,
            )
            for idx, loan in enumerate(rows, start=1)
        ]

    async def get_credit_card(self, customer_id: str) -> list[CreditCardOut]:
        rows = await self.db.scalars(
            select(CreditCard)
            .where(CreditCard.customer_id == customer_id)
            .order_by(CreditCard.card_id)
        )
        return [
            CreditCardOut(
                card_ref=f"cc_{idx}",
                last4=mask_last4(cc.last4),
                card_type=cc.card_type,
                outstanding=cc.outstanding,
                credit_limit=cc.credit_limit,
                due_date=cc.due_date,
                bill_date=cc.bill_date,
            )
            for idx, cc in enumerate(rows, start=1)
        ]

    async def get_recent_transactions(
        self, customer_id: str, account_ref: str, limit: int = 5
    ) -> list[TransactionOut]:
        acct = await self.resolve_account_ref(customer_id, account_ref)
        safe_limit = max(1, min(limit, 20))
        rows = await self.db.scalars(
            select(Transaction)
            .where(Transaction.account_id == acct.account_id)
            .order_by(Transaction.txn_date.desc(), Transaction.txn_id.desc())
            .limit(safe_limit)
        )
        return [
            TransactionOut(
                txn_date=tx.txn_date,
                description=tx.description,
                direction=tx.direction,  # type: ignore[arg-type]
                amount=tx.amount,
            )
            for tx in rows
        ]

    async def get_debit_card_status(
        self, customer_id: str, card_ref: str | None = None
    ) -> list[DebitCardOut]:
        accounts = await self._ordered_accounts(customer_id)
        acct_id_to_ref = {acct.account_id: f"acct_{i}" for i, acct in enumerate(accounts, start=1)}
        cards = await self._ordered_debit_cards(customer_id)

        out: list[DebitCardOut] = []
        for idx, card in enumerate(cards, start=1):
            ref = f"card_{idx}"
            if card_ref is not None and ref != card_ref:
                continue
            out.append(
                DebitCardOut(
                    card_ref=ref,
                    account_ref=acct_id_to_ref.get(card.account_id, "acct_1"),
                    last4=mask_last4(card.last4),
                    card_type=card.card_type,
                    status=card.status,
                    ecom_enabled=card.ecom_enabled,
                    pos_enabled=card.pos_enabled,
                    atm_enabled=card.atm_enabled,
                    block_mode=card.block_mode,
                )
            )
        if card_ref is not None and not out:
            raise BankNotFoundError(f"Unknown card_ref {card_ref!r} for customer")
        return out

    async def block_debit_card(
        self, customer_id: str, card_ref: str, mode: str
    ) -> CardActionResult:
        if mode not in ("temporary", "permanent"):
            raise BankPolicyError(f"Invalid block mode: {mode!r}")
        card = await self.resolve_debit_card_ref(customer_id, card_ref)
        if card.status == "BLOCKED" and card.block_mode == "permanent":
            raise BankPolicyError("Debit card is already permanently blocked")

        card.status = "BLOCKED"
        card.block_mode = mode
        if mode == "permanent":
            card.ecom_enabled = False
            card.pos_enabled = False
            card.atm_enabled = False
        await self.db.flush()

        return CardActionResult(
            card_ref=card_ref,
            last4=mask_last4(card.last4),
            status=card.status,
            block_mode=card.block_mode,
            ecom_enabled=card.ecom_enabled,
            pos_enabled=card.pos_enabled,
            atm_enabled=card.atm_enabled,
        )

    async def update_channel_control(
        self, customer_id: str, card_ref: str, channel: str, enabled: bool
    ) -> CardActionResult:
        if channel not in ("ecom", "pos", "atm"):
            raise BankPolicyError(f"Invalid channel: {channel!r}")
        card = await self.resolve_debit_card_ref(customer_id, card_ref)
        if card.status == "BLOCKED" and card.block_mode == "permanent":
            raise BankPolicyError("Cannot change channels on a permanently blocked card")

        if channel == "ecom":
            card.ecom_enabled = enabled
        elif channel == "pos":
            card.pos_enabled = enabled
        elif channel == "atm":
            card.atm_enabled = enabled
        await self.db.flush()

        return CardActionResult(
            card_ref=card_ref,
            last4=mask_last4(card.last4),
            status=card.status,
            block_mode=card.block_mode,
            ecom_enabled=card.ecom_enabled,
            pos_enabled=card.pos_enabled,
            atm_enabled=card.atm_enabled,
        )
