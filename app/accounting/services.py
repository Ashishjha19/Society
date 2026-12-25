"""
Accounting service layer.

Every public function here is the ONLY sanctioned way to write to the
ledger — routes, CLI commands, and other services must never construct a
JournalEntry/JournalItem directly. That's what makes the double-entry
guarantee actually enforceable: there's exactly one code path where
balance validation happens.

Transaction model
------------------
`create_journal_entry(..., commit=True)` is atomic on its own: it either
fully commits, or raises and leaves nothing behind (ROLLBACK). For a
*batch* operation like monthly billing across many flats, we want the
opposite guarantee — if flat #37 of 50 fails, none of the other 49 should
be silently posted, since a partially-billed month is exactly the kind of
inconsistency that makes society accounts impossible to reconcile. So
batch callers pass commit=False for each entry (which flushes but doesn't
commit) and issue ONE db.session.commit() / db.session.rollback() around
the whole loop themselves — see post_monthly_billing() below for the
canonical example.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Optional

from app.extensions import db
from app.accounting.models import (
    AccountTypeEnum, ChartOfAccount, FundAllocationTypeEnum, JournalEntry, JournalItem,
    JournalStatusEnum, StatutoryFund, Vendor, VoucherSequence,
)
from app.accounting.exceptions import (
    InvalidJournalLineError, LedgerAccountNotFoundError, UnbalancedJournalEntryError,
)
from app.models import Flat


@dataclass
class JournalLine:
    """One proposed debit or credit line, before it becomes a JournalItem
    row. Exactly one of `debit` / `credit` must be > 0."""
    ledger_account_id: int
    debit: Decimal = field(default_factory=lambda: Decimal("0.00"))
    credit: Decimal = field(default_factory=lambda: Decimal("0.00"))
    description: Optional[str] = None


@dataclass
class BillingResult:
    flat_id: int
    voucher_no: str
    total_amount: Decimal
    advance_applied: Decimal = Decimal("0.00")


# ---------------------------------------------------------------------------
# Core primitive: the ONLY function that writes JournalEntry/JournalItem rows
# ---------------------------------------------------------------------------
def create_journal_entry(
    *,
    society_id: int,
    transaction_date: date,
    narration: str,
    lines: list[JournalLine],
    created_by_id: Optional[int] = None,
    reference_type: Optional[str] = None,
    reference_id: Optional[int] = None,
    commit: bool = True,
) -> JournalEntry:
    """
    Validates and writes one balanced journal entry.

    Validation happens BEFORE any row is written (fail fast, no partial
    state to clean up):
      1. Every line has exactly one of debit/credit > 0 (never both, never
         neither, never negative) -> InvalidJournalLineError.
      2. Every referenced ledger account exists and belongs to this society
         -> LedgerAccountNotFoundError (catches cross-tenant bugs).
      3. sum(debit) == sum(credit) -> UnbalancedJournalEntryError.

    Transaction: BEGIN is implicit (SQLAlchemy's session auto-begins on
    first use). We explicitly COMMIT on success or ROLLBACK on any
    exception — nothing is left half-written either way. Pass
    commit=False to fold this entry into a larger caller-managed
    transaction (see post_monthly_billing).
    """
    if not lines:
        raise InvalidJournalLineError("A journal entry needs at least one line.")

    total_debit = Decimal("0.00")
    total_credit = Decimal("0.00")
    account_ids = set()

    for line in lines:
        debit = Decimal(line.debit or 0)
        credit = Decimal(line.credit or 0)
        if debit < 0 or credit < 0:
            raise InvalidJournalLineError(f"Negative amounts are not allowed (account {line.ledger_account_id}).")
        if (debit > 0) == (credit > 0):  # both zero, or both non-zero — either way, invalid
            raise InvalidJournalLineError(
                f"Line for account {line.ledger_account_id} must be EITHER a debit OR a credit, not both/neither "
                f"(debit={debit}, credit={credit})."
            )
        total_debit += debit
        total_credit += credit
        account_ids.add(line.ledger_account_id)

    # Every ledger referenced must actually exist and belong to this society —
    # a cross-tenant or typo'd ledger id is a bug, and we'd rather raise now
    # than silently post to the wrong society's books.
    found = (ChartOfAccount.query
             .filter(ChartOfAccount.id.in_(account_ids), ChartOfAccount.society_id == society_id)
             .count())
    if found != len(account_ids):
        raise LedgerAccountNotFoundError(
            f"One or more ledger accounts in this entry don't exist in society {society_id}."
        )

    if total_debit != total_credit:
        raise UnbalancedJournalEntryError(total_debit, total_credit)

    try:
        voucher_no = _next_voucher_no(society_id, transaction_date)
        entry = JournalEntry(
            society_id=society_id,
            voucher_no=voucher_no,
            transaction_date=transaction_date,
            narration=narration,
            status=JournalStatusEnum.POSTED,
            reference_type=reference_type,
            reference_id=reference_id,
            created_by_id=created_by_id,
        )
        db.session.add(entry)
        db.session.flush()  # assigns entry.id without committing

        for line in lines:
            db.session.add(JournalItem(
                journal_entry_id=entry.id,
                ledger_account_id=line.ledger_account_id,
                debit_amount=Decimal(line.debit or 0),
                credit_amount=Decimal(line.credit or 0),
                description=line.description,
            ))

        if commit:
            db.session.commit()
        else:
            db.session.flush()  # visible to subsequent reads in this same transaction, not yet durable
        return entry
    except Exception:
        db.session.rollback()
        raise


def _next_voucher_no(society_id: int, transaction_date: date, prefix: str = "JV") -> str:
    """Atomic-ish per-society voucher counter. Uses a dedicated row (not
    SELECT MAX(id)+1, which races under concurrent requests) and locks that
    row on databases that support SELECT ... FOR UPDATE (Postgres in
    production); SQLite — used only in local dev — has no row-level
    locking, but serializes all writers at the file level anyway, so this
    remains correct there too."""
    fiscal_year = transaction_date.year
    query = VoucherSequence.query.filter_by(society_id=society_id, fiscal_year=fiscal_year, prefix=prefix)
    try:
        seq = query.with_for_update().first()
    except Exception:
        seq = query.first()  # dialect doesn't support FOR UPDATE (e.g. SQLite) — safe no-op fallback

    if seq is None:
        seq = VoucherSequence(society_id=society_id, fiscal_year=fiscal_year, prefix=prefix, last_number=0)
        db.session.add(seq)
        db.session.flush()

    seq.last_number += 1
    db.session.flush()
    return f"{prefix}-{fiscal_year}-{seq.last_number:06d}"


def get_ledger_balance(ledger_account_id: int) -> Decimal:
    """Debit-normal balance convention: positive = net debit balance
    (e.g. an amount a member still owes on their receivable ledger),
    negative = net credit balance (e.g. a credit/advance sitting on a
    liability ledger). Callers on liability/equity/income ledgers should
    negate this if they want the conventional credit-positive reading."""
    result = (
        db.session.query(
            db.func.coalesce(db.func.sum(JournalItem.debit_amount), 0)
            - db.func.coalesce(db.func.sum(JournalItem.credit_amount), 0)
        )
        .filter(JournalItem.ledger_account_id == ledger_account_id)
        .scalar()
    )
    return Decimal(result or 0)


# ---------------------------------------------------------------------------
# Chart of Accounts helpers
# ---------------------------------------------------------------------------
def get_or_create_control_account(
    society_id: int, code: str, name: str, account_type: AccountTypeEnum
) -> ChartOfAccount:
    """Idempotently fetches (or provisions) a top-level control account,
    e.g. '1000 Society Bank Account' or '4000 Maintenance Income'."""
    acct = ChartOfAccount.query.filter_by(society_id=society_id, code=code).first()
    if acct is None:
        acct = ChartOfAccount(
            society_id=society_id, code=code, name=name, account_type=account_type, is_control_account=True
        )
        db.session.add(acct)
        db.session.flush()
    return acct


def get_or_create_member_ledgers(flat: Flat) -> tuple[int, int]:
    """Lazily provisions this flat's individual Receivable (asset) and
    Advance (liability) sub-ledgers under the society's control accounts,
    the first time they're needed. Returns (receivable_ledger_id, advance_ledger_id)."""
    changed = False

    if not flat.receivable_ledger_id:
        control = get_or_create_control_account(
            flat.society_id, "1200", "Member Receivables Control", AccountTypeEnum.ASSET
        )
        acct = ChartOfAccount(
            society_id=flat.society_id, code=f"1200-{flat.id}",
            name=f"{flat.display_name} Receivable", account_type=AccountTypeEnum.ASSET,
            parent_id=control.id,
        )
        db.session.add(acct)
        db.session.flush()
        flat.receivable_ledger_id = acct.id
        changed = True

    if not flat.advance_ledger_id:
        control = get_or_create_control_account(
            flat.society_id, "2400", "Advance Maintenance Received", AccountTypeEnum.LIABILITY
        )
        acct = ChartOfAccount(
            society_id=flat.society_id, code=f"2400-{flat.id}",
            name=f"{flat.display_name} Advance", account_type=AccountTypeEnum.LIABILITY,
            parent_id=control.id,
        )
        db.session.add(acct)
        db.session.flush()
        flat.advance_ledger_id = acct.id
        changed = True

    if changed:
        db.session.flush()
    return flat.receivable_ledger_id, flat.advance_ledger_id


def get_or_create_sinking_fund(society_id: int, default_contribution: Decimal) -> StatutoryFund:
    fund = StatutoryFund.query.filter_by(society_id=society_id, fund_name="Sinking Fund").first()
    if fund is None:
        equity = get_or_create_control_account(society_id, "3100", "Sinking Fund", AccountTypeEnum.EQUITY)
        fund = StatutoryFund(
            society_id=society_id, fund_name="Sinking Fund", equity_ledger_id=equity.id,
            allocation_type=FundAllocationTypeEnum.FIXED, allocation_value=default_contribution,
        )
        db.session.add(fund)
        db.session.flush()
    return fund


# ---------------------------------------------------------------------------
# A. Automated Monthly Billing (the Income Loop)
# ---------------------------------------------------------------------------
def post_monthly_billing(
    *,
    society_id: int,
    flat_ids: list[int],
    maintenance_charge: Decimal,
    sinking_fund_contribution: Decimal,
    non_occupancy_charge: Decimal = Decimal("0.00"),
    transaction_date: Optional[date] = None,
    created_by_id: Optional[int] = None,
) -> list[BillingResult]:
    """
    Generates one balanced Journal Entry per flat:
      Dr  Member's Individual Receivable Account      (total bill amount)
      Cr  General Maintenance Income Account           (maintenance_charge)
      Cr  Sinking Fund (Equity Ledger)                 (sinking_fund_contribution)
      Cr  Non-Occupancy Charges Income                 (only for is_occupied=False flats)

    If the member is carrying a credit balance on their Advance ledger
    (from a prior overpayment — see record_member_payment), it's
    automatically drawn down against this bill first, via an extra
    balanced Dr Advance / Cr Receivable pair within the same entry.

    The ENTIRE batch is one database transaction: if any single flat fails
    (bad flat id, unbalanced computation, etc.) the whole batch rolls back
    and NO flat in this run gets billed — a half-billed month is worse
    than a delayed one.
    """
    transaction_date = transaction_date or date.today()
    maintenance_charge = Decimal(maintenance_charge)
    sinking_fund_contribution = Decimal(sinking_fund_contribution)
    non_occupancy_charge = Decimal(non_occupancy_charge)

    income_ledger = get_or_create_control_account(society_id, "4000", "Maintenance Income", AccountTypeEnum.INCOME)
    noc_income_ledger = get_or_create_control_account(
        society_id, "4010", "Non-Occupancy Charges Income", AccountTypeEnum.INCOME
    )
    sinking_fund = get_or_create_sinking_fund(society_id, sinking_fund_contribution)

    results: list[BillingResult] = []
    try:
        for flat_id in flat_ids:
            flat = Flat.query.filter_by(id=flat_id, society_id=society_id).first()
            if flat is None:
                raise LedgerAccountNotFoundError(f"Flat {flat_id} not found in society {society_id}.")

            receivable_id, advance_id = get_or_create_member_ledgers(flat)

            noc_amount = non_occupancy_charge if not flat.is_occupied else Decimal("0.00")
            total_amount = (maintenance_charge + sinking_fund_contribution + noc_amount).quantize(Decimal("0.01"))

            # Draw down any existing advance credit balance against this bill.
            advance_credit_balance = -get_ledger_balance(advance_id)  # liability ledger is credit-normal
            draw_down = min(advance_credit_balance, total_amount) if advance_credit_balance > 0 else Decimal("0.00")

            lines = [
                JournalLine(receivable_id, debit=total_amount,
                            description=f"Monthly bill — {flat.display_name}"),
                JournalLine(income_ledger.id, credit=maintenance_charge, description="Maintenance income"),
                JournalLine(sinking_fund.equity_ledger_id, credit=sinking_fund_contribution,
                            description="Sinking fund contribution"),
            ]
            if noc_amount > 0:
                lines.append(JournalLine(noc_income_ledger.id, credit=noc_amount,
                                          description="Non-occupancy charge"))
            if draw_down > 0:
                lines.append(JournalLine(advance_id, debit=draw_down, description="Advance applied to this bill"))
                lines.append(JournalLine(receivable_id, credit=draw_down, description="Advance applied to this bill"))

            entry = create_journal_entry(
                society_id=society_id,
                transaction_date=transaction_date,
                narration=f"Monthly maintenance bill — {flat.display_name} — {transaction_date.strftime('%B %Y')}",
                lines=lines,
                created_by_id=created_by_id,
                reference_type="monthly_billing",
                reference_id=flat.id,
                commit=False,  # batched — see the single commit() below
            )
            results.append(BillingResult(
                flat_id=flat.id, voucher_no=entry.voucher_no,
                total_amount=total_amount - draw_down, advance_applied=draw_down,
            ))

        db.session.commit()  # COMMIT — the whole batch succeeds together
    except Exception:
        db.session.rollback()  # ROLLBACK — undoes every entry added so far in this batch
        raise

    return results


# ---------------------------------------------------------------------------
# B. Member Payment Receipt (the Collection Loop)
# ---------------------------------------------------------------------------
def record_member_payment(
    *,
    society_id: int,
    flat_id: int,
    payment_amount: Decimal,
    payment_date: date,
    reference_no: str,
    bank_ledger_code: str = "1000",
    created_by_id: Optional[int] = None,
    commit: bool = True,
) -> JournalEntry:
    """
    Dr  Society Bank Account Ledger        (payment_amount)
    Cr  Member's Individual Receivable      (up to their outstanding balance)
    Cr  Advance Maintenance (Liability)     (any excess beyond what's owed)

    A member paying more than they currently owe doesn't create a negative
    receivable — the excess is routed to their personal Advance ledger,
    which post_monthly_billing() automatically draws down against future
    bills.
    """
    flat = Flat.query.filter_by(id=flat_id, society_id=society_id).first()
    if flat is None:
        raise LedgerAccountNotFoundError(f"Flat {flat_id} not found in society {society_id}.")

    payment_amount = Decimal(payment_amount)
    if payment_amount <= 0:
        raise InvalidJournalLineError("Payment amount must be greater than zero.")

    receivable_id, advance_id = get_or_create_member_ledgers(flat)
    bank_ledger = get_or_create_control_account(society_id, bank_ledger_code, "Society Bank Account", AccountTypeEnum.ASSET)

    outstanding = max(get_ledger_balance(receivable_id), Decimal("0.00"))
    applied_to_receivable = min(payment_amount, outstanding)
    excess = payment_amount - applied_to_receivable

    lines = [JournalLine(bank_ledger.id, debit=payment_amount, description=f"Payment received — {reference_no}")]
    if applied_to_receivable > 0:
        lines.append(JournalLine(receivable_id, credit=applied_to_receivable,
                                  description=f"Payment applied — {reference_no}"))
    if excess > 0:
        lines.append(JournalLine(advance_id, credit=excess, description=f"Advance maintenance — {reference_no}"))

    return create_journal_entry(
        society_id=society_id,
        transaction_date=payment_date,
        narration=f"Payment received from {flat.display_name} (Ref: {reference_no})",
        lines=lines,
        created_by_id=created_by_id,
        reference_type="member_payment",
        reference_id=flat.id,
        commit=commit,
    )


# ---------------------------------------------------------------------------
# C. Expense & Vendor Management
# ---------------------------------------------------------------------------
def record_vendor_expense(
    *,
    society_id: int,
    vendor_id: int,
    expense_ledger_id: int,
    bill_amount: Decimal,
    transaction_date: date,
    narration: str,
    created_by_id: Optional[int] = None,
    reference_no: Optional[str] = None,
) -> JournalEntry:
    """
    Dr  Specific Expense Account            (bill_amount)
    Cr  Vendor Outstanding / Accounts Payable Ledger
    """
    vendor = Vendor.query.filter_by(id=vendor_id, society_id=society_id).first()
    if vendor is None:
        raise LedgerAccountNotFoundError(f"Vendor {vendor_id} not found in society {society_id}.")

    expense_ledger = ChartOfAccount.query.filter_by(id=expense_ledger_id, society_id=society_id).first()
    if expense_ledger is None:
        raise LedgerAccountNotFoundError(f"Expense ledger {expense_ledger_id} not found in society {society_id}.")

    if not vendor.payable_ledger_id:
        control = get_or_create_control_account(society_id, "2000", "Accounts Payable Control", AccountTypeEnum.LIABILITY)
        payable = ChartOfAccount(
            society_id=society_id, code=f"2000-{vendor.id}", name=f"{vendor.name} Payable",
            account_type=AccountTypeEnum.LIABILITY, parent_id=control.id,
        )
        db.session.add(payable)
        db.session.flush()
        vendor.payable_ledger_id = payable.id
        db.session.flush()

    bill_amount = Decimal(bill_amount)
    if bill_amount <= 0:
        raise InvalidJournalLineError("Bill amount must be greater than zero.")

    lines = [
        JournalLine(expense_ledger_id, debit=bill_amount, description=narration),
        JournalLine(vendor.payable_ledger_id, credit=bill_amount,
                    description=(reference_no or vendor.name)),
    ]
    return create_journal_entry(
        society_id=society_id,
        transaction_date=transaction_date,
        narration=narration,
        lines=lines,
        created_by_id=created_by_id,
        reference_type="vendor_expense",
        reference_id=vendor.id,
        commit=True,
    )


def record_vendor_payment(
    *,
    society_id: int,
    vendor_id: int,
    payment_amount: Decimal,
    payment_date: date,
    bank_ledger_code: str = "1000",
    created_by_id: Optional[int] = None,
    reference_no: Optional[str] = None,
) -> JournalEntry:
    """Companion to record_vendor_expense — completes the AP cycle:
      Dr  Vendor Outstanding / Accounts Payable Ledger
      Cr  Society Bank Account Ledger
    """
    vendor = Vendor.query.filter_by(id=vendor_id, society_id=society_id).first()
    if vendor is None or not vendor.payable_ledger_id:
        raise LedgerAccountNotFoundError(
            f"Vendor {vendor_id} has no payable balance yet — record an expense for them first."
        )
    payment_amount = Decimal(payment_amount)
    if payment_amount <= 0:
        raise InvalidJournalLineError("Payment amount must be greater than zero.")

    bank_ledger = get_or_create_control_account(society_id, bank_ledger_code, "Society Bank Account", AccountTypeEnum.ASSET)
    lines = [
        JournalLine(vendor.payable_ledger_id, debit=payment_amount, description=f"Payment to {vendor.name}"),
        JournalLine(bank_ledger.id, credit=payment_amount, description=reference_no or ""),
    ]
    return create_journal_entry(
        society_id=society_id,
        transaction_date=payment_date,
        narration=f"Payment to vendor {vendor.name}" + (f" (Ref: {reference_no})" if reference_no else ""),
        lines=lines,
        created_by_id=created_by_id,
        reference_type="vendor_payment",
        reference_id=vendor.id,
        commit=True,
    )


# ---------------------------------------------------------------------------
# Reporting helper (not in the original spec, but the natural way to prove
# the whole engine is actually balanced — used heavily in testing below)
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Syncing the EXISTING simple Bill/Payment system into the ledger
# ---------------------------------------------------------------------------
# These functions take an ALREADY-COMPUTED Bill row (from the original
# billing engine) and post a journal entry using its exact stored amounts,
# so the ledger and the bill can never drift apart.
#
# Why arrears_amount is deliberately NOT journaled: Bill.arrears_amount is
# the carried-forward balance of PRIOR bills, folded into the new total
# purely for display on the PDF. Those amounts were already debited to the
# member's receivable ledger when their own bills were posted; journaling
# them again would double-count the debt. The receivable ledger's running
# balance already IS the arrears.
def _get_or_create_named_income_or_fund_ledger(society_id: int, rule_name: str) -> int:
    """Breakage line item -> ledger id. A StatutoryFund with that exact
    name (e.g. 'Sinking Fund') is credited to its Equity ledger; anything
    else gets an auto-provisioned Income sub-ledger."""
    fund = StatutoryFund.query.filter_by(society_id=society_id, fund_name=rule_name).first()
    if fund:
        return fund.equity_ledger_id
    control = get_or_create_control_account(society_id, "4000", "Maintenance Income", AccountTypeEnum.INCOME)
    slug = "".join(ch for ch in rule_name if ch.isalnum())[:12].upper() or "MISC"
    code = f"4000-{slug}"
    ledger = ChartOfAccount.query.filter_by(society_id=society_id, code=code).first()
    if ledger is None:
        ledger = ChartOfAccount(society_id=society_id, code=code, name=f"{rule_name} Income",
                                account_type=AccountTypeEnum.INCOME, parent_id=control.id)
        db.session.add(ledger)
        db.session.flush()
    return ledger.id


def post_bill_to_ledger(bill, created_by_id: Optional[int] = None, commit: bool = True) -> JournalEntry:
    """
    One balanced journal entry for a Bill's exact stored amounts:
      Dr  Member Receivable                (base + breakage lines + late fee)
      Cr  Maintenance Income               (base_amount)
      Cr  one line per breakage rule       (Fund equity or Income sub-ledger)
      Cr  Late Fee / Interest Income       (late_fee_amount, Bye-law 71)
    Sets bill.journal_entry_id (explicit FK trace, Bill -> JournalEntry).
    """
    flat = bill.flat
    society_id = flat.society_id
    receivable_id, _ = get_or_create_member_ledgers(flat)

    base_amount = Decimal(bill.base_amount or 0)
    late_fee = Decimal(bill.late_fee_amount or 0)
    breakdown = bill.breakage_breakdown_json or {}
    new_charges = base_amount + sum((Decimal(str(v)) for v in breakdown.values()), Decimal("0.00")) + late_fee
    if new_charges <= 0:
        raise InvalidJournalLineError(f"Bill {bill.bill_number} has no positive new charges to post.")

    lines = [JournalLine(receivable_id, debit=new_charges, description=f"Bill {bill.bill_number} — {flat.display_name}")]
    if base_amount > 0:
        income = get_or_create_control_account(society_id, "4000", "Maintenance Income", AccountTypeEnum.INCOME)
        lines.append(JournalLine(income.id, credit=base_amount, description="Base maintenance charge"))
    for rule_name, amount in breakdown.items():
        amount = Decimal(str(amount))
        if amount > 0:
            lines.append(JournalLine(_get_or_create_named_income_or_fund_ledger(society_id, rule_name),
                                      credit=amount, description=rule_name))
    if late_fee > 0:
        lf = get_or_create_control_account(society_id, "4020", "Late Fee / Interest Income (Bye-law 71)", AccountTypeEnum.INCOME)
        lines.append(JournalLine(lf.id, credit=late_fee, description="Late fee"))

    entry = create_journal_entry(
        society_id=society_id, transaction_date=bill.period_start,
        narration=f"Maintenance bill {bill.bill_number} — {flat.display_name} ({bill.period_start.strftime('%b %Y')})",
        lines=lines, created_by_id=created_by_id, reference_type="bill", reference_id=bill.id,
        commit=False,
    )
    bill.journal_entry_id = entry.id
    if commit:
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
    else:
        db.session.flush()
    return entry


def post_bills_batch(bills: list, created_by_id: Optional[int] = None) -> list[JournalEntry]:
    """All-or-nothing: if any bill fails to post, none of the batch does.
    Call BEFORE the caller's own commit so Bill rows roll back with it."""
    entries = []
    try:
        for bill in bills:
            entries.append(post_bill_to_ledger(bill, created_by_id=created_by_id, commit=False))
        db.session.flush()
    except Exception:
        db.session.rollback()
        raise
    return entries


def get_ledger_balance_as_of(ledger_account_id: int, as_of_date: Optional[date] = None,
                              period_start: Optional[date] = None, period_end: Optional[date] = None) -> Decimal:
    """Date-scoped ledger balance: cumulative up to as_of_date, or only the
    activity between period_start/period_end; no filters = all-time."""
    q = (db.session.query(db.func.coalesce(db.func.sum(JournalItem.debit_amount), 0)
                          - db.func.coalesce(db.func.sum(JournalItem.credit_amount), 0))
         .join(JournalEntry, JournalItem.journal_entry_id == JournalEntry.id)
         .filter(JournalItem.ledger_account_id == ledger_account_id))
    if as_of_date is not None:
        q = q.filter(JournalEntry.transaction_date <= as_of_date)
    if period_start is not None:
        q = q.filter(JournalEntry.transaction_date >= period_start)
    if period_end is not None:
        q = q.filter(JournalEntry.transaction_date <= period_end)
    return Decimal(q.scalar() or 0)


def get_trial_balance(society_id: int, as_of_date: Optional[date] = None,
                       period_start: Optional[date] = None, period_end: Optional[date] = None) -> list[dict]:
    """Net balance per ledger (debit-normal). No filters = all-time;
    as_of_date = cumulative to that date; period_* = that window's activity only."""
    accounts = ChartOfAccount.query.filter_by(society_id=society_id, is_active=True).order_by(ChartOfAccount.code).all()
    rows = []
    for a in accounts:
        bal = get_ledger_balance_as_of(a.id, as_of_date=as_of_date, period_start=period_start, period_end=period_end)
        rows.append({"code": a.code, "name": a.name, "type": a.account_type.value,
                     "debit_balance": bal if bal > 0 else Decimal("0.00"),
                     "credit_balance": -bal if bal < 0 else Decimal("0.00")})
    return rows


def get_income_and_expenditure(society_id: int, period_start: date, period_end: date) -> dict:
    """Income & Expenditure Statement (the society's P&L) for a period."""
    inc_rows, exp_rows = [], []
    total_income = total_expense = Decimal("0.00")
    for a in ChartOfAccount.query.filter_by(society_id=society_id, account_type=AccountTypeEnum.INCOME).all():
        amt = -get_ledger_balance_as_of(a.id, period_start=period_start, period_end=period_end)
        if amt != 0:
            inc_rows.append({"code": a.code, "name": a.name, "amount": amt}); total_income += amt
    for a in ChartOfAccount.query.filter_by(society_id=society_id, account_type=AccountTypeEnum.EXPENSE).all():
        amt = get_ledger_balance_as_of(a.id, period_start=period_start, period_end=period_end)
        if amt != 0:
            exp_rows.append({"code": a.code, "name": a.name, "amount": amt}); total_expense += amt
    return {"income_rows": sorted(inc_rows, key=lambda r: r["code"]),
            "expense_rows": sorted(exp_rows, key=lambda r: r["code"]),
            "total_income": total_income, "total_expense": total_expense,
            "surplus_or_deficit": total_income - total_expense}


def get_maintenance_balance_report(society_id: int) -> list[dict]:
    """Every flat's current receivable (owed) / advance (credit) from the ledger."""
    rows = []
    for f in Flat.query.filter_by(society_id=society_id).order_by(Flat.wing, Flat.flat_no).all():
        owed = max(get_ledger_balance(f.receivable_ledger_id), Decimal("0.00")) if f.receivable_ledger_id else Decimal("0.00")
        adv = max(-get_ledger_balance(f.advance_ledger_id), Decimal("0.00")) if f.advance_ledger_id else Decimal("0.00")
        rows.append({"flat": f, "outstanding": owed, "advance": adv, "net": owed - adv})
    return rows


def get_bills_without_journal_entry(society_id: int) -> list:
    """Bills with no ledger entry (pre-sync or failed posting) — for back-posting."""
    from app.models import Bill
    return (Bill.query.join(Flat).filter(Flat.society_id == society_id, Bill.journal_entry_id.is_(None))
            .order_by(Bill.generated_at.desc()).all())
