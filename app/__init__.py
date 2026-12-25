import os
from flask import Flask
from app.config import config_by_name
from app.extensions import db, login_manager, migrate, mail


def create_app(config_name=None):
    config_name = config_name or os.environ.get("FLASK_ENV", "production")
    app = Flask(__name__)
    app.config.from_object(config_by_name.get(config_name, config_by_name["production"]))

    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

    # --- extensions ---
    db.init_app(app)
    login_manager.init_app(app)
    migrate.init_app(app, db)
    mail.init_app(app)

    from app.models import User, WebsiteHandler
    from app.accounting import models as accounting_models  # noqa: F401 — registers CoA/Journal tables

    @login_manager.user_loader
    def load_user(user_id):
        if isinstance(user_id, str) and user_id.startswith("wh-"):
            return db.session.get(WebsiteHandler, int(user_id[3:]))
        return db.session.get(User, int(user_id))

    # --- blueprints ---
    from app.auth.routes import auth_bp
    from app.admin.routes import admin_bp
    from app.maintenance.routes import maintenance_bp
    from app.billing.routes import billing_bp
    from app.grievance.routes import grievance_bp
    from app.chatbot.routes import chatbot_bp
    from app.handler.routes import handler_bp
    from app.accounting.routes import accounting_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(maintenance_bp)
    app.register_blueprint(billing_bp)
    app.register_blueprint(grievance_bp)
    app.register_blueprint(chatbot_bp)
    app.register_blueprint(handler_bp)
    app.register_blueprint(accounting_bp)

    # --- keep the two account types (society Users vs. platform
    # WebsiteHandlers) from ever crossing into each other's routes ---
    @app.before_request
    def route_guard():
        from flask import request, redirect, url_for
        from flask_login import current_user
        if not current_user.is_authenticated:
            return
        endpoint = request.endpoint or ""
        is_handler_account = isinstance(current_user, WebsiteHandler)
        is_handler_route = endpoint.startswith("handler.") or endpoint == "static" or endpoint == "service_worker"
        if is_handler_account and not is_handler_route:
            return redirect(url_for("handler.dashboard"))
        if not is_handler_account and endpoint.startswith("handler."):
            return redirect(url_for("admin.dashboard"))

    # --- template globals ---
    @app.context_processor
    def inject_society():
        from flask_login import current_user
        pending_count = 0
        pending_preview = []
        society_name = app.config["SOCIETY_NAME"]
        society_reg_no = app.config["SOCIETY_REG_NO"]

        # Only regular society Users have is_admin()/society/etc. — a
        # WebsiteHandler (or anonymous visitor) never does, so guard first.
        if current_user.is_authenticated and isinstance(current_user, User):
            if current_user.is_admin() and current_user.is_primary_admin:
                from app.models import PendingApproval, ApprovalStatusEnum
                base_q = (PendingApproval.query
                          .join(User, PendingApproval.requested_by_id == User.id)
                          .filter(User.society_id == current_user.society_id)
                          .filter(PendingApproval.status == ApprovalStatusEnum.PENDING))
                pending_count = base_q.count()
                pending_preview = base_q.order_by(PendingApproval.created_at.desc()).limit(5).all()
            if current_user.society:
                society_name = current_user.society.name
                society_reg_no = current_user.society.reg_no or ""

        return {
            "SOCIETY_NAME": society_name,
            "SOCIETY_REG_NO": society_reg_no,
            "pending_approvals_badge": pending_count,
            "pending_approvals_preview": pending_preview,
        }

    # --- CLI ---
    from app.cli import register_cli
    register_cli(app)

    @app.route("/")
    def index():
        from flask import redirect, url_for
        from flask_login import current_user
        if current_user.is_authenticated:
            if isinstance(current_user, WebsiteHandler):
                return redirect(url_for("handler.dashboard"))
            return redirect(url_for("admin.dashboard"))
        return redirect(url_for("auth.login"))

    @app.route("/service-worker.js")
    def service_worker():
        # Served from the root path (not /static/) so its default scope
        # covers the whole app, not just the static folder — needed for the
        # offline fallback to work on navigations like /billing/bills, etc.
        from flask import send_from_directory
        return send_from_directory(app.static_folder, "service-worker.js",
                                    mimetype="application/javascript")

    @app.route("/contact-us", methods=["GET", "POST"])
    def contact_us():
        from flask import render_template, request, flash, redirect, url_for
        from flask_login import current_user
        from app.billing.mailer import email_document

        if request.method == "POST":
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip()
            message = request.form.get("message", "").strip()
            if not name or not email or not message:
                flash("Please fill in your name, email, and message.", "danger")
                return redirect(url_for("contact_us"))

            society = None
            if current_user.is_authenticated and isinstance(current_user, User):
                society = current_user.society
            # Platform-level inquiries (no society context, e.g. from the
            # public login page) go to the Website Handler's own inbox.
            to_email = (society.contact_email if society and society.contact_email
                        else app.config.get("WEBSITE_HANDLER_EMAIL") or app.config["MAIL_USERNAME"])
            if to_email:
                ok, err = email_document(
                    to_email=to_email,
                    subject=f"[SocietyByLaw Contact] {name}",
                    body_text=f"From: {name} <{email}>\n\n{message}",
                )
                if ok:
                    flash("Your message has been sent. We'll get back to you.", "success")
                else:
                    flash(f"Could not send your message: {err}", "danger")
            else:
                flash("No contact email is configured yet.", "warning")
            return redirect(url_for("contact_us"))

        return render_template("shared/contact_us.html")

    @app.errorhandler(404)
    def not_found(e):
        from flask import render_template
        return render_template("shared/error.html", code=404, message="Page not found"), 404

    @app.errorhandler(403)
    def forbidden(e):
        from flask import render_template
        return render_template("shared/error.html", code=403, message="Access denied"), 403

    return app
