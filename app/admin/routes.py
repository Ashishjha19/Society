from decimal import Decimal
from flask import Blueprint, render_template, request, redirect, url_for, flash, abort
from flask_login import login_required, current_user

from app.extensions import db
from app.models import (
    User, Flat, Bill, Payment, Grievance, BillStatusEnum, GrievanceStatusEnum,
    RoleEnum, UnitTypeEnum, BHKEnum, PendingApproval, ApprovalStatusEnum, Layout, Announcement,
    GeneratedDocument,
)
from app.utils import admin_required
from app.admin.approvals import submit_action, apply_approval
from app.validators import validate_email_address, validate_password_strength

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


@admin_bp.route("/dashboard")
@login_required
def dashboard():
    sid = current_user.society_id
    announcements = (Announcement.query.filter_by(society_id=sid)
                      .order_by(Announcement.created_at.desc()).limit(5).all())

    if current_user.role == RoleEnum.MEMBER:
        my_flats = Flat.query.filter_by(society_id=sid, owner_id=current_user.id).all()
        my_flat_ids = [f.id for f in my_flats]
        my_due = sum(b.balance_due for b in (
            Bill.query.filter(Bill.flat_id.in_(my_flat_ids))
            .filter(Bill.status.in_([BillStatusEnum.UNPAID, BillStatusEnum.PARTIAL, BillStatusEnum.OVERDUE]))
            .all()
        )) if my_flat_ids else 0
        my_open_tickets = Grievance.query.filter_by(society_id=sid, raised_by_id=current_user.id).filter(
            Grievance.status.in_([GrievanceStatusEnum.OPEN, GrievanceStatusEnum.IN_PROGRESS, GrievanceStatusEnum.ESCALATED])
        ).count()
        return render_template(
            "admin/dashboard.html", is_member_view=True,
            announcements=announcements, my_due=float(my_due), my_open_tickets=my_open_tickets,
        )

    total_collection = (db.session.query(db.func.coalesce(db.func.sum(Payment.amount), 0))
                         .join(Bill, Payment.bill_id == Bill.id)
                         .join(Flat, Bill.flat_id == Flat.id)
                         .filter(Flat.society_id == sid).scalar())
    total_due = sum(b.balance_due for b in (
        Bill.query.join(Flat).filter(Flat.society_id == sid)
        .filter(Bill.status.in_([BillStatusEnum.UNPAID, BillStatusEnum.PARTIAL, BillStatusEnum.OVERDUE]))
        .all()
    ))
    open_tickets = Grievance.query.filter(
        Grievance.society_id == sid,
        Grievance.status.in_([GrievanceStatusEnum.OPEN, GrievanceStatusEnum.IN_PROGRESS, GrievanceStatusEnum.ESCALATED])
    ).count()
    escalated_tickets = Grievance.query.filter_by(society_id=sid, status=GrievanceStatusEnum.ESCALATED).count()
    total_flats = Flat.query.filter_by(society_id=sid).count()
    total_members = User.query.filter_by(society_id=sid, role=RoleEnum.MEMBER).count()

    recent_bills = (Bill.query.join(Flat).filter(Flat.society_id == sid)
                     .order_by(Bill.generated_at.desc()).limit(8).all())
    recent_tickets = (Grievance.query.filter_by(society_id=sid)
                       .order_by(Grievance.created_at.desc()).limit(8).all())

    pending_approvals_count = 0
    if current_user.is_primary_admin:
        pending_approvals_count = (
            PendingApproval.query.join(User, PendingApproval.requested_by_id == User.id)
            .filter(User.society_id == sid, PendingApproval.status == ApprovalStatusEnum.PENDING)
            .count()
        )

    # "Recent Activity" feed — merges a few different admin-action sources
    # (decided approvals, generated legal documents, generated bills) into
    # one chronological timeline, so admin actions are visible at a glance.
    activity = []
    for a in (PendingApproval.query.join(User, PendingApproval.requested_by_id == User.id)
              .filter(User.society_id == sid, PendingApproval.status != ApprovalStatusEnum.PENDING)
              .order_by(PendingApproval.reviewed_at.desc()).limit(5).all()):
        activity.append({
            "when": a.reviewed_at, "icon": "✅" if a.status == ApprovalStatusEnum.APPROVED else "❌",
            "text": f"{a.status.value.title()}: {a.description}",
            "who": a.reviewed_by.name if a.reviewed_by else "—",
        })
    for d in (GeneratedDocument.query.filter_by(society_id=sid)
              .order_by(GeneratedDocument.created_at.desc()).limit(5).all()):
        activity.append({
            "when": d.created_at, "icon": "📄",
            "text": f"Generated {d.title}",
            "who": d.generated_by.name if d.generated_by else "—",
        })
    for b in recent_bills[:5]:
        activity.append({
            "when": b.generated_at, "icon": "🧾",
            "text": f"Bill {b.bill_number} generated for {b.flat.display_name}",
            "who": "System",
        })
    activity.sort(key=lambda x: x["when"] or 0, reverse=True)
    activity = activity[:8]

    return render_template(
        "admin/dashboard.html",
        is_member_view=False,
        announcements=announcements,
        activity=activity,
        total_collection=float(total_collection or 0),
        total_due=float(total_due or 0),
        open_tickets=open_tickets,
        escalated_tickets=escalated_tickets,
        total_flats=total_flats,
        total_members=total_members,
        recent_bills=recent_bills,
        recent_tickets=recent_tickets,
        pending_approvals_count=pending_approvals_count,
    )


@admin_bp.route("/announcements/new", methods=["POST"])
@login_required
@admin_required
def create_announcement():
    title = request.form.get("title", "").strip()
    message = request.form.get("message", "").strip()
    if not title or not message:
        flash("Both a title and message are required.", "danger")
        return redirect(url_for("admin.dashboard"))
    a = Announcement(society_id=current_user.society_id, title=title, message=message,
                      posted_by_id=current_user.id)
    db.session.add(a)
    db.session.commit()
    flash("Announcement posted.", "success")
    return redirect(url_for("admin.dashboard"))


@admin_bp.route("/announcements/<int:announcement_id>/delete", methods=["POST"])
@login_required
@admin_required
def delete_announcement(announcement_id):
    a = Announcement.query.filter_by(id=announcement_id, society_id=current_user.society_id).first_or_404()
    db.session.delete(a)
    db.session.commit()
    flash("Announcement removed.", "info")
    return redirect(url_for("admin.dashboard"))


@admin_bp.route("/test-email", methods=["POST"])
@login_required
@admin_required
def test_email():
    """Sends a real email to the admin's own address using the current
    MAIL_* settings, and surfaces the exact SMTP error if it fails — so you
    don't have to guess why email 'isn't working'."""
    from app.billing.mailer import email_document
    ok, message = email_document(
        to_email=current_user.email,
        subject="SocietyByLaw — Test Email",
        body_text=(
            "This is a test email sent from your SocietyByLaw installation.\n\n"
            "If you received this, your MAIL_* settings in .env are correct "
            "and bill/notice emails will work."
        ),
    )
    if ok:
        flash(f"Test email sent successfully to {current_user.email}. Check your inbox.", "success")
    else:
        flash(
            f"Test email FAILED: {message}. Most common cause: if using Gmail, you must "
            f"generate an 'App Password' (Google Account -> Security -> 2-Step Verification -> "
            f"App Passwords) and use that in MAIL_PASSWORD, not your normal Gmail password.",
            "danger",
        )
    return redirect(url_for("admin.dashboard"))


# ---------------------------------------------------------------------------
# Flats
# ---------------------------------------------------------------------------
@admin_bp.route("/flats")
@login_required
@admin_required
def flats():
    sid = current_user.society_id
    rows = Flat.query.filter_by(society_id=sid).order_by(Flat.wing, Flat.flat_no).all()
    members = User.query.filter(User.society_id == sid, User.role.in_([RoleEnum.MEMBER, RoleEnum.COMMITTEE])).all()
    layouts = Layout.query.filter_by(society_id=sid, is_active=True).order_by(Layout.name).all()
    return render_template("admin/flats.html", flats=rows, members=members, UnitTypeEnum=UnitTypeEnum,
                            BHKEnum=BHKEnum, layouts=layouts)


@admin_bp.route("/flats/new", methods=["POST"])
@login_required
@admin_required
def create_flat():
    owner_id = request.form.get("owner_id") or None
    layout_id = request.form.get("layout_id") or None
    bhk_type = request.form.get("bhk_type") or "na"
    f = Flat(
        society_id=current_user.society_id,
        wing=request.form.get("wing"),
        flat_no=request.form["flat_no"],
        floor=int(request.form.get("floor") or 0),
        unit_type=UnitTypeEnum(request.form.get("unit_type", "flat")),
        bhk_type=BHKEnum(bhk_type),
        carpet_area_sqft=Decimal(request.form.get("carpet_area_sqft") or 0),
        owner_id=int(owner_id) if owner_id else None,
        layout_id=int(layout_id) if layout_id else None,
    )
    db.session.add(f)
    db.session.commit()
    flash("Flat added.", "success")
    return redirect(url_for("admin.flats"))


@admin_bp.route("/flats/<int:flat_id>/edit-bhk", methods=["POST"])
@login_required
@admin_required
def edit_flat_bhk(flat_id):
    f = Flat.query.filter_by(id=flat_id, society_id=current_user.society_id).first_or_404()
    f.bhk_type = BHKEnum(request.form.get("bhk_type", "na"))
    db.session.commit()
    flash(f"Configuration updated for {f.display_name}.", "success")
    return redirect(url_for("admin.flats"))


def _get_own_flat(flat_id):
    """Fetch a Flat by id, scoped to the current user's society, or 404."""
    return Flat.query.filter_by(id=flat_id, society_id=current_user.society_id).first_or_404()


@admin_bp.route("/flats/<int:flat_id>/assign-owner", methods=["POST"])
@login_required
@admin_required
def assign_owner(flat_id):
    f = _get_own_flat(flat_id)
    owner_id = request.form.get("owner_id") or None
    f.owner_id = int(owner_id) if owner_id else None
    db.session.commit()
    flash("Owner updated.", "success")
    return redirect(url_for("admin.flats"))


@admin_bp.route("/flats/<int:flat_id>/assign-layout", methods=["POST"])
@login_required
@admin_required
def assign_layout(flat_id):
    f = _get_own_flat(flat_id)
    layout_id = request.form.get("layout_id") or None
    f.layout_id = int(layout_id) if layout_id else None
    db.session.commit()
    flash(f"Layout updated for {f.display_name}.", "success")
    return redirect(url_for("admin.flats"))


@admin_bp.route("/flats/<int:flat_id>/delete", methods=["POST"])
@login_required
@admin_required
def delete_flat(flat_id):
    f = _get_own_flat(flat_id)
    executed, result = submit_action(
        "delete_flat",
        description=f"Delete flat/shop {f.display_name}",
        payload={"flat_id": flat_id},
    )
    if executed:
        flash(result or f"{f.display_name} deleted.", "success")
    else:
        flash("Submitted for Primary Admin approval — flat not deleted yet.", "info")
    return redirect(url_for("admin.flats"))


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------
@admin_bp.route("/users")
@login_required
@admin_required
def users():
    sid = current_user.society_id
    rows = User.query.filter_by(society_id=sid).order_by(User.created_at.desc()).all()
    pending = []
    if current_user.is_primary_admin:
        pending = (PendingApproval.query.join(User, PendingApproval.requested_by_id == User.id)
                   .filter(User.society_id == sid, PendingApproval.status == ApprovalStatusEnum.PENDING)
                   .order_by(PendingApproval.created_at.desc()).all())
    return render_template("admin/users.html", users=rows, RoleEnum=RoleEnum, pending=pending)


@admin_bp.route("/users/new", methods=["POST"])
@login_required
@admin_required
def create_user():
    sid = current_user.society_id
    email = request.form.get("email", "").strip().lower()
    name = request.form.get("name", "").strip()
    password = request.form.get("password", "")

    if not email or not name or not password:
        flash("Name, email and password are all required.", "danger")
        return redirect(url_for("admin.users"))

    email_ok, email_result = validate_email_address(email)
    if not email_ok:
        flash(f"Invalid email: {email_result}", "danger")
        return redirect(url_for("admin.users"))
    email = email_result  # normalized form

    if User.query.filter_by(society_id=sid, email=email).first():
        flash(f"A user with email {email} already exists in this society.", "warning")
        return redirect(url_for("admin.users"))

    pw_ok, pw_error = validate_password_strength(password)
    if not pw_ok:
        flash(pw_error, "danger")
        return redirect(url_for("admin.users"))

    u = User(
        society_id=sid,
        name=name,
        email=email,
        phone=request.form.get("phone", "").strip() or None,
        role=RoleEnum(request.form.get("role", "member")),
    )
    u.set_password(password)
    db.session.add(u)
    db.session.commit()
    flash(f"User {u.name} ({u.email}) created.", "success")
    return redirect(url_for("admin.users"))


def _parse_bulk_user_rows(rows, society_id):
    """rows: iterable of (name, email, phone, password, role) tuples/lists,
    already stripped of header. Returns (created_count, skipped: list[str])."""
    created = 0
    skipped = []
    for row in rows:
        row = list(row) + [None] * (5 - len(row))  # pad short rows
        name, email, phone, password, role = row[:5]
        name = (str(name).strip() if name else "")
        email = (str(email).strip().lower() if email else "")
        phone = (str(phone).strip() if phone else None)
        password = (str(password).strip() if password else "")
        role = (str(role).strip().lower() if role else "member")

        if not name or not email:
            skipped.append(f"(blank row skipped)")
            continue

        email_ok, email_result = validate_email_address(email)
        if not email_ok:
            skipped.append(f"{email or '(blank)'} (invalid email: {email_result})")
            continue
        email = email_result

        if password:
            pw_ok, pw_error = validate_password_strength(password)
            if not pw_ok:
                skipped.append(f"{email} ({pw_error})")
                continue
        else:
            password = os_urandom_password()  # system-generated: already strong, skip re-check

        if User.query.filter_by(society_id=society_id, email=email).first():
            skipped.append(f"{email} (already exists)")
            continue
        try:
            role_enum = RoleEnum(role)
        except ValueError:
            role_enum = RoleEnum.MEMBER
            skipped.append(f"{email} (unknown role '{role}', defaulted to member)")

        u = User(society_id=society_id, name=name, email=email, phone=phone, role=role_enum)
        u.set_password(password)
        db.session.add(u)
        created += 1
    db.session.commit()
    return created, skipped


def os_urandom_password():
    import secrets
    return secrets.token_urlsafe(9)


@admin_bp.route("/users/bulk-new", methods=["POST"])
@login_required
@admin_required
def bulk_create_users():
    """Bulk-add users by pasting CSV-style lines:
    Name,Email,Phone,Password,Role (one per line). Password may be left
    blank to auto-generate a random one (visible in the confirmation)."""
    raw = request.form.get("bulk_users", "").strip()
    if not raw:
        flash("Paste at least one user row.", "warning")
        return redirect(url_for("admin.users"))

    rows = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.lower().startswith("name,email"):
            continue  # skip blank lines / an optional header row
        rows.append([p.strip() for p in line.split(",")])

    created, skipped = _parse_bulk_user_rows(rows, current_user.society_id)
    msg = f"{created} user(s) created."
    if skipped:
        msg += " Skipped: " + "; ".join(skipped)
    flash(msg, "success" if created else "warning")
    return redirect(url_for("admin.users"))


@admin_bp.route("/users/bulk-excel", methods=["POST"])
@login_required
@admin_required
def bulk_create_users_excel():
    """Bulk-add users from an uploaded .xlsx file. Expected columns (with or
    without a header row): Name | Email | Phone | Password | Role."""
    file = request.files.get("excel_file")
    if not file or not file.filename:
        flash("Choose an .xlsx file first.", "warning")
        return redirect(url_for("admin.users"))
    if not file.filename.lower().endswith((".xlsx", ".xlsm")):
        flash("Only .xlsx files are supported.", "danger")
        return redirect(url_for("admin.users"))

    try:
        import openpyxl
        wb = openpyxl.load_workbook(file, read_only=True, data_only=True)
        ws = wb.active
        rows = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i == 0 and row and str(row[0]).strip().lower() == "name":
                continue  # skip header
            if not row or not any(row):
                continue
            rows.append(list(row))
    except Exception as e:
        flash(f"Could not read the Excel file: {e}", "danger")
        return redirect(url_for("admin.users"))

    created, skipped = _parse_bulk_user_rows(rows, current_user.society_id)
    msg = f"{created} user(s) created from Excel."
    if skipped:
        msg += " Skipped: " + "; ".join(skipped)
    flash(msg, "success" if created else "warning")
    return redirect(url_for("admin.users"))


def _get_own_user(user_id):
    return User.query.filter_by(id=user_id, society_id=current_user.society_id).first_or_404()


@admin_bp.route("/users/<int:user_id>/role", methods=["POST"])
@login_required
@admin_required
def change_role(user_id):
    u = _get_own_user(user_id)
    new_role = request.form["role"]
    executed, result = submit_action(
        "change_user_role",
        description=f"Change {u.email}'s role to {new_role}",
        payload={"user_id": user_id, "role": new_role},
    )
    if executed:
        flash(result or f"{u.name}'s role updated to {new_role}.", "success")
    else:
        flash("Submitted for Primary Admin approval — no change applied yet.", "info")
    return redirect(url_for("admin.users"))


@admin_bp.route("/users/<int:user_id>/toggle-active", methods=["POST"])
@login_required
@admin_required
def toggle_active(user_id):
    u = _get_own_user(user_id)
    executed, result = submit_action(
        "toggle_user_active",
        description=f"Toggle active/disabled status for {u.email}",
        payload={"user_id": user_id},
    )
    if executed:
        flash(result or "Status updated.", "success")
    else:
        flash("Submitted for Primary Admin approval — no change applied yet.", "info")
    return redirect(url_for("admin.users"))


@admin_bp.route("/users/bulk-set-active", methods=["POST"])
@login_required
@admin_required
def bulk_set_active():
    sid = current_user.society_id
    user_ids = [int(x) for x in request.form.getlist("user_ids")]
    make_active = request.form.get("make_active") == "1"
    if not user_ids:
        flash("Select at least one user first.", "warning")
        return redirect(url_for("admin.users"))

    # Only allow acting on users within the admin's own society.
    own_users = User.query.filter(User.id.in_(user_ids), User.society_id == sid).all()
    user_ids = [u.id for u in own_users]
    names = [u.email for u in own_users]
    if not user_ids:
        flash("No valid users selected.", "warning")
        return redirect(url_for("admin.users"))

    verb = "Activate" if make_active else "Deactivate"
    executed, result = submit_action(
        "bulk_set_active",
        description=f"{verb} {len(user_ids)} user(s): {', '.join(names)}",
        payload={"user_ids": user_ids, "active": make_active},
    )
    if executed:
        flash(result or f"{verb}d {len(user_ids)} user(s).", "success")
    else:
        flash(f"Submitted for Primary Admin approval — {len(user_ids)} user(s) not changed yet.", "info")
    return redirect(url_for("admin.users"))


# ---------------------------------------------------------------------------
# Approvals (Primary Admin only)
# ---------------------------------------------------------------------------
@admin_bp.route("/approvals")
@login_required
@admin_required
def approvals():
    sid = current_user.society_id
    base_q = PendingApproval.query.join(User, PendingApproval.requested_by_id == User.id).filter(User.society_id == sid)
    if current_user.is_primary_admin:
        rows = base_q.order_by(PendingApproval.created_at.desc()).all()
    else:
        # Secondary admins can see the status of their own requests, but not
        # approve/reject anything (enforced in the template + decide_approval route).
        rows = base_q.filter(PendingApproval.requested_by_id == current_user.id).order_by(PendingApproval.created_at.desc()).all()
    return render_template("admin/approvals.html", approvals=rows, ApprovalStatusEnum=ApprovalStatusEnum)


@admin_bp.route("/approvals/<int:approval_id>/decide", methods=["POST"])
@login_required
@admin_required
def decide_approval(approval_id):
    if not current_user.is_primary_admin:
        abort(403)
    approval = (PendingApproval.query.join(User, PendingApproval.requested_by_id == User.id)
                .filter(PendingApproval.id == approval_id, User.society_id == current_user.society_id)
                .first_or_404())
    if approval.status != ApprovalStatusEnum.PENDING:
        flash("This request was already reviewed.", "warning")
        return redirect(url_for("admin.approvals"))

    decision = request.form.get("decision")
    note = request.form.get("note", "").strip() or None
    result = apply_approval(approval, current_user, approve=(decision == "approve"), note=note)

    if decision == "approve":
        flash(f"Approved: {approval.description}." + (f" {result}" if result else ""), "success")
    else:
        flash(f"Rejected: {approval.description}.", "info")
    return redirect(url_for("admin.approvals"))
