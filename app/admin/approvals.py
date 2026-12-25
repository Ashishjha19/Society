"""
Maker-checker (approval) framework for the Admin Panel.

Design: exactly one ADMIN user is flagged `is_primary_admin=True` (set on
the very first `flask seed-admin` run). Any *other* ADMIN account is a
"secondary" admin. When a secondary admin attempts a destructive or
data-changing action (delete a user, change a role, delete a flat, etc.),
the action is NOT applied immediately — it's recorded as a PendingApproval.
The Primary Admin reviews it from Admin -> Approvals and can Approve
(applies the action) or Reject (discards it).

Each action type is registered exactly once with `@register_action(...)`,
so the SAME function runs the action whether it's applied immediately
(Primary Admin) or later on approval — there's only one code path per
action, avoiding logic drift between the two cases.
"""
from datetime import datetime
from flask_login import current_user

from app.extensions import db
from app.models import PendingApproval, ApprovalStatusEnum

ACTION_EXECUTORS = {}


def register_action(action_type):
    def decorator(fn):
        ACTION_EXECUTORS[action_type] = fn
        return fn
    return decorator


def submit_action(action_type: str, description: str, payload: dict):
    """
    Central entry point for any admin-only mutating action.

    Returns (executed: bool, result_message: str | None)
      - executed=True  -> action ran immediately (caller was Primary Admin)
      - executed=False -> action was queued for Primary Admin approval
    """
    if current_user.is_authenticated and current_user.is_primary_admin:
        executor = ACTION_EXECUTORS[action_type]
        result = executor(payload)
        return True, result

    approval = PendingApproval(
        action_type=action_type,
        description=description,
        payload_json=payload,
        requested_by_id=current_user.id,
    )
    db.session.add(approval)
    db.session.commit()
    return False, None


def apply_approval(approval: PendingApproval, reviewer, approve: bool, note: str = None):
    approval.reviewed_by_id = reviewer.id
    approval.reviewed_at = datetime.utcnow()
    approval.review_note = note
    result = None
    if approve:
        executor = ACTION_EXECUTORS.get(approval.action_type)
        if executor:
            result = executor(approval.payload_json)
        approval.status = ApprovalStatusEnum.APPROVED
    else:
        approval.status = ApprovalStatusEnum.REJECTED
    db.session.commit()
    return result


# ---------------------------------------------------------------------------
# Registered actions
# ---------------------------------------------------------------------------
@register_action("change_user_role")
def _exec_change_user_role(payload):
    from app.models import User, RoleEnum
    u = User.query.get(payload["user_id"])
    if u is None:
        return "Skipped: user not found"
    if u.is_primary_admin:
        return f"Skipped {u.email}: cannot change the Primary Admin's role"
    u.role = RoleEnum(payload["role"])
    db.session.commit()
    return None


@register_action("toggle_user_active")
def _exec_toggle_user_active(payload):
    from app.models import User
    u = User.query.get(payload["user_id"])
    if u is None:
        return "Skipped: user not found"
    if u.is_primary_admin:
        return f"Skipped {u.email}: cannot disable the Primary Admin"
    u.is_active_flag = not u.is_active_flag
    db.session.commit()
    return None


@register_action("bulk_set_active")
def _exec_bulk_set_active(payload):
    from app.models import User
    ids = payload.get("user_ids", [])
    make_active = payload.get("active", True)
    skipped = []
    changed = 0
    for uid in ids:
        u = User.query.get(uid)
        if u is None:
            skipped.append(f"{uid} (not found)")
            continue
        if u.is_primary_admin:
            skipped.append(f"{u.email} (cannot change the Primary Admin)")
            continue
        u.is_active_flag = make_active
        changed += 1
    db.session.commit()
    verb = "Activated" if make_active else "Deactivated"
    msg = f"{verb} {changed} user(s)."
    if skipped:
        msg += " Skipped: " + "; ".join(skipped)
    return msg


@register_action("delete_flat")
def _exec_delete_flat(payload):
    from app.models import Flat, Grievance
    f = Flat.query.get(payload["flat_id"])
    if f is None:
        return "Skipped: flat not found (already deleted?)"
    # Detach any grievance tickets referencing this flat rather than leaving
    # a dangling reference; bills/payments cascade-delete via the ORM
    # relationship already defined on Flat.
    Grievance.query.filter_by(flat_id=f.id).update({"flat_id": None})
    db.session.delete(f)
    db.session.commit()
    return None
