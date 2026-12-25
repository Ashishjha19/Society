from datetime import datetime, date, timedelta
from decimal import Decimal, InvalidOperation

from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user

from app.extensions import db
from app.models import Flat
from app.utils import admin_required
from app.accounting import services as acct
from app.accounting.models import ChartOfAccount, JournalEntry, Vendor, AccountTypeEnum
from app.accounting.exceptions import AccountingError

accounting_bp = Blueprint("accounting", __name__, url_prefix="/accounting")


def _parse_decimal(raw: str, field_label: str) -> Decimal:
    try:
        return Decimal(raw)
    except (InvalidOperation, TypeError):
        raise AccountingError(f"'{raw}' is not a valid amount for {field_label}.")


# ---------------------------------------------------------------------------
# Chart of Accounts
# ---------------------------------------------------------------------------
@accounting_bp.route("/chart-of-accounts")
@login_required
@admin_required
def chart_of_accounts():
    sid = current_user.society_id
    accounts = (ChartOfAccount.query.filter_by(society_id=sid)
                .order_by(ChartOfAccount.code).all())
    balances = {a.id: acct.get_ledger_balance(a.id) for a in accounts}
    return render_template("accounting/chart_of_accounts.html", accounts=accounts,
                            balances=balances, AccountTypeEnum=AccountTypeEnum)


@accounting_bp.route("/chart-of-accounts/new", methods=["POST"])
@login_required
@admin_required
def create_ledger_account():
    sid = current_user.society_id
    code = request.form.get("code", "").strip()
    name = request.form.get("name", "").strip()
    account_type = request.form.get("account_type", "")
    parent_id = request.form.get("parent_id") or None

    if not code or not name or not account_type:
        flash("Code, name, and type are all required.", "danger")
        return redirect(url_for("accounting.chart_of_accounts"))

    if ChartOfAccount.query.filter_by(society_id=sid, code=code).first():
        flash(f"A ledger account with code '{code}' already exists.", "warning")
        return redirect(url_for("accounting.chart_of_accounts"))

    ledger = ChartOfAccount(
        society_id=sid, code=code, name=name, account_type=AccountTypeEnum(account_type),
        parent_id=int(parent_id) if parent_id else None,
    )
    db.session.add(ledger)
    db.session.commit()
    flash(f"Ledger account '{code} — {name}' created.", "success")
    return redirect(url_for("accounting.chart_of_accounts"))


# ---------------------------------------------------------------------------
# Journal Entries
# ---------------------------------------------------------------------------
@accounting_bp.route("/journal-entries")
@login_required
@admin_required
def journal_entries():
    sid = current_user.society_id
    entries = (JournalEntry.query.filter_by(society_id=sid)
               .order_by(JournalEntry.transaction_date.desc(), JournalEntry.id.desc())
               .limit(200).all())
    return render_template("accounting/journal_entries.html", entries=entries)


@accounting_bp.route("/journal-entries/<int:entry_id>")
@login_required
@admin_required
def journal_entry_detail(entry_id):
    entry = JournalEntry.query.filter_by(id=entry_id, society_id=current_user.society_id).first_or_404()
    return render_template("accounting/journal_entry_detail.html", entry=entry)


# ---------------------------------------------------------------------------
# Trial Balance
# ---------------------------------------------------------------------------
@accounting_bp.route("/trial-balance")
@login_required
@admin_required
def trial_balance():
    sid = current_user.society_id
    rows = acct.get_trial_balance(sid)
    total_debit = sum(r["debit_balance"] for r in rows)
    total_credit = sum(r["credit_balance"] for r in rows)
    return render_template("accounting/trial_balance.html", rows=rows,
                            total_debit=total_debit, total_credit=total_credit)


# ---------------------------------------------------------------------------
# Workflow A: Monthly Billing
# ---------------------------------------------------------------------------
@accounting_bp.route("/billing", methods=["GET", "POST"])
@login_required
@admin_required
def run_billing():
    sid = current_user.society_id
    flats = Flat.query.filter_by(society_id=sid, unit_type="flat").order_by(Flat.wing, Flat.flat_no).all()

    if request.method == "POST":
        try:
            flat_ids = [int(x) for x in request.form.getlist("flat_ids")] or [f.id for f in flats]
            maintenance_charge = _parse_decimal(request.form.get("maintenance_charge", "0"), "Maintenance Charge")
            sinking_fund_contribution = _parse_decimal(request.form.get("sinking_fund_contribution", "0"), "Sinking Fund")
            non_occupancy_charge = _parse_decimal(request.form.get("non_occupancy_charge", "0") or "0", "Non-Occupancy Charge")
            transaction_date = (datetime.strptime(request.form["transaction_date"], "%Y-%m-%d").date()
                                 if request.form.get("transaction_date") else date.today())

            results = acct.post_monthly_billing(
                society_id=sid, flat_ids=flat_ids,
                maintenance_charge=maintenance_charge,
                sinking_fund_contribution=sinking_fund_contribution,
                non_occupancy_charge=non_occupancy_charge,
                transaction_date=transaction_date,
                created_by_id=current_user.id,
            )
            flash(f"Posted {len(results)} journal entr{'y' if len(results)==1 else 'ies'} "
                  f"(vouchers {results[0].voucher_no} – {results[-1].voucher_no}).", "success")
            return redirect(url_for("accounting.journal_entries"))
        except AccountingError as e:
            flash(f"Billing not posted: {e}", "danger")
        except Exception as e:  # pragma: no cover
            flash(f"Unexpected error — nothing was posted: {e}", "danger")

    return render_template("accounting/run_billing.html", flats=flats, today=date.today())


# ---------------------------------------------------------------------------
# Workflow B: Member Payment Receipt
# ---------------------------------------------------------------------------
@accounting_bp.route("/payments", methods=["GET", "POST"])
@login_required
@admin_required
def record_payment():
    sid = current_user.society_id
    flats = Flat.query.filter_by(society_id=sid).order_by(Flat.wing, Flat.flat_no).all()

    if request.method == "POST":
        try:
            flat_id = int(request.form["flat_id"])
            payment_amount = _parse_decimal(request.form.get("payment_amount", "0"), "Payment Amount")
            payment_date = (datetime.strptime(request.form["payment_date"], "%Y-%m-%d").date()
                             if request.form.get("payment_date") else date.today())
            reference_no = request.form.get("reference_no", "").strip() or "N/A"

            entry = acct.record_member_payment(
                society_id=sid, flat_id=flat_id, payment_amount=payment_amount,
                payment_date=payment_date, reference_no=reference_no, created_by_id=current_user.id,
            )
            flash(f"Payment recorded — voucher {entry.voucher_no}.", "success")
            return redirect(url_for("accounting.journal_entry_detail", entry_id=entry.id))
        except AccountingError as e:
            flash(f"Payment not recorded: {e}", "danger")
        except Exception as e:  # pragma: no cover
            flash(f"Unexpected error — nothing was recorded: {e}", "danger")

    flat_balances = []
    for f in flats:
        receivable = acct.get_ledger_balance(f.receivable_ledger_id) if f.receivable_ledger_id else Decimal("0.00")
        advance = -acct.get_ledger_balance(f.advance_ledger_id) if f.advance_ledger_id else Decimal("0.00")
        flat_balances.append({"flat": f, "outstanding": max(receivable, Decimal("0.00")), "advance": max(advance, Decimal("0.00"))})

    return render_template("accounting/record_payment.html", flat_balances=flat_balances, today=date.today())


# ---------------------------------------------------------------------------
# Workflow C: Vendors & Expenses
# ---------------------------------------------------------------------------
@accounting_bp.route("/vendors")
@login_required
@admin_required
def vendors():
    sid = current_user.society_id
    rows = Vendor.query.filter_by(society_id=sid).order_by(Vendor.name).all()
    balances = {v.id: (-acct.get_ledger_balance(v.payable_ledger_id) if v.payable_ledger_id else Decimal("0.00"))
                for v in rows}
    expense_ledgers = (ChartOfAccount.query
                        .filter_by(society_id=sid, account_type=AccountTypeEnum.EXPENSE)
                        .order_by(ChartOfAccount.code).all())
    return render_template("accounting/vendors.html", vendors=rows, balances=balances, expense_ledgers=expense_ledgers)


@accounting_bp.route("/vendors/new", methods=["POST"])
@login_required
@admin_required
def create_vendor():
    sid = current_user.society_id
    name = request.form.get("name", "").strip()
    if not name:
        flash("Vendor name is required.", "danger")
        return redirect(url_for("accounting.vendors"))
    if Vendor.query.filter_by(society_id=sid, name=name).first():
        flash(f"Vendor '{name}' already exists.", "warning")
        return redirect(url_for("accounting.vendors"))
    v = Vendor(society_id=sid, name=name, contact_phone=request.form.get("contact_phone", "").strip() or None)
    db.session.add(v)
    db.session.commit()
    flash(f"Vendor '{name}' added.", "success")
    return redirect(url_for("accounting.vendors"))


@accounting_bp.route("/vendors/<int:vendor_id>/expense", methods=["POST"])
@login_required
@admin_required
def create_vendor_expense(vendor_id):
    sid = current_user.society_id
    try:
        new_expense_name = request.form.get("new_expense_name", "").strip()
        if new_expense_name:
            code = request.form.get("new_expense_code", "").strip() or f"5{ChartOfAccount.query.filter_by(society_id=sid, account_type=AccountTypeEnum.EXPENSE).count() + 100}"
            expense_ledger = ChartOfAccount.query.filter_by(society_id=sid, code=code).first()
            if not expense_ledger:
                expense_ledger = ChartOfAccount(society_id=sid, code=code, name=new_expense_name,
                                                  account_type=AccountTypeEnum.EXPENSE)
                db.session.add(expense_ledger)
                db.session.flush()
            expense_ledger_id = expense_ledger.id
        else:
            expense_ledger_id = int(request.form["expense_ledger_id"])

        bill_amount = _parse_decimal(request.form.get("bill_amount", "0"), "Bill Amount")
        transaction_date = (datetime.strptime(request.form["transaction_date"], "%Y-%m-%d").date()
                             if request.form.get("transaction_date") else date.today())
        narration = request.form.get("narration", "").strip() or "Vendor expense"

        entry = acct.record_vendor_expense(
            society_id=sid, vendor_id=vendor_id, expense_ledger_id=expense_ledger_id,
            bill_amount=bill_amount, transaction_date=transaction_date, narration=narration,
            created_by_id=current_user.id, reference_no=request.form.get("reference_no", "").strip() or None,
        )
        flash(f"Expense recorded — voucher {entry.voucher_no}.", "success")
    except AccountingError as e:
        flash(f"Expense not recorded: {e}", "danger")
    except Exception as e:  # pragma: no cover
        db.session.rollback()
        flash(f"Unexpected error — nothing was recorded: {e}", "danger")

    return redirect(url_for("accounting.vendors"))


@accounting_bp.route("/vendors/<int:vendor_id>/payment", methods=["POST"])
@login_required
@admin_required
def create_vendor_payment(vendor_id):
    sid = current_user.society_id
    try:
        payment_amount = _parse_decimal(request.form.get("payment_amount", "0"), "Payment Amount")
        payment_date = (datetime.strptime(request.form["payment_date"], "%Y-%m-%d").date()
                         if request.form.get("payment_date") else date.today())
        entry = acct.record_vendor_payment(
            society_id=sid, vendor_id=vendor_id, payment_amount=payment_amount,
            payment_date=payment_date, created_by_id=current_user.id,
            reference_no=request.form.get("reference_no", "").strip() or None,
        )
        flash(f"Vendor payment recorded — voucher {entry.voucher_no}.", "success")
    except AccountingError as e:
        flash(f"Payment not recorded: {e}", "danger")
    except Exception as e:  # pragma: no cover
        db.session.rollback()
        flash(f"Unexpected error — nothing was recorded: {e}", "danger")

    return redirect(url_for("accounting.vendors"))


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------
def _month_bounds(month_str: str):
    start = datetime.strptime(month_str, "%Y-%m").date().replace(day=1)
    end = (start.replace(month=start.month + 1, day=1) - timedelta(days=1)) if start.month < 12 \
        else start.replace(month=12, day=31)
    return start, end


@accounting_bp.route("/reports")
@login_required
@admin_required
def reports_home():
    unsynced = len(acct.get_bills_without_journal_entry(current_user.society_id))
    return render_template("accounting/reports_home.html", unsynced_count=unsynced)


@accounting_bp.route("/reports/maintenance-balance")
@login_required
@admin_required
def report_maintenance_balance():
    rows = acct.get_maintenance_balance_report(current_user.society_id)
    return render_template("accounting/report_maintenance_balance.html", rows=rows,
                           total_outstanding=sum(r["outstanding"] for r in rows),
                           total_advance=sum(r["advance"] for r in rows))


@accounting_bp.route("/reports/trial-balance-period")
@login_required
@admin_required
def report_trial_balance_period():
    sid = current_user.society_id
    mode = request.args.get("mode", "asof")
    today = date.today()
    month_value, as_of_value = today.strftime("%Y-%m"), today.strftime("%Y-%m-%d")
    if mode == "month":
        month_value = request.args.get("month") or month_value
        start, end = _month_bounds(month_value)
        rows = acct.get_trial_balance(sid, period_start=start, period_end=end)
        label = f"Activity for {start.strftime('%B %Y')}"
    else:
        as_of_value = request.args.get("as_of") or as_of_value
        as_of = datetime.strptime(as_of_value, "%Y-%m-%d").date()
        rows = acct.get_trial_balance(sid, as_of_date=as_of)
        label = f"Cumulative balance as of {as_of.strftime('%d %b %Y')}"
    return render_template("accounting/report_trial_balance_period.html", rows=rows, mode=mode, label=label,
                           total_debit=sum(r["debit_balance"] for r in rows),
                           total_credit=sum(r["credit_balance"] for r in rows),
                           month_value=month_value, as_of_value=as_of_value)


@accounting_bp.route("/reports/income-expenditure")
@login_required
@admin_required
def report_income_expenditure():
    month_value = request.args.get("month") or date.today().strftime("%Y-%m")
    start, end = _month_bounds(month_value)
    report = acct.get_income_and_expenditure(current_user.society_id, start, end)
    return render_template("accounting/report_income_expenditure.html", report=report,
                           period_start=start, period_end=end, month_value=month_value)


@accounting_bp.route("/reports/monthly-expense")
@login_required
@admin_required
def report_monthly_expense():
    month_value = request.args.get("month") or date.today().strftime("%Y-%m")
    start, end = _month_bounds(month_value)
    entries = (JournalEntry.query.filter_by(society_id=current_user.society_id, reference_type="vendor_expense")
               .filter(JournalEntry.transaction_date >= start, JournalEntry.transaction_date <= end)
               .order_by(JournalEntry.transaction_date).all())
    return render_template("accounting/report_monthly_expense.html", entries=entries,
                           total=sum(e.total_debit for e in entries),
                           period_start=start, period_end=end, month_value=month_value)


@accounting_bp.route("/reports/journal-entries-filtered")
@login_required
@admin_required
def report_journal_entries_filtered():
    from_str, to_str = request.args.get("from") or "", request.args.get("to") or ""
    ref_type = request.args.get("reference_type") or ""
    q = JournalEntry.query.filter_by(society_id=current_user.society_id)
    if from_str:
        q = q.filter(JournalEntry.transaction_date >= datetime.strptime(from_str, "%Y-%m-%d").date())
    if to_str:
        q = q.filter(JournalEntry.transaction_date <= datetime.strptime(to_str, "%Y-%m-%d").date())
    if ref_type:
        q = q.filter_by(reference_type=ref_type)
    entries = q.order_by(JournalEntry.transaction_date.desc(), JournalEntry.id.desc()).all()
    return render_template("accounting/report_journal_entries_filtered.html", entries=entries,
                           from_value=from_str, to_value=to_str, ref_type_value=ref_type)


@accounting_bp.route("/reports/active-users")
@login_required
@admin_required
def report_active_users():
    from app.models import User
    users = User.query.filter_by(society_id=current_user.society_id).order_by(User.role, User.name).all()
    active = sum(1 for u in users if u.is_active)
    return render_template("accounting/report_active_users.html", users=users,
                           active_count=active, inactive_count=len(users) - active)
