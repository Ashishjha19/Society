import secrets
from datetime import datetime

from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_user, logout_user, login_required, current_user

from app.extensions import db
from app.models import (
    WebsiteHandler, Society, User, Flat, RegistrationKey, RegistrationKeyStatusEnum,
    PricingPlan, RoleEnum,
)
from app.handler.utils import handler_required

handler_bp = Blueprint("handler", __name__, url_prefix="/handler")


def _generate_key_code() -> str:
    return "SBL-" + secrets.token_hex(6).upper()


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
@handler_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated and isinstance(current_user, WebsiteHandler):
        return redirect(url_for("handler.dashboard"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        wh = WebsiteHandler.query.filter_by(email=email).first()
        if wh and wh.check_password(password) and wh.is_active:
            login_user(wh)
            return redirect(url_for("handler.dashboard"))
        flash("Invalid Website Handler email or password.", "danger")

    return render_template("handler/login.html")


@handler_bp.route("/logout")
@login_required
@handler_required
def logout():
    logout_user()
    flash("You have been signed out.", "info")
    return redirect(url_for("auth.login"))


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------
@handler_bp.route("/dashboard")
@login_required
@handler_required
def dashboard():
    total_societies = Society.query.count()
    active_societies = Society.query.filter_by(is_active=True).count()
    total_users = User.query.count()
    total_flats = Flat.query.count()
    unused_keys = RegistrationKey.query.filter_by(status=RegistrationKeyStatusEnum.UNUSED).count()
    recent_societies = Society.query.order_by(Society.created_at.desc()).limit(8).all()
    return render_template(
        "handler/dashboard.html",
        total_societies=total_societies, active_societies=active_societies,
        total_users=total_users, total_flats=total_flats,
        unused_keys=unused_keys, recent_societies=recent_societies,
    )


# ---------------------------------------------------------------------------
# Societies
# ---------------------------------------------------------------------------
@handler_bp.route("/societies")
@login_required
@handler_required
def societies():
    rows = Society.query.order_by(Society.created_at.desc()).all()
    stats = {}
    for s in rows:
        stats[s.id] = {
            "users": User.query.filter_by(society_id=s.id).count(),
            "flats": Flat.query.filter_by(society_id=s.id).count(),
            "admin": User.query.filter_by(society_id=s.id, is_primary_admin=True).first(),
        }
    return render_template("handler/societies.html", societies=rows, stats=stats)


@handler_bp.route("/societies/<int:society_id>/toggle-active", methods=["POST"])
@login_required
@handler_required
def toggle_society_active(society_id):
    s = Society.query.get_or_404(society_id)
    s.is_active = not s.is_active
    db.session.commit()
    flash(f"{s.name} is now {'active' if s.is_active else 'disabled'}.", "success")
    return redirect(url_for("handler.societies"))


# ---------------------------------------------------------------------------
# Registration Keys
# ---------------------------------------------------------------------------
@handler_bp.route("/registration-keys")
@login_required
@handler_required
def registration_keys():
    keys = RegistrationKey.query.order_by(RegistrationKey.created_at.desc()).all()
    return render_template("handler/registration_keys.html", keys=keys,
                            RegistrationKeyStatusEnum=RegistrationKeyStatusEnum)


@handler_bp.route("/registration-keys/new", methods=["POST"])
@login_required
@handler_required
def create_registration_key():
    note = request.form.get("note", "").strip() or None
    key = RegistrationKey(key_code=_generate_key_code(), note=note, issued_by_id=current_user.id)
    db.session.add(key)
    db.session.commit()
    flash(f"Registration key generated: {key.key_code}", "success")
    return redirect(url_for("handler.registration_keys"))


@handler_bp.route("/registration-keys/<int:key_id>/revoke", methods=["POST"])
@login_required
@handler_required
def revoke_registration_key(key_id):
    key = RegistrationKey.query.get_or_404(key_id)
    if key.status == RegistrationKeyStatusEnum.USED:
        flash("This key has already been used and can't be revoked.", "warning")
    else:
        key.status = RegistrationKeyStatusEnum.REVOKED
        db.session.commit()
        flash(f"Key {key.key_code} revoked.", "info")
    return redirect(url_for("handler.registration_keys"))


# ---------------------------------------------------------------------------
# Pricing Plans (shown on the public login page's Payment Chart)
# ---------------------------------------------------------------------------
@handler_bp.route("/pricing")
@login_required
@handler_required
def pricing():
    plans = PricingPlan.query.order_by(PricingPlan.sort_order).all()
    return render_template("handler/pricing.html", plans=plans)


@handler_bp.route("/pricing/new", methods=["POST"])
@login_required
@handler_required
def create_pricing_plan():
    from decimal import Decimal
    plan = PricingPlan(
        name=request.form["name"].strip(),
        billing_cycle_months=int(request.form["billing_cycle_months"]),
        price=Decimal(request.form["price"]),
        sort_order=int(request.form.get("sort_order") or 0),
    )
    db.session.add(plan)
    db.session.commit()
    flash(f"Pricing plan '{plan.name}' added.", "success")
    return redirect(url_for("handler.pricing"))


@handler_bp.route("/pricing/<int:plan_id>/toggle", methods=["POST"])
@login_required
@handler_required
def toggle_pricing_plan(plan_id):
    plan = PricingPlan.query.get_or_404(plan_id)
    plan.is_active = not plan.is_active
    db.session.commit()
    return redirect(url_for("handler.pricing"))


@handler_bp.route("/pricing/<int:plan_id>/delete", methods=["POST"])
@login_required
@handler_required
def delete_pricing_plan(plan_id):
    plan = PricingPlan.query.get_or_404(plan_id)
    db.session.delete(plan)
    db.session.commit()
    flash("Pricing plan removed.", "info")
    return redirect(url_for("handler.pricing"))
