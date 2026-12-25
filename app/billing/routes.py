from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from flask import (
    Blueprint, render_template, request, redirect, url_for, flash,
    send_file, current_app, abort
)
from flask_login import login_required, current_user

from app.extensions import db
from app.models import Bill, Flat, Payment, BillStatusEnum, RoleEnum
from app.maintenance.engine import compute_full_bill
from app.billing.pdf_gen import generate_bill_pdf
from app.billing.mailer import email_bill
from app.utils import admin_required

billing_bp = Blueprint("billing", __name__, url_prefix="/billing")


def _get_own_bill(bill_id):
    """Fetch a Bill by id, scoped to the current user's society (via its Flat), or 404."""
    return (Bill.query.join(Flat).filter(Bill.id == bill_id, Flat.society_id == current_user.society_id)
            .first_or_404())


@billing_bp.route("/bills")
@login_required
def list_bills():
    q = Bill.query.join(Flat).filter(Flat.society_id == current_user.society_id)
    if current_user.role == RoleEnum.MEMBER:
        q = q.filter(Flat.owner_id == current_user.id)
    status = request.args.get("status")
    if status:
        q = q.filter(Bill.status == BillStatusEnum(status))
    bills = q.order_by(Bill.generated_at.desc()).all()
    return render_template("billing/list.html", bills=bills, BillStatusEnum=BillStatusEnum)


@billing_bp.route("/generate", methods=["GET", "POST"])
@login_required
@admin_required
def generate():
    sid = current_user.society_id
    if request.method == "POST":
        period_start = datetime.strptime(request.form["period_start"], "%Y-%m-%d").date()
        requested_ids = request.form.getlist("flat_ids")
        if requested_ids:
            flats_q = Flat.query.filter(Flat.id.in_(requested_ids), Flat.society_id == sid)
        else:
            flats_q = Flat.query.filter_by(society_id=sid)
        new_bills = []
        for flat in flats_q.all():
            data = compute_full_bill(
                flat, period_start,
                due_day_of_month=current_app.config["DUE_DAY_OF_MONTH"],
                late_fee_percent=current_app.config["LATE_FEE_PERCENT"],
            )
            if Bill.query.join(Flat).filter(Bill.bill_number == data["bill_number"],
                                             Flat.society_id == sid).first():
                continue  # avoid duplicate generation for same period
            bill = Bill(flat_id=flat.id, **data)
            db.session.add(bill)
            db.session.flush()  # bill.id needed for the PDF name and the journal entry
            new_bills.append(bill)

        # Post every new bill to the double-entry ledger using its EXACT
        # stored amounts, in the SAME transaction as the Bill rows: if any
        # posting fails, none of this batch's bills are saved either — a
        # Bill must never exist without its journal entry, or vice versa.
        if new_bills:
            from app.accounting.services import post_bills_batch
            from app.accounting.exceptions import AccountingError
            try:
                post_bills_batch(new_bills, created_by_id=current_user.id)
            except AccountingError as e:
                db.session.rollback()
                flash(f"Bills were NOT generated — accounting error: {e}", "danger")
                return redirect(url_for("billing.generate"))
            except Exception as e:  # pragma: no cover
                db.session.rollback()
                flash(f"Bills were NOT generated due to an unexpected error: {e}", "danger")
                return redirect(url_for("billing.generate"))

        for bill in new_bills:
            bill.pdf_path = generate_bill_pdf(bill)
        db.session.commit()
        flash(f"{len(new_bills)} bill(s) generated and posted to the accounting ledger.", "success")
        return redirect(url_for("billing.list_bills"))

    flats = Flat.query.filter_by(society_id=sid).order_by(Flat.wing, Flat.flat_no).all()
    return render_template("billing/generate.html", flats=flats, today=date.today())


@billing_bp.route("/bills/<int:bill_id>/pdf")
@login_required
def download_pdf(bill_id):
    bill = _get_own_bill(bill_id)
    if current_user.role == RoleEnum.MEMBER and bill.flat.owner_id != current_user.id:
        abort(403)
    if not bill.pdf_path:
        bill.pdf_path = generate_bill_pdf(bill)
        db.session.commit()
    return send_file(bill.pdf_path, as_attachment=True, download_name=f"{bill.bill_number}.pdf")


@billing_bp.route("/bills/<int:bill_id>/email", methods=["POST"])
@login_required
@admin_required
def send_bill_email(bill_id):
    bill = _get_own_bill(bill_id)
    ok, message = email_bill(bill)
    if ok:
        bill.emailed_at = datetime.utcnow()
        db.session.commit()
        flash("Bill emailed to owner.", "success")
    else:
        flash(f"Could not send email: {message}", "danger")
    return redirect(url_for("billing.list_bills"))


@billing_bp.route("/bills/<int:bill_id>")
@login_required
def bill_detail(bill_id):
    bill = _get_own_bill(bill_id)
    if current_user.role == RoleEnum.MEMBER and bill.flat.owner_id != current_user.id:
        abort(403)

    # Build a running-balance ledger: each row shows what was paid at that
    # moment and the balance remaining immediately after that payment.
    payments = sorted(bill.payments, key=lambda p: (p.paid_on, p.created_at))
    ledger = []
    running_paid = Decimal("0.00")
    for p in payments:
        running_paid += Decimal(p.amount)
        ledger.append({
            "payment": p,
            "running_paid": running_paid,
            "running_balance": Decimal(bill.total_amount) - running_paid,
        })

    return render_template("billing/detail.html", bill=bill, ledger=ledger)


@billing_bp.route("/bills/<int:bill_id>/pay", methods=["POST"])
@login_required
@admin_required
def record_payment(bill_id):
    bill = _get_own_bill(bill_id)

    raw_amount = (request.form.get("amount") or "").strip()
    try:
        amount = Decimal(raw_amount)
    except (InvalidOperation, ValueError):
        flash("Enter a valid payment amount.", "danger")
        return redirect(request.referrer or url_for("billing.list_bills"))

    if amount <= 0:
        flash("Payment amount must be greater than zero.", "danger")
        return redirect(request.referrer or url_for("billing.list_bills"))

    balance = bill.balance_due_decimal
    if amount > balance:
        flash(
            f"Amount ₹{amount:,.2f} exceeds the outstanding balance of ₹{balance:,.2f} "
            f"for {bill.bill_number}. Payment not recorded.", "danger"
        )
        return redirect(request.referrer or url_for("billing.list_bills"))

    payment = Payment(
        bill_id=bill.id, amount=amount,
        mode=request.form.get("mode", "UPI"),
        reference_no=request.form.get("reference_no"),
        recorded_by_id=current_user.id,
    )
    db.session.add(payment)
    db.session.flush()

    # Same exact amount into the ledger, atomically with the Payment row and
    # Bill status: all succeed together or all roll back together.
    from app.accounting.services import record_member_payment
    from app.accounting.exceptions import AccountingError
    try:
        entry = record_member_payment(
            society_id=current_user.society_id, flat_id=bill.flat_id, payment_amount=amount,
            payment_date=payment.paid_on or date.today(),
            reference_no=payment.reference_no or f"Bill {bill.bill_number} payment",
            created_by_id=current_user.id, commit=False,
        )
        payment.journal_entry_id = entry.id
    except AccountingError as e:
        db.session.rollback()
        flash(f"Payment was NOT recorded — accounting error: {e}", "danger")
        return redirect(request.referrer or url_for("billing.list_bills"))
    except Exception as e:  # pragma: no cover
        db.session.rollback()
        flash(f"Payment was NOT recorded due to an unexpected error: {e}", "danger")
        return redirect(request.referrer or url_for("billing.list_bills"))

    bill.amount_paid = Decimal(bill.amount_paid or 0) + amount
    if bill.amount_paid >= Decimal(bill.total_amount):
        bill.status = BillStatusEnum.PAID
    elif bill.amount_paid > 0:
        bill.status = BillStatusEnum.PARTIAL
    db.session.commit()
    flash(
        f"Payment of ₹{amount:,.2f} recorded for {bill.bill_number} (ledger voucher {entry.voucher_no}). "
        f"Remaining balance: ₹{bill.balance_due:,.2f}.", "success"
    )
    return redirect(request.referrer or url_for("billing.list_bills"))


@billing_bp.route("/defaulters")
@login_required
@admin_required
def defaulter_report():
    bills = (Bill.query.join(Flat)
             .filter(Flat.society_id == current_user.society_id)
             .filter(Bill.status.in_([BillStatusEnum.UNPAID, BillStatusEnum.PARTIAL, BillStatusEnum.OVERDUE]))
             .order_by(Flat.wing, Flat.flat_no)
             .all())
    # mark overdue ones for display
    for b in bills:
        if b.is_overdue() and b.status != BillStatusEnum.PAID:
            b.status = BillStatusEnum.OVERDUE
    db.session.commit()
    total_due = sum(b.balance_due for b in bills)
    return render_template("billing/defaulters.html", bills=bills, total_due=total_due)


@billing_bp.route("/monthly-statement")
@login_required
def monthly_statement():
    """
    Monthly Maintenance Statement.
      - Admins see the full society-wide report for the selected month
        (every flat's billed/paid/due, plus totals) — members cannot see this.
      - Regular members only ever see their OWN flat(s)' statement for the
        selected month, never the aggregate/other members' data.
    """
    sid = current_user.society_id
    month_str = request.args.get("month")  # "YYYY-MM"
    try:
        selected = datetime.strptime(month_str, "%Y-%m").date() if month_str else date.today().replace(day=1)
    except ValueError:
        selected = date.today().replace(day=1)
    month_start = selected.replace(day=1)
    # last day of the month, without extra dependencies
    if month_start.month == 12:
        month_end = month_start.replace(year=month_start.year + 1, month=1, day=1)
    else:
        month_end = month_start.replace(month=month_start.month + 1, day=1)
    from datetime import timedelta
    month_end = month_end - timedelta(days=1)

    # Bills that overlap the selected month at all (covers monthly & quarterly periodicity)
    overlap_filter = (Bill.period_start <= month_end) & (Bill.period_end >= month_start)

    if current_user.is_admin():
        bills = (Bill.query.join(Flat).filter(Flat.society_id == sid)
                 .filter(overlap_filter)
                 .order_by(Flat.wing, Flat.flat_no).all())
        total_billed = sum(float(b.total_amount) for b in bills)
        total_paid = sum(float(b.amount_paid) for b in bills)
        total_due = sum(b.balance_due for b in bills)
        return render_template(
            "billing/monthly_statement.html", is_admin_view=True,
            bills=bills, month_start=month_start, month_end=month_end,
            total_billed=total_billed, total_paid=total_paid, total_due=total_due,
        )

    # Member: only their own flat(s)
    my_flat_ids = [f.id for f in Flat.query.filter_by(society_id=sid, owner_id=current_user.id).all()]
    bills = (Bill.query.filter(Bill.flat_id.in_(my_flat_ids)).filter(overlap_filter)
             .order_by(Bill.period_start).all()) if my_flat_ids else []
    total_billed = sum(float(b.total_amount) for b in bills)
    total_paid = sum(float(b.amount_paid) for b in bills)
    total_due = sum(b.balance_due for b in bills)
    return render_template(
        "billing/monthly_statement.html", is_admin_view=False,
        bills=bills, month_start=month_start, month_end=month_end,
        total_billed=total_billed, total_paid=total_paid, total_due=total_due,
    )


@billing_bp.route("/monthly-statement/export")
@login_required
@admin_required
def export_monthly_statement():
    """CSV export of the admin-only society-wide monthly report."""
    import csv
    import io as _io
    sid = current_user.society_id
    month_str = request.args.get("month")
    try:
        selected = datetime.strptime(month_str, "%Y-%m").date() if month_str else date.today().replace(day=1)
    except ValueError:
        selected = date.today().replace(day=1)
    month_start = selected.replace(day=1)
    if month_start.month == 12:
        month_end = month_start.replace(year=month_start.year + 1, month=1, day=1)
    else:
        month_end = month_start.replace(month=month_start.month + 1, day=1)
    from datetime import timedelta
    month_end = month_end - timedelta(days=1)
    overlap_filter = (Bill.period_start <= month_end) & (Bill.period_end >= month_start)

    bills = (Bill.query.join(Flat).filter(Flat.society_id == sid)
             .filter(overlap_filter).order_by(Flat.wing, Flat.flat_no).all())

    buf = _io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Flat", "Bill No.", "Total Billed", "Paid", "Balance Due", "Status"])
    for b in bills:
        writer.writerow([b.flat.display_name, b.bill_number, f"{b.total_amount:.2f}",
                          f"{b.amount_paid:.2f}", f"{b.balance_due:.2f}", b.status.value])
    mem = _io.BytesIO(buf.getvalue().encode("utf-8"))
    mem.seek(0)
    return send_file(mem, mimetype="text/csv", as_attachment=True,
                      download_name=f"monthly_statement_{month_start.strftime('%Y_%m')}.csv")
