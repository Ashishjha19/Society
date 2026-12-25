import os
import io
import csv
import uuid
from datetime import datetime, timedelta

from flask import (
    Blueprint, render_template, request, redirect, url_for, flash,
    current_app, send_file, abort
)
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename

from app.extensions import db
from app.models import Grievance, GrievanceComment, GrievanceStatusEnum, RoleEnum, Flat
from app.utils import committee_required

grievance_bp = Blueprint("grievance", __name__, url_prefix="/grievance")

ALLOWED_EXT = {"png", "jpg", "jpeg", "webp"}


def _allowed(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXT


def _new_ticket_no():
    return f"GRV-{datetime.utcnow().strftime('%Y%m%d')}-{uuid.uuid4().hex[:5].upper()}"


def _get_ticket_or_404(ticket_id):
    """Fetch a ticket scoped to the current user's society — prevents one
    society's members/admins from ever seeing another society's tickets,
    even by guessing a ticket ID in the URL."""
    return Grievance.query.filter_by(id=ticket_id, society_id=current_user.society_id).first_or_404()


def _auto_escalate(society_id):
    """Escalate any OPEN/IN_PROGRESS ticket older than the configured
    threshold (default 7 days) — called opportunistically on list views.
    Scoped to one society so this stays fast as the number of societies grows."""
    threshold = datetime.utcnow() - timedelta(days=current_app.config["GRIEVANCE_ESCALATION_DAYS"])
    stale = (Grievance.query
             .filter(Grievance.society_id == society_id)
             .filter(Grievance.status.in_([GrievanceStatusEnum.OPEN, GrievanceStatusEnum.IN_PROGRESS]))
             .filter(Grievance.created_at <= threshold)
             .all())
    for g in stale:
        g.status = GrievanceStatusEnum.ESCALATED
        g.escalated_at = datetime.utcnow()
    if stale:
        db.session.commit()


@grievance_bp.route("/")
@login_required
def list_grievances():
    sid = current_user.society_id
    _auto_escalate(sid)
    q = Grievance.query.filter_by(society_id=sid)
    if current_user.role == RoleEnum.MEMBER:
        q = q.filter(Grievance.raised_by_id == current_user.id)
    status = request.args.get("status")
    if status:
        q = q.filter(Grievance.status == GrievanceStatusEnum(status))
    tickets = q.order_by(Grievance.created_at.desc()).all()
    return render_template("grievance/list.html", tickets=tickets, GrievanceStatusEnum=GrievanceStatusEnum)


@grievance_bp.route("/new", methods=["GET", "POST"])
@login_required
def new_ticket():
    sid = current_user.society_id
    if request.method == "POST":
        photo_path = None  # stored RELATIVE to app/static/ so it can be served via url_for('static', ...)
        photo = request.files.get("photo")
        if photo and photo.filename and _allowed(photo.filename):
            folder = os.path.join(current_app.config["UPLOAD_FOLDER"], "grievance_photos")
            os.makedirs(folder, exist_ok=True)
            fname = f"{uuid.uuid4().hex}_{secure_filename(photo.filename)}"
            photo.save(os.path.join(folder, fname))
            photo_path = f"uploads/grievance_photos/{fname}"

        flat_id = request.form.get("flat_id") or None
        # Guard against a member submitting a flat_id belonging to another
        # society (e.g. by tampering with the form) — always re-check scope.
        if flat_id and not Flat.query.filter_by(id=int(flat_id), society_id=sid).first():
            flat_id = None

        g = Grievance(
            society_id=sid,
            ticket_no=_new_ticket_no(),
            flat_id=int(flat_id) if flat_id else None,
            raised_by_id=current_user.id,
            category=request.form.get("category", "General"),
            subject=request.form["subject"],
            description=request.form["description"],
            photo_path=photo_path,
        )
        db.session.add(g)
        db.session.commit()
        flash(f"Ticket {g.ticket_no} raised.", "success")
        return redirect(url_for("grievance.list_grievances"))

    flats_q = Flat.query.filter_by(society_id=sid)
    if current_user.role == RoleEnum.MEMBER:
        flats_q = flats_q.filter_by(owner_id=current_user.id)
    my_flats = flats_q.all()
    return render_template("grievance/new.html", flats=my_flats)


@grievance_bp.route("/<int:ticket_id>")
@login_required
def view_ticket(ticket_id):
    g = _get_ticket_or_404(ticket_id)
    if current_user.role == RoleEnum.MEMBER and g.raised_by_id != current_user.id:
        abort(403)
    return render_template("grievance/detail.html", g=g, GrievanceStatusEnum=GrievanceStatusEnum)


@grievance_bp.route("/<int:ticket_id>/comment", methods=["POST"])
@login_required
def add_comment(ticket_id):
    g = _get_ticket_or_404(ticket_id)
    if current_user.role == RoleEnum.MEMBER and g.raised_by_id != current_user.id:
        abort(403)
    text = request.form.get("comment", "").strip()
    if text:
        db.session.add(GrievanceComment(grievance_id=g.id, author_id=current_user.id, comment=text))
        db.session.commit()
    return redirect(url_for("grievance.view_ticket", ticket_id=g.id))


@grievance_bp.route("/<int:ticket_id>/status", methods=["POST"])
@login_required
@committee_required
def update_status(ticket_id):
    g = _get_ticket_or_404(ticket_id)
    new_status = GrievanceStatusEnum(request.form["status"])
    g.status = new_status
    if new_status == GrievanceStatusEnum.RESOLVED:
        g.resolved_at = datetime.utcnow()
    assigned_to = request.form.get("assigned_to_id")
    if assigned_to:
        g.assigned_to_id = int(assigned_to)
    db.session.commit()
    flash("Ticket status updated.", "success")
    return redirect(url_for("grievance.view_ticket", ticket_id=g.id))


@grievance_bp.route("/export/agm")
@login_required
@committee_required
def export_for_agm():
    """CSV export of all grievances (this society only) for the Annual
    General Meeting record."""
    tickets = (Grievance.query.filter_by(society_id=current_user.society_id)
               .order_by(Grievance.created_at).all())
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Ticket No", "Flat", "Raised By", "Category", "Subject",
                      "Status", "Raised On", "Resolved On", "Days Open"])
    for t in tickets:
        writer.writerow([
            t.ticket_no, t.flat.display_name if t.flat else "-", t.raised_by.name,
            t.category, t.subject, t.status.value,
            t.created_at.strftime("%d-%b-%Y"),
            t.resolved_at.strftime("%d-%b-%Y") if t.resolved_at else "-",
            t.days_open(),
        ])
    mem = io.BytesIO(buf.getvalue().encode("utf-8"))
    mem.seek(0)
    return send_file(mem, mimetype="text/csv", as_attachment=True,
                      download_name=f"grievance_agm_export_{datetime.utcnow().date()}.csv")
