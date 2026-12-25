import enum
from decimal import Decimal
from datetime import datetime, date
from werkzeug.security import generate_password_hash, check_password_hash
from flask_login import UserMixin
from app.extensions import db


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------
class RoleEnum(str, enum.Enum):
    ADMIN = "admin"
    COMMITTEE = "committee"
    MEMBER = "member"


class UnitTypeEnum(str, enum.Enum):
    FLAT = "flat"
    SHOP = "shop"
    OTHER = "other"


class BHKEnum(str, enum.Enum):
    RK = "1rk"
    BHK1 = "1bhk"
    BHK1_5 = "1.5bhk"
    BHK2 = "2bhk"
    BHK2_5 = "2.5bhk"
    BHK3 = "3bhk"
    BHK3_5 = "3.5bhk"
    BHK4 = "4bhk"
    BHK4_PLUS = "4bhk+"
    NA = "na"  # not applicable — e.g. shops, or unspecified

    @property
    def label(self):
        return {
            "1rk": "1 RK", "1bhk": "1 BHK", "1.5bhk": "1.5 BHK", "2bhk": "2 BHK",
            "2.5bhk": "2.5 BHK", "3bhk": "3 BHK", "3.5bhk": "3.5 BHK", "4bhk": "4 BHK",
            "4bhk+": "4+ BHK", "na": "—",
        }[self.value]


class BillStatusEnum(str, enum.Enum):
    UNPAID = "unpaid"
    PARTIAL = "partial"
    PAID = "paid"
    OVERDUE = "overdue"


class GrievanceStatusEnum(str, enum.Enum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    RESOLVED = "resolved"
    ESCALATED = "escalated"


class PeriodicityEnum(str, enum.Enum):
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"


class ThemeEnum(str, enum.Enum):
    LIGHT = "light"
    DARK = "dark"
    SYSTEM = "system"


# ---------------------------------------------------------------------------
# Society (multi-tenant root) — every User, Flat, Layout, MaintenanceSlab,
# BreakageRule and Grievance belongs to exactly one Society. Members log in
# with their Society's name + email + password, so the same email address
# can exist in two different societies without conflict.
# ---------------------------------------------------------------------------
class Society(db.Model):
    __tablename__ = "societies"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(160), unique=True, nullable=False, index=True)
    reg_no = db.Column(db.String(60))
    address = db.Column(db.String(255))
    contact_email = db.Column(db.String(160))
    contact_phone = db.Column(db.String(20))
    upi_vpa = db.Column(db.String(120))
    logo_path = db.Column(db.String(255), nullable=True)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    users = db.relationship("User", back_populates="society")

    def __repr__(self):
        return f"<Society {self.name}>"

    def branding(self, app_config):
        """Returns (name, address, reg_no, logo_abs_path, upi_vpa) for PDFs/
        emails, falling back to the app-wide defaults in .env for any field
        the society hasn't set (e.g. a brand-new society with no custom logo
        uploaded yet)."""
        import os
        logo_path = self.logo_path
        if logo_path and not os.path.isabs(logo_path):
            base_dir = os.path.dirname(os.path.dirname(__file__))
            logo_path = os.path.join(base_dir, logo_path)
        if not logo_path:
            default_logo = app_config["SOCIETY_LOGO_PATH"]
            base_dir = os.path.dirname(os.path.dirname(__file__))
            logo_path = default_logo if os.path.isabs(default_logo) else os.path.join(base_dir, default_logo)
        return {
            "name": self.name or app_config["SOCIETY_NAME"],
            "address": self.address or app_config["SOCIETY_ADDRESS"],
            "reg_no": self.reg_no or app_config["SOCIETY_REG_NO"],
            "logo_path": logo_path,
            "upi_vpa": self.upi_vpa or app_config["UPI_VPA"],
        }


# ---------------------------------------------------------------------------
# Platform / Website Handler layer — sits ABOVE the per-society tenancy.
# A Website Handler is not a member of any Society; they operate the
# platform itself (issuing registration keys, managing pricing, viewing all
# societies). Kept as a fully separate model (not a User) since User rows
# are always scoped to exactly one society.
# ---------------------------------------------------------------------------
class WebsiteHandler(UserMixin, db.Model):
    __tablename__ = "website_handlers"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(160), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    is_active_flag = db.Column("is_active", db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def set_password(self, raw):
        self.password_hash = generate_password_hash(raw)

    def check_password(self, raw):
        return check_password_hash(self.password_hash, raw)

    @property
    def is_active(self):
        return self.is_active_flag

    def get_id(self):
        # Prefixed so Flask-Login's user_loader can tell a WebsiteHandler
        # session apart from a regular User session (they share ID space
        # but are different tables/account types).
        return f"wh-{self.id}"

    def __repr__(self):
        return f"<WebsiteHandler {self.email}>"


class RegistrationKeyStatusEnum(str, enum.Enum):
    UNUSED = "unused"
    USED = "used"
    REVOKED = "revoked"


class RegistrationKey(db.Model):
    """
    A one-time code a Website Handler issues to a prospective society.
    Without a valid, unused key, the self-service 'Register your Society'
    flow refuses to create a new Society.
    """
    __tablename__ = "registration_keys"

    id = db.Column(db.Integer, primary_key=True)
    key_code = db.Column(db.String(40), unique=True, nullable=False, index=True)
    note = db.Column(db.String(255))  # e.g. "For Sunrise CHS, requested via email 12-Aug"
    status = db.Column(db.Enum(RegistrationKeyStatusEnum), default=RegistrationKeyStatusEnum.UNUSED, nullable=False)
    issued_by_id = db.Column(db.Integer, db.ForeignKey("website_handlers.id"), nullable=False)
    used_by_society_id = db.Column(db.Integer, db.ForeignKey("societies.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    used_at = db.Column(db.DateTime, nullable=True)

    issued_by = db.relationship("WebsiteHandler")
    used_by_society = db.relationship("Society")


class PricingPlan(db.Model):
    """Editable pricing shown on the public login page's 'Payment Chart'."""
    __tablename__ = "pricing_plans"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(30), nullable=False)  # Monthly / Quarterly / Half-Yearly / Yearly
    billing_cycle_months = db.Column(db.Integer, nullable=False)
    price = db.Column(db.Numeric(10, 2), nullable=False)
    is_active = db.Column(db.Boolean, default=True)
    sort_order = db.Column(db.Integer, default=0)


# ---------------------------------------------------------------------------
# Users / Flats
# ---------------------------------------------------------------------------
class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    society_id = db.Column(db.Integer, db.ForeignKey("societies.id"), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(160), nullable=False, index=True)
    phone = db.Column(db.String(20))
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.Enum(RoleEnum), default=RoleEnum.MEMBER, nullable=False)
    is_active_flag = db.Column("is_active", db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # --- Two-factor authentication (optional, TOTP-based) ---
    totp_secret = db.Column(db.String(64), nullable=True)
    is_2fa_enabled = db.Column(db.Boolean, default=False)

    # --- Profile preferences ---
    theme_preference = db.Column(db.Enum(ThemeEnum), default=ThemeEnum.SYSTEM, nullable=False)
    email_notifications = db.Column(db.Boolean, default=True)

    # --- Maker-checker: exactly one ADMIN per Society is the Primary Admin.
    # Any other ADMIN account in the same Society is a "secondary" admin
    # whose delete/change actions must be approved by the Primary Admin
    # before they take effect. ---
    is_primary_admin = db.Column(db.Boolean, default=False)

    society = db.relationship("Society", back_populates="users")

    __table_args__ = (
        db.UniqueConstraint("society_id", "email", name="uq_society_email"),
    )

    flats = db.relationship("Flat", back_populates="owner", foreign_keys="Flat.owner_id")
    grievances = db.relationship("Grievance", back_populates="raised_by", foreign_keys="Grievance.raised_by_id")

    def set_password(self, raw):
        self.password_hash = generate_password_hash(raw)

    def check_password(self, raw):
        return check_password_hash(self.password_hash, raw)

    @property
    def is_active(self):
        return self.is_active_flag

    def is_admin(self):
        return self.role == RoleEnum.ADMIN

    def is_committee(self):
        return self.role in (RoleEnum.ADMIN, RoleEnum.COMMITTEE)

    def needs_approval_for_changes(self):
        """True for a 'secondary' admin whose destructive/change actions
        must be queued for the Primary Admin's approval instead of applied
        immediately. Non-admins are governed by their own role checks
        elsewhere and this flag is not consulted for them."""
        return self.is_admin() and not self.is_primary_admin

    def __repr__(self):
        return f"<User {self.email} ({self.role.value})>"


class ApprovalStatusEnum(str, enum.Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class PendingApproval(db.Model):
    """
    Maker-checker queue: when a *secondary* admin (any ADMIN who is not the
    Primary Admin) attempts a destructive or data-changing action, the
    action is recorded here instead of being applied immediately. The
    Primary Admin reviews and Approves (applies it) or Rejects (discards it)
    from the Admin -> Approvals screen.
    """
    __tablename__ = "pending_approvals"

    id = db.Column(db.Integer, primary_key=True)
    action_type = db.Column(db.String(50), nullable=False)  # e.g. "delete_user", "change_user_role"
    description = db.Column(db.String(255), nullable=False)  # human-readable summary shown to the Primary Admin
    payload_json = db.Column(db.JSON, default=dict)  # data needed to replay the action on approval

    requested_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    reviewed_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)

    status = db.Column(db.Enum(ApprovalStatusEnum), default=ApprovalStatusEnum.PENDING, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    review_note = db.Column(db.String(255), nullable=True)

    requested_by = db.relationship("User", foreign_keys=[requested_by_id])
    reviewed_by = db.relationship("User", foreign_keys=[reviewed_by_id])


class Layout(db.Model):
    """
    A maintenance "layout" (template) that a Flat is tagged with — groups a
    named set of custom charge components (Water, Security, Federation,
    Electricity, etc.) that apply to every flat tagged with this layout.
    A society can define multiple layouts (e.g. "Standard Wing", "Premium
    Wing with lift + gym") each with its own component rules.
    """
    __tablename__ = "layouts"

    id = db.Column(db.Integer, primary_key=True)
    society_id = db.Column(db.Integer, db.ForeignKey("societies.id"), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    description = db.Column(db.String(255))
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    flats = db.relationship("Flat", back_populates="layout")
    rules = db.relationship("BreakageRule", back_populates="layout", cascade="all, delete-orphan")

    __table_args__ = (db.UniqueConstraint("society_id", "name", name="uq_society_layout_name"),)

    def __repr__(self):
        return f"<Layout {self.name}>"


class Flat(db.Model):
    """A unit (flat/shop) in the society — the billing unit."""
    __tablename__ = "flats"

    id = db.Column(db.Integer, primary_key=True)
    society_id = db.Column(db.Integer, db.ForeignKey("societies.id"), nullable=False)
    wing = db.Column(db.String(10))
    flat_no = db.Column(db.String(20), nullable=False)
    floor = db.Column(db.Integer)
    unit_type = db.Column(db.Enum(UnitTypeEnum), default=UnitTypeEnum.FLAT, nullable=False)
    bhk_type = db.Column(db.Enum(BHKEnum), default=BHKEnum.NA, nullable=False)
    carpet_area_sqft = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    layout_id = db.Column(db.Integer, db.ForeignKey("layouts.id"), nullable=True)
    is_occupied = db.Column(db.Boolean, default=True)

    # --- Double-entry accounting: this unit's individual sub-ledgers ---
    # (nullable — populated lazily by the accounting engine the first time
    # a flat is billed, so existing flats/societies created before this
    # feature don't need a backfill migration to keep working).
    receivable_ledger_id = db.Column(db.Integer, db.ForeignKey("coa_accounts.id"), nullable=True)
    advance_ledger_id = db.Column(db.Integer, db.ForeignKey("coa_accounts.id"), nullable=True)

    owner = db.relationship("User", back_populates="flats", foreign_keys=[owner_id])
    layout = db.relationship("Layout", back_populates="flats")
    society = db.relationship("Society")
    bills = db.relationship("Bill", back_populates="flat", cascade="all, delete-orphan")
    receivable_ledger = db.relationship("ChartOfAccount", foreign_keys=[receivable_ledger_id])
    advance_ledger = db.relationship("ChartOfAccount", foreign_keys=[advance_ledger_id])

    __table_args__ = (db.UniqueConstraint("society_id", "wing", "flat_no", name="uq_society_wing_flat"),)

    @property
    def display_name(self):
        return f"{self.wing + '-' if self.wing else ''}{self.flat_no}"

    def __repr__(self):
        return f"<Flat {self.display_name}>"


# ---------------------------------------------------------------------------
# Maintenance rate configuration — Bye-law 66-71 (Model Bye-laws 2014)
# ---------------------------------------------------------------------------
class MaintenanceSlab(db.Model):
    """Area-wise slab rate, separately configurable for flats vs shops."""
    __tablename__ = "maintenance_slabs"

    id = db.Column(db.Integer, primary_key=True)
    society_id = db.Column(db.Integer, db.ForeignKey("societies.id"), nullable=False)
    unit_type = db.Column(db.Enum(UnitTypeEnum), default=UnitTypeEnum.FLAT, nullable=False)
    min_area_sqft = db.Column(db.Numeric(10, 2), nullable=False)
    max_area_sqft = db.Column(db.Numeric(10, 2), nullable=True)  # null = open-ended
    rate_per_sqft = db.Column(db.Numeric(10, 2), nullable=False)
    base_fixed_amount = db.Column(db.Numeric(10, 2), default=0)  # flat component (Bye-law 66: equal common charges)
    periodicity = db.Column(db.Enum(PeriodicityEnum), default=PeriodicityEnum.MONTHLY, nullable=False)
    effective_from = db.Column(db.Date, default=date.today)
    is_active = db.Column(db.Boolean, default=True)


class BreakageRule(db.Model):
    """
    Custom breakage / component rule engine.
    Allows society to define extra line-items (sinking fund %, repair fund,
    parking, non-occupancy charge, festival fund, water, security,
    federation, electricity, etc.) applied on top of the base slab, each
    independently configurable.

    A rule can optionally be scoped to a specific Layout (layout_id set) —
    in which case it only applies to flats tagged with that Layout. Rules
    with layout_id=None are "global" and apply to every flat in the same
    Society regardless of its layout.
    """
    __tablename__ = "breakage_rules"

    id = db.Column(db.Integer, primary_key=True)
    society_id = db.Column(db.Integer, db.ForeignKey("societies.id"), nullable=False)
    name = db.Column(db.String(120), nullable=False)  # e.g. "Water", "Security", "Federation", "Electricity"
    byelaw_reference = db.Column(db.String(50))        # e.g. "Bye-law 68 - Sinking Fund"
    calc_type = db.Column(db.String(20), nullable=False, default="percent")  # percent | fixed | per_sqft
    value = db.Column(db.Numeric(10, 4), nullable=False)  # % or ₹ amount or ₹/sqft
    applies_to = db.Column(db.Enum(UnitTypeEnum), nullable=True)  # null = all unit types
    layout_id = db.Column(db.Integer, db.ForeignKey("layouts.id"), nullable=True)  # null = applies to all layouts
    is_active = db.Column(db.Boolean, default=True)
    sort_order = db.Column(db.Integer, default=0)

    layout = db.relationship("Layout", back_populates="rules")


# ---------------------------------------------------------------------------
# Billing
# ---------------------------------------------------------------------------
class Bill(db.Model):
    __tablename__ = "bills"

    id = db.Column(db.Integer, primary_key=True)
    flat_id = db.Column(db.Integer, db.ForeignKey("flats.id"), nullable=False)
    bill_number = db.Column(db.String(40), unique=True, nullable=False)
    period_start = db.Column(db.Date, nullable=False)
    period_end = db.Column(db.Date, nullable=False)
    due_date = db.Column(db.Date, nullable=False)

    base_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    breakage_breakdown_json = db.Column(db.JSON, default=dict)  # {"Sinking Fund": 250.0, ...}
    arrears_amount = db.Column(db.Numeric(10, 2), default=0)
    late_fee_amount = db.Column(db.Numeric(10, 2), default=0)
    total_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    amount_paid = db.Column(db.Numeric(10, 2), default=0)

    status = db.Column(db.Enum(BillStatusEnum), default=BillStatusEnum.UNPAID, nullable=False)
    pdf_path = db.Column(db.String(255))
    generated_at = db.Column(db.DateTime, default=datetime.utcnow)
    emailed_at = db.Column(db.DateTime, nullable=True)

    # Double-entry trace: the journal entry posted when this bill was
    # generated (nullable: bills from before ledger sync have none).
    journal_entry_id = db.Column(db.Integer, db.ForeignKey("journal_entries.id"), nullable=True)

    flat = db.relationship("Flat", back_populates="bills")
    payments = db.relationship("Payment", back_populates="bill", cascade="all, delete-orphan")
    journal_entry = db.relationship("JournalEntry", foreign_keys=[journal_entry_id])

    @property
    def balance_due_decimal(self):
        """Precise Decimal balance — use this for any arithmetic/comparison
        (e.g. validating a payment amount). Going through float() first, as
        the old .balance_due did, introduces binary floating-point rounding
        error (e.g. 1800.81 becomes 1800.80999999999994...) which could
        silently reject a payment for the exact remaining balance."""
        return Decimal(str(self.total_amount)) - Decimal(str(self.amount_paid or 0))

    @property
    def balance_due(self):
        """Float version, kept for existing display/formatting call sites."""
        return float(self.balance_due_decimal)

    def is_overdue(self):
        return self.status != BillStatusEnum.PAID and date.today() > self.due_date


class Payment(db.Model):
    __tablename__ = "payments"

    id = db.Column(db.Integer, primary_key=True)
    bill_id = db.Column(db.Integer, db.ForeignKey("bills.id"), nullable=False)
    amount = db.Column(db.Numeric(10, 2), nullable=False)
    paid_on = db.Column(db.Date, default=date.today)
    mode = db.Column(db.String(30), default="UPI")  # UPI, Cash, Cheque, NEFT
    reference_no = db.Column(db.String(80))
    recorded_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Double-entry trace: the journal entry posted for this exact payment.
    journal_entry_id = db.Column(db.Integer, db.ForeignKey("journal_entries.id"), nullable=True)

    bill = db.relationship("Bill", back_populates="payments")
    journal_entry = db.relationship("JournalEntry", foreign_keys=[journal_entry_id])


# ---------------------------------------------------------------------------
# Grievance Portal
# ---------------------------------------------------------------------------
class Grievance(db.Model):
    __tablename__ = "grievances"

    id = db.Column(db.Integer, primary_key=True)
    society_id = db.Column(db.Integer, db.ForeignKey("societies.id"), nullable=False)
    ticket_no = db.Column(db.String(30), unique=True, nullable=False)
    flat_id = db.Column(db.Integer, db.ForeignKey("flats.id"), nullable=True)
    raised_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    category = db.Column(db.String(60), default="General")  # Plumbing, Electrical, Security, Cleanliness...
    subject = db.Column(db.String(150), nullable=False)
    description = db.Column(db.Text, nullable=False)
    photo_path = db.Column(db.String(255), nullable=True)
    status = db.Column(db.Enum(GrievanceStatusEnum), default=GrievanceStatusEnum.OPEN, nullable=False)
    assigned_to_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    resolved_at = db.Column(db.DateTime, nullable=True)
    escalated_at = db.Column(db.DateTime, nullable=True)

    raised_by = db.relationship("User", back_populates="grievances", foreign_keys=[raised_by_id])
    assigned_to = db.relationship("User", foreign_keys=[assigned_to_id])
    flat = db.relationship("Flat")
    comments = db.relationship("GrievanceComment", back_populates="grievance", cascade="all, delete-orphan")

    def days_open(self):
        end = self.resolved_at or datetime.utcnow()
        return (end - self.created_at).days


class GrievanceComment(db.Model):
    __tablename__ = "grievance_comments"

    id = db.Column(db.Integer, primary_key=True)
    grievance_id = db.Column(db.Integer, db.ForeignKey("grievances.id"), nullable=False)
    author_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    comment = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    grievance = db.relationship("Grievance", back_populates="comments")
    author = db.relationship("User")


# ---------------------------------------------------------------------------
# Announcements — admin-posted notices shown on the society's dashboard
# ---------------------------------------------------------------------------
class Announcement(db.Model):
    __tablename__ = "announcements"

    id = db.Column(db.Integer, primary_key=True)
    society_id = db.Column(db.Integer, db.ForeignKey("societies.id"), nullable=False)
    title = db.Column(db.String(150), nullable=False)
    message = db.Column(db.Text, nullable=False)
    posted_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    society = db.relationship("Society")
    posted_by = db.relationship("User")


# ---------------------------------------------------------------------------
# AI Chatbot / generated legal documents
# ---------------------------------------------------------------------------
class ChatLog(db.Model):
    __tablename__ = "chat_logs"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    question = db.Column(db.Text, nullable=False)
    answer = db.Column(db.Text, nullable=False)
    language = db.Column(db.String(5), default="en")  # en | hi | mr
    sources_json = db.Column(db.JSON, default=list)  # [{"byelaw_no": 68, "page": 41}, ...]
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class GeneratedDocument(db.Model):
    """AGM Notice / NOC / Defaulter Letter generated via the AI assistant."""
    __tablename__ = "generated_documents"

    id = db.Column(db.Integer, primary_key=True)
    society_id = db.Column(db.Integer, db.ForeignKey("societies.id"), nullable=False)
    doc_type = db.Column(db.String(30), nullable=False)  # agm_notice | noc | defaulter_letter
    title = db.Column(db.String(200))
    flat_id = db.Column(db.Integer, db.ForeignKey("flats.id"), nullable=True)
    generated_by_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    pdf_path = db.Column(db.String(255))
    meta_json = db.Column(db.JSON, default=dict)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    generated_by = db.relationship("User", foreign_keys=[generated_by_id])
    flat = db.relationship("Flat", foreign_keys=[flat_id])
