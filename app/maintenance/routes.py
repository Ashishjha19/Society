from decimal import Decimal
from datetime import date, datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user

from app.extensions import db
from app.models import MaintenanceSlab, BreakageRule, Layout, Flat, UnitTypeEnum, PeriodicityEnum
from app.utils import admin_required

maintenance_bp = Blueprint("maintenance", __name__, url_prefix="/maintenance")


@maintenance_bp.route("/slabs")
@login_required
@admin_required
def slabs():
    rows = (MaintenanceSlab.query.filter_by(society_id=current_user.society_id)
            .order_by(MaintenanceSlab.unit_type, MaintenanceSlab.min_area_sqft).all())
    return render_template("maintenance/slabs.html", slabs=rows, UnitTypeEnum=UnitTypeEnum,
                            PeriodicityEnum=PeriodicityEnum)


@maintenance_bp.route("/slabs/new", methods=["POST"])
@login_required
@admin_required
def create_slab():
    s = MaintenanceSlab(
        society_id=current_user.society_id,
        unit_type=UnitTypeEnum(request.form["unit_type"]),
        min_area_sqft=Decimal(request.form["min_area_sqft"]),
        max_area_sqft=Decimal(request.form["max_area_sqft"]) if request.form.get("max_area_sqft") else None,
        rate_per_sqft=Decimal(request.form["rate_per_sqft"]),
        base_fixed_amount=Decimal(request.form.get("base_fixed_amount") or 0),
        periodicity=PeriodicityEnum(request.form.get("periodicity", "monthly")),
        effective_from=(
            datetime.strptime(request.form["effective_from"], "%Y-%m-%d").date()
            if request.form.get("effective_from") else date.today()
        ),
    )
    db.session.add(s)
    db.session.commit()
    flash("Slab added.", "success")
    return redirect(url_for("maintenance.slabs"))


@maintenance_bp.route("/slabs/<int:slab_id>/toggle", methods=["POST"])
@login_required
@admin_required
def toggle_slab(slab_id):
    s = MaintenanceSlab.query.filter_by(id=slab_id, society_id=current_user.society_id).first_or_404()
    s.is_active = not s.is_active
    db.session.commit()
    return redirect(url_for("maintenance.slabs"))


# ---------------------------------------------------------------------------
# Layouts — a flat is tagged with exactly one Layout, and each Layout can
# define its own set of custom maintenance rules (Water, Security,
# Federation, Electricity, etc.) that only apply to flats tagged with it.
# ---------------------------------------------------------------------------
@maintenance_bp.route("/layouts")
@login_required
@admin_required
def layouts():
    sid = current_user.society_id
    rows = Layout.query.filter_by(society_id=sid).order_by(Layout.name).all()
    flat_counts = {l.id: Flat.query.filter_by(layout_id=l.id, society_id=sid).count() for l in rows}
    return render_template("maintenance/layouts.html", layouts=rows, flat_counts=flat_counts,
                            UnitTypeEnum=UnitTypeEnum)


@maintenance_bp.route("/layouts/new", methods=["POST"])
@login_required
@admin_required
def create_layout():
    sid = current_user.society_id
    name = request.form.get("name", "").strip()
    if not name:
        flash("Layout name is required.", "danger")
        return redirect(url_for("maintenance.layouts"))
    if Layout.query.filter_by(society_id=sid, name=name).first():
        flash(f"A layout named '{name}' already exists.", "warning")
        return redirect(url_for("maintenance.layouts"))
    layout = Layout(society_id=sid, name=name, description=request.form.get("description", "").strip() or None)
    db.session.add(layout)
    db.session.commit()
    flash(f"Layout '{name}' created. Add its custom rules (Water, Security, etc.) below.", "success")
    return redirect(url_for("maintenance.layouts"))


def _get_own_layout(layout_id):
    return Layout.query.filter_by(id=layout_id, society_id=current_user.society_id).first_or_404()


@maintenance_bp.route("/layouts/<int:layout_id>/toggle", methods=["POST"])
@login_required
@admin_required
def toggle_layout(layout_id):
    layout = _get_own_layout(layout_id)
    layout.is_active = not layout.is_active
    db.session.commit()
    return redirect(url_for("maintenance.layouts"))


@maintenance_bp.route("/layouts/<int:layout_id>/rules/new", methods=["POST"])
@login_required
@admin_required
def create_layout_rule(layout_id):
    layout = _get_own_layout(layout_id)
    applies_to = request.form.get("applies_to")
    r = BreakageRule(
        society_id=current_user.society_id,
        name=request.form["name"],
        byelaw_reference=request.form.get("byelaw_reference"),
        calc_type=request.form["calc_type"],
        value=Decimal(request.form["value"]),
        applies_to=UnitTypeEnum(applies_to) if applies_to else None,
        layout_id=layout.id,
        sort_order=int(request.form.get("sort_order") or 0),
    )
    db.session.add(r)
    db.session.commit()
    flash(f"'{r.name}' added to layout '{layout.name}'.", "success")
    return redirect(url_for("maintenance.layouts"))


@maintenance_bp.route("/breakage-rules")
@login_required
@admin_required
def breakage_rules():
    rules = (BreakageRule.query.filter_by(society_id=current_user.society_id, layout_id=None)
             .order_by(BreakageRule.sort_order).all())
    return render_template("maintenance/breakage_rules.html", rules=rules, UnitTypeEnum=UnitTypeEnum)


@maintenance_bp.route("/breakage-rules/new", methods=["POST"])
@login_required
@admin_required
def create_breakage_rule():
    applies_to = request.form.get("applies_to")
    r = BreakageRule(
        society_id=current_user.society_id,
        name=request.form["name"],
        byelaw_reference=request.form.get("byelaw_reference"),
        calc_type=request.form["calc_type"],
        value=Decimal(request.form["value"]),
        applies_to=UnitTypeEnum(applies_to) if applies_to else None,
        layout_id=None,  # global rule — applies regardless of a flat's layout
        sort_order=int(request.form.get("sort_order") or 0),
    )
    db.session.add(r)
    db.session.commit()
    flash("Breakage rule added.", "success")
    return redirect(url_for("maintenance.breakage_rules"))


@maintenance_bp.route("/breakage-rules/<int:rule_id>/toggle", methods=["POST"])
@login_required
@admin_required
def toggle_rule(rule_id):
    r = BreakageRule.query.filter_by(id=rule_id, society_id=current_user.society_id).first_or_404()
    r.is_active = not r.is_active
    db.session.commit()
    return redirect(url_for("maintenance.breakage_rules"))
