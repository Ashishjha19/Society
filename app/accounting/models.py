"""
Double-entry accounting core schema for SocietyByLaw.

Design notes
------------
- Multi-tenant: every top-level table carries `society_id`, exactly like the
  rest of this app (Bill, Flat, Grievance, etc.) — an accounting engine that
  leaked data across societies would be a much worse bug than a UI one, so
  every query in services.py filters by society_id explicitly.
- `Flat.receivable_ledger_id` (added to app/models.py) links each unit to
  its own individual receivable sub-ledger — the spec's "Members/Flats"
  entity is this app's existing `Flat` model, not a new table, since a flat
  IS the billing/member unit here.
- Money is `Numeric(14, 2)`, never float — floating point cannot be trusted
  for money (see the real balance_due bug fixed earlier in this project's
  history, which was caused by exactly this mistake).
- Double-entry integrity is enforced at TWO layers, deliberately redundant:
    1. Application layer: `services.create_journal_entry()` validates
       sum(debit) == sum(credit) BEFORE any row is written, inside an
       explicit transaction that rolls back on any failure.
    2. Database layer: a CHECK constraint on JournalItem blocks any single
       line from being both a debit and a credit (or neither) at the row
       level, and migrations/db_triggers.sql adds a Postgres trigger that
       independently re-validates the whole entry's balance on commit —
       so even a bug in the application code, or a direct SQL write that
       bypasses the service layer entirely, cannot silently unbalance the
       books.
"""
from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    CheckConstraint, ForeignKey, Numeric, String, Text, UniqueConstraint, Index,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------
class AccountTypeEnum(str, enum.Enum):
    ASSET = "asset"
    LIABILITY = "liability"
    EQUITY = "equity"
    INCOME = "income"
    EXPENSE = "expense"


class JournalStatusEnum(str, enum.Enum):
    DRAFT = "draft"
    POSTED = "posted"
    VOID = "void"


class FundAllocationTypeEnum(str, enum.Enum):
    PERCENTAGE = "percentage"   # % of the base maintenance charge
    FIXED = "fixed"             # flat ₹ amount per bill


# ---------------------------------------------------------------------------
# Chart of Accounts
# ---------------------------------------------------------------------------
class ChartOfAccount(db.Model):
    """
    A ledger account. Supports a parent/child hierarchy so per-member
    receivable sub-ledgers (e.g. "1201-A-101 Ramesh Kulkarni") can roll up
    into a single control account ("1200 Member Receivables Control") for
    trial-balance reporting, matching standard cooperative-society books.
    """
    __tablename__ = "coa_accounts"
    __table_args__ = (
        UniqueConstraint("society_id", "code", name="uq_coa_society_code"),
        Index("ix_coa_society_type", "society_id", "account_type"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    society_id: Mapped[int] = mapped_column(ForeignKey("societies.id"), nullable=False)
    code: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    account_type: Mapped[AccountTypeEnum] = mapped_column(db.Enum(AccountTypeEnum), nullable=False)
    parent_id: Mapped[Optional[int]] = mapped_column(ForeignKey("coa_accounts.id"), nullable=True)
    is_control_account: Mapped[bool] = mapped_column(db.Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(db.Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(default=datetime.utcnow)

    parent: Mapped[Optional["ChartOfAccount"]] = relationship(remote_side=[id], backref="children")
    society = relationship("Society")

    def __repr__(self) -> str:
        return f"<CoA {self.code} {self.name} ({self.account_type.value})>"


# ---------------------------------------------------------------------------
# Journal Entries / Items — the heart of the double-entry system
# ---------------------------------------------------------------------------
class JournalEntry(db.Model):
    __tablename__ = "journal_entries"
    __table_args__ = (
        UniqueConstraint("society_id", "voucher_no", name="uq_journal_society_voucher"),
        Index("ix_journal_society_date", "society_id", "transaction_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    society_id: Mapped[int] = mapped_column(ForeignKey("societies.id"), nullable=False)
    voucher_no: Mapped[str] = mapped_column(String(40), nullable=False)
    transaction_date: Mapped[date] = mapped_column(nullable=False)
    narration: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[JournalStatusEnum] = mapped_column(
        db.Enum(JournalStatusEnum), default=JournalStatusEnum.POSTED, nullable=False
    )
    # Traceability back to the business event that caused this entry
    # (e.g. reference_type="bill", reference_id=<Bill.id>), without a hard
    # FK — the source of a journal entry can be any of several tables.
    reference_type: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    reference_id: Mapped[Optional[int]] = mapped_column(nullable=True)

    created_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=datetime.utcnow)
    posted_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    voided_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    void_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    society = relationship("Society")
    created_by = relationship("User")
    items: Mapped[list["JournalItem"]] = relationship(
        back_populates="journal_entry", cascade="all, delete-orphan", order_by="JournalItem.id"
    )

    @property
    def total_debit(self) -> Decimal:
        return sum((i.debit_amount for i in self.items), Decimal("0.00"))

    @property
    def total_credit(self) -> Decimal:
        return sum((i.credit_amount for i in self.items), Decimal("0.00"))

    @property
    def is_balanced(self) -> bool:
        return self.total_debit == self.total_credit

    def __repr__(self) -> str:
        return f"<JournalEntry {self.voucher_no} {self.transaction_date} {self.status.value}>"


class JournalItem(db.Model):
    """
    One debit OR credit line of a JournalEntry. The CHECK constraint below
    is the database-level half of double-entry enforcement: it makes it
    physically impossible to store a line that is a debit AND a credit
    simultaneously, or a line that is neither (a "null" entry that would
    silently look balanced while carrying no actual value).
    """
    __tablename__ = "journal_items"
    __table_args__ = (
        CheckConstraint(
            "(debit_amount > 0 AND credit_amount = 0) OR (credit_amount > 0 AND debit_amount = 0)",
            name="ck_journal_item_debit_xor_credit",
        ),
        Index("ix_journal_item_account", "ledger_account_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    journal_entry_id: Mapped[int] = mapped_column(ForeignKey("journal_entries.id"), nullable=False)
    ledger_account_id: Mapped[int] = mapped_column(ForeignKey("coa_accounts.id"), nullable=False)
    debit_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal("0.00"), nullable=False)
    credit_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal("0.00"), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    journal_entry: Mapped["JournalEntry"] = relationship(back_populates="items")
    ledger_account: Mapped["ChartOfAccount"] = relationship()

    def __repr__(self) -> str:
        side = f"Dr {self.debit_amount}" if self.debit_amount else f"Cr {self.credit_amount}"
        return f"<JournalItem {self.ledger_account_id} {side}>"


# ---------------------------------------------------------------------------
# Statutory Funds (Sinking Fund, Reserve Fund, Repair Fund, etc.)
# ---------------------------------------------------------------------------
class StatutoryFund(db.Model):
    """
    Maps a named statutory fund (e.g. "Sinking Fund" — mandatory under
    Bye-law 68) to its Equity ledger account, plus the rule used to compute
    each bill's contribution automatically during monthly billing.
    """
    __tablename__ = "statutory_funds"
    __table_args__ = (UniqueConstraint("society_id", "fund_name", name="uq_fund_society_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    society_id: Mapped[int] = mapped_column(ForeignKey("societies.id"), nullable=False)
    fund_name: Mapped[str] = mapped_column(String(120), nullable=False)
    equity_ledger_id: Mapped[int] = mapped_column(ForeignKey("coa_accounts.id"), nullable=False)
    allocation_type: Mapped[FundAllocationTypeEnum] = mapped_column(
        db.Enum(FundAllocationTypeEnum), nullable=False, default=FundAllocationTypeEnum.FIXED
    )
    allocation_value: Mapped[Decimal] = mapped_column(Numeric(10, 4), nullable=False)
    is_active: Mapped[bool] = mapped_column(db.Boolean, default=True)

    equity_ledger: Mapped["ChartOfAccount"] = relationship()
    society = relationship("Society")

    def compute_contribution(self, base_maintenance_charge: Decimal) -> Decimal:
        if self.allocation_type == FundAllocationTypeEnum.FIXED:
            return Decimal(self.allocation_value)
        return (Decimal(base_maintenance_charge) * Decimal(self.allocation_value) / Decimal(100)) \
            .quantize(Decimal("0.01"))


# ---------------------------------------------------------------------------
# Vendors (Accounts Payable sub-ledgers)
# ---------------------------------------------------------------------------
class Vendor(db.Model):
    """A supplier/contractor the society pays (security agency, plumber,
    lift maintenance contractor, etc.) — each gets its own payable
    sub-ledger under the Accounts Payable control account."""
    __tablename__ = "vendors"
    __table_args__ = (UniqueConstraint("society_id", "name", name="uq_vendor_society_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    society_id: Mapped[int] = mapped_column(ForeignKey("societies.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    contact_phone: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    payable_ledger_id: Mapped[Optional[int]] = mapped_column(ForeignKey("coa_accounts.id"), nullable=True)
    is_active: Mapped[bool] = mapped_column(db.Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(default=datetime.utcnow)

    payable_ledger: Mapped[Optional["ChartOfAccount"]] = relationship()
    society = relationship("Society")


# ---------------------------------------------------------------------------
# Per-society voucher numbering — a dedicated counter row avoids the
# classic "SELECT MAX(id)+1" race condition under concurrent requests.
# ---------------------------------------------------------------------------
class VoucherSequence(db.Model):
    __tablename__ = "voucher_sequences"
    __table_args__ = (UniqueConstraint("society_id", "fiscal_year", "prefix", name="uq_voucher_seq"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    society_id: Mapped[int] = mapped_column(ForeignKey("societies.id"), nullable=False)
    fiscal_year: Mapped[int] = mapped_column(nullable=False)
    prefix: Mapped[str] = mapped_column(String(10), nullable=False, default="JV")
    last_number: Mapped[int] = mapped_column(default=0, nullable=False)
