import io
import base64
from datetime import datetime

import pyotp
import qrcode
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from flask import Blueprint, render_template, redirect, url_for, flash, request, session, current_app
from flask_login import login_user, logout_user, login_required, current_user

from app.extensions import db
from app.models import User, RoleEnum, Society
from app.auth.forms import LoginForm, RegisterForm, RegisterSocietyForm
from app.validators import validate_password_strength

auth_bp = Blueprint("auth", __name__, url_prefix="/auth")

RESET_TOKEN_SALT = "password-reset"
RESET_TOKEN_MAX_AGE = 60 * 60  # 1 hour


def _serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"])


def _find_society(name: str):
    """Case-insensitive society lookup by name."""
    if not name:
        return None
    return Society.query.filter(db.func.lower(Society.name) == name.strip().lower()).first()


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("admin.dashboard"))

    from app.models import PricingPlan
    pricing_plans = PricingPlan.query.filter_by(is_active=True).order_by(PricingPlan.sort_order).all()

    form = LoginForm()
    if form.validate_on_submit():
        society = _find_society(form.society_name.data)
        if not society:
            flash("No society found with that name. Check the spelling, or register a new society.", "danger")
            return render_template("auth/login.html", form=form, pricing_plans=pricing_plans)
        if not society.is_active:
            flash("This society's account has been disabled. Please contact the platform for help.", "danger")
            return render_template("auth/login.html", form=form, pricing_plans=pricing_plans)

        user = User.query.filter_by(society_id=society.id, email=form.email.data.lower().strip()).first()
        if user and user.check_password(form.password.data) and user.is_active:
            if user.is_2fa_enabled:
                session["pending_2fa_user_id"] = user.id
                session["pending_2fa_remember"] = bool(form.remember.data)
                session["pending_2fa_next"] = request.args.get("next")
                return redirect(url_for("auth.verify_2fa"))
            login_user(user, remember=form.remember.data)
            next_page = request.args.get("next")
            return redirect(next_page or url_for("admin.dashboard"))
        flash("Invalid society, email, or password.", "danger")
    return render_template("auth/login.html", form=form, pricing_plans=pricing_plans)


@auth_bp.route("/2fa/verify", methods=["GET", "POST"])
def verify_2fa():
    user_id = session.get("pending_2fa_user_id")
    if not user_id:
        return redirect(url_for("auth.login"))
    user = db.session.get(User, user_id)
    if not user or not user.is_2fa_enabled:
        session.pop("pending_2fa_user_id", None)
        return redirect(url_for("auth.login"))

    if request.method == "POST":
        code = request.form.get("code", "").strip().replace(" ", "")
        totp = pyotp.TOTP(user.totp_secret)
        if totp.verify(code, valid_window=1):
            remember = session.pop("pending_2fa_remember", False)
            next_page = session.pop("pending_2fa_next", None)
            session.pop("pending_2fa_user_id", None)
            login_user(user, remember=remember)
            flash("Signed in successfully.", "success")
            return redirect(next_page or url_for("admin.dashboard"))
        flash("Incorrect or expired code. Try again.", "danger")

    return render_template("auth/verify_2fa.html", email=user.email)


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    """Self-registration for members joining an EXISTING society. New
    accounts default to MEMBER role; an admin must link them to a flat."""
    form = RegisterForm()
    if form.validate_on_submit():
        society = _find_society(form.society_name.data)
        if not society:
            flash("No society found with that name. Ask your Managing Committee for the exact "
                  "society name, or register a new society instead.", "danger")
            return render_template("auth/register.html", form=form)

        email = form.email.data.lower().strip()
        if User.query.filter_by(society_id=society.id, email=email).first():
            flash("An account with this email already exists in this society.", "warning")
            return redirect(url_for("auth.login"))
        user = User(society_id=society.id, name=form.name.data, email=email,
                    phone=form.phone.data, role=RoleEnum.MEMBER)
        user.set_password(form.password.data)
        db.session.add(user)
        db.session.commit()
        flash("Account created. Please sign in.", "success")
        return redirect(url_for("auth.login"))
    return render_template("auth/register.html", form=form)


@auth_bp.route("/register-society", methods=["GET", "POST"])
def register_society():
    """Onboarding flow: create a brand-new Society plus its first Admin
    account, who automatically becomes that society's Primary Admin.
    Requires a valid, unused Registration Key issued by a Website Handler —
    contact the platform (see Contact Us on the login page) to get one."""
    form = RegisterSocietyForm()
    if form.validate_on_submit():
        from app.models import RegistrationKey, RegistrationKeyStatusEnum

        key_code = form.registration_key.data.strip().upper()
        reg_key = RegistrationKey.query.filter_by(key_code=key_code).first()
        if not reg_key:
            flash("That registration key was not found. Contact the platform via 'Contact Us' "
                  "on the login page to request one.", "danger")
            return render_template("auth/register_society.html", form=form)
        if reg_key.status != RegistrationKeyStatusEnum.UNUSED:
            flash(f"That registration key has already been {reg_key.status.value} and can't be used again.",
                  "danger")
            return render_template("auth/register_society.html", form=form)

        name = form.society_name.data.strip()
        if _find_society(name):
            flash(f"A society named '{name}' already exists. Use the regular sign-in or "
                  f"registration form instead.", "warning")
            return render_template("auth/register_society.html", form=form)

        society = Society(name=name, reg_no=(form.reg_no.data or "").strip() or None,
                           address=(form.address.data or "").strip() or None)
        db.session.add(society)
        db.session.flush()

        email = form.email.data.lower().strip()
        admin = User(society_id=society.id, name=form.admin_name.data, email=email,
                     role=RoleEnum.ADMIN, is_primary_admin=True)
        admin.set_password(form.password.data)
        db.session.add(admin)

        reg_key.status = RegistrationKeyStatusEnum.USED
        reg_key.used_by_society_id = society.id
        reg_key.used_at = datetime.utcnow()

        db.session.commit()

        flash(f"Society '{name}' created! You are its Primary Admin — please sign in.", "success")
        return redirect(url_for("auth.login"))
    return render_template("auth/register_society.html", form=form)


@auth_bp.route("/logout")
@login_required
def logout():
    logout_user()
    flash("You have been signed out.", "info")
    return redirect(url_for("auth.login"))


# ---------------------------------------------------------------------------
# Forgot / Reset Password
# ---------------------------------------------------------------------------
@auth_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if current_user.is_authenticated:
        return redirect(url_for("admin.dashboard"))

    if request.method == "POST":
        society_name = request.form.get("society_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        society = _find_society(society_name)
        user = (User.query.filter_by(society_id=society.id, email=email).first()
                if society else None)

        if user and user.is_active:
            token = _serializer().dumps({"user_id": user.id}, salt=RESET_TOKEN_SALT)
            reset_url = url_for("auth.reset_password", token=token, _external=True)
            from app.billing.mailer import email_document
            email_document(
                to_email=user.email,
                subject=f"Reset your SocietyByLaw password — {society.name}",
                body_text=(
                    f"Hi {user.name},\n\n"
                    f"We received a request to reset your SocietyByLaw password for "
                    f"{society.name}.\n\n"
                    f"Click the link below to set a new password. This link expires in "
                    f"1 hour and can only be used once:\n\n{reset_url}\n\n"
                    f"If you didn't request this, you can safely ignore this email — "
                    f"your password will stay unchanged."
                ),
            )
        # Always show the same message, whether or not a matching account was
        # found — this avoids leaking which society names / emails exist.
        flash("If that society and email match an active account, a password "
              "reset link has been sent to that email address.", "info")
        return redirect(url_for("auth.login"))

    return render_template("auth/forgot_password.html")


@auth_bp.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    if current_user.is_authenticated:
        return redirect(url_for("admin.dashboard"))

    try:
        data = _serializer().loads(token, salt=RESET_TOKEN_SALT, max_age=RESET_TOKEN_MAX_AGE)
    except SignatureExpired:
        flash("That password reset link has expired. Please request a new one.", "danger")
        return redirect(url_for("auth.forgot_password"))
    except BadSignature:
        flash("That password reset link is invalid.", "danger")
        return redirect(url_for("auth.forgot_password"))

    user = db.session.get(User, data.get("user_id"))
    if not user or not user.is_active:
        flash("That password reset link is no longer valid.", "danger")
        return redirect(url_for("auth.forgot_password"))

    if request.method == "POST":
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")
        pw_ok, pw_error = validate_password_strength(password)
        if not pw_ok:
            flash(pw_error, "danger")
        elif password != confirm:
            flash("Passwords do not match.", "danger")
        else:
            user.set_password(password)
            db.session.commit()
            flash("Your password has been reset. Please sign in.", "success")
            return redirect(url_for("auth.login"))

    return render_template("auth/reset_password.html", token=token)


# ---------------------------------------------------------------------------
# Two-Factor Authentication (optional, self-service, TOTP-based)
# ---------------------------------------------------------------------------
@auth_bp.route("/security")
@login_required
def security():
    return render_template("auth/security.html")


@auth_bp.route("/2fa/setup", methods=["GET", "POST"])
@login_required
def setup_2fa():
    if current_user.is_2fa_enabled:
        flash("Two-step authentication is already enabled.", "info")
        return redirect(url_for("auth.security"))

    if request.method == "POST":
        code = request.form.get("code", "").strip().replace(" ", "")
        pending_secret = session.get("pending_totp_secret")
        if not pending_secret:
            flash("Setup session expired. Start again.", "danger")
            return redirect(url_for("auth.setup_2fa"))

        totp = pyotp.TOTP(pending_secret)
        if totp.verify(code, valid_window=1):
            current_user.totp_secret = pending_secret
            current_user.is_2fa_enabled = True
            db.session.commit()
            session.pop("pending_totp_secret", None)
            flash("Two-step authentication is now enabled on your account.", "success")
            return redirect(url_for("auth.security"))
        flash("Incorrect code. Scan the QR code again and try the current 6-digit code.", "danger")

    secret = session.get("pending_totp_secret")
    if not secret:
        secret = pyotp.random_base32()
        session["pending_totp_secret"] = secret

    issuer = current_user.society.name if current_user.society else current_app.config["SOCIETY_NAME"]
    uri = pyotp.TOTP(secret).provisioning_uri(name=current_user.email, issuer_name=issuer)

    qr = qrcode.QRCode(box_size=6, border=2)
    qr.add_data(uri)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    qr_data_uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    return render_template("auth/setup_2fa.html", qr_data_uri=qr_data_uri, secret=secret)


@auth_bp.route("/2fa/disable", methods=["POST"])
@login_required
def disable_2fa():
    password = request.form.get("password", "")
    if not current_user.check_password(password):
        flash("Incorrect password. Two-step authentication was not disabled.", "danger")
        return redirect(url_for("auth.security"))
    current_user.is_2fa_enabled = False
    current_user.totp_secret = None
    db.session.commit()
    flash("Two-step authentication has been disabled.", "info")
    return redirect(url_for("auth.security"))


# ---------------------------------------------------------------------------
# Profile (Account Details / Settings / Theme)
# ---------------------------------------------------------------------------
@auth_bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    if request.method == "POST":
        current_user.name = request.form.get("name", current_user.name).strip()
        current_user.phone = request.form.get("phone", "").strip() or None
        new_password = request.form.get("new_password", "").strip()
        if new_password:
            current_password = request.form.get("current_password", "")
            if not current_user.check_password(current_password):
                flash("Current password is incorrect — profile details saved, but password unchanged.", "warning")
                db.session.commit()
                return redirect(url_for("auth.profile"))
            pw_ok, pw_error = validate_password_strength(new_password)
            if not pw_ok:
                flash(f"{pw_error} — password unchanged.", "warning")
                db.session.commit()
                return redirect(url_for("auth.profile"))
            current_user.set_password(new_password)
            flash("Profile and password updated.", "success")
        else:
            flash("Profile updated.", "success")
        db.session.commit()
        return redirect(url_for("auth.profile"))
    return render_template("auth/profile.html")


@auth_bp.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    if request.method == "POST":
        current_user.email_notifications = "email_notifications" in request.form
        db.session.commit()
        flash("Settings saved.", "success")
        return redirect(url_for("auth.settings"))
    return render_template("auth/settings.html")


@auth_bp.route("/theme", methods=["POST"])
@login_required
def set_theme():
    from app.models import ThemeEnum
    theme = request.form.get("theme", "system")
    try:
        current_user.theme_preference = ThemeEnum(theme)
        db.session.commit()
    except ValueError:
        pass
    return redirect(request.referrer or url_for("auth.profile"))


@auth_bp.route("/privacy-policy")
def privacy_policy():
    return render_template("auth/privacy_policy.html")
