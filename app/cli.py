import click
from datetime import date
from app.extensions import db


def register_cli(app):
    @app.cli.command("seed-admin")
    @click.argument("email")
    @click.argument("password")
    @click.argument("name")
    @click.argument("society_name")
    def seed_admin(email, password, name, society_name):
        """Create an Admin user for a Society (creating the Society if it
        doesn't exist yet):
          flask seed-admin admin@x.com pass123 "Admin Name" "My Housing Society"
        The first admin of a Society automatically becomes its Primary Admin
        (see the maker-checker approval feature)."""
        from app.models import User, RoleEnum, Society

        society = Society.query.filter(db.func.lower(Society.name) == society_name.strip().lower()).first()
        if not society:
            society = Society(name=society_name.strip())
            db.session.add(society)
            db.session.flush()
            click.echo(f"Created new Society: {society.name}")

        if User.query.filter_by(society_id=society.id, email=email).first():
            click.echo(f"User {email} already exists in '{society.name}'.")
            return

        is_first_admin = User.query.filter_by(society_id=society.id, role=RoleEnum.ADMIN).first() is None
        u = User(society_id=society.id, name=name, email=email, role=RoleEnum.ADMIN,
                 is_primary_admin=is_first_admin)
        u.set_password(password)
        db.session.add(u)
        db.session.commit()
        tag = " (Primary Admin)" if is_first_admin else " (secondary admin — actions need Primary Admin approval)"
        click.echo(f"Admin created: {email}{tag} in society '{society.name}'")

    @app.cli.command("make-primary-admin")
    @click.argument("email")
    @click.argument("society_name")
    def make_primary_admin(email, society_name):
        """Transfer the Primary Admin role to a different existing admin
        WITHIN THE SAME SOCIETY:
          flask make-primary-admin newemail@x.com "My Housing Society" """
        from app.models import User, RoleEnum, Society
        society = Society.query.filter(db.func.lower(Society.name) == society_name.strip().lower()).first()
        if not society:
            click.echo(f"No society found named '{society_name}'.")
            return
        u = User.query.filter_by(society_id=society.id, email=email).first()
        if not u:
            click.echo(f"No user found with email {email} in society '{society.name}'.")
            return
        if u.role != RoleEnum.ADMIN:
            click.echo(f"{email} is not an admin (role={u.role.value}). Promote them first.")
            return
        # Only clear the primary flag for admins in the SAME society — other
        # societies' primary admins must never be touched by this command.
        User.query.filter_by(society_id=society.id, is_primary_admin=True).update({"is_primary_admin": False})
        u.is_primary_admin = True
        db.session.commit()
        click.echo(f"{email} is now the Primary Admin of '{society.name}'.")

    @app.cli.command("seed-demo")
    def seed_demo():
        """Populate a demo Society with flats, slabs, breakage rules, a
        layout, an admin and a member, for local testing."""
        from app.models import (
            User, RoleEnum, Flat, UnitTypeEnum, BHKEnum, MaintenanceSlab, BreakageRule,
            PeriodicityEnum, Layout, Society,
        )

        society = Society.query.filter_by(name="Sunrise Co-operative Housing Society Ltd.").first()
        if not society:
            society = Society(
                name="Sunrise Co-operative Housing Society Ltd.",
                reg_no="MH/12345/2001",
                address="123, Sample Road, Mumbai - 400001",
                contact_email="admin@societybylaw.example.com",
                upi_vpa="sunrisesociety@upi",
            )
            db.session.add(society)
            db.session.flush()
        sid = society.id

        if not User.query.filter_by(society_id=sid, role=RoleEnum.ADMIN).first():
            admin = User(society_id=sid, name="Society Admin", email="admin@societybylaw.example.com",
                         role=RoleEnum.ADMIN, is_primary_admin=True)
            admin.set_password("Admin@123")
            db.session.add(admin)

        member = User.query.filter_by(society_id=sid, email="member@societybylaw.example.com").first()
        if not member:
            member = User(society_id=sid, name="Ramesh Kulkarni", email="member@societybylaw.example.com",
                          role=RoleEnum.MEMBER)
            member.set_password("Member@123")
            db.session.add(member)
            db.session.flush()

        # --- Second (secondary) admin — for testing the maker-checker approval feature ---
        if not User.query.filter_by(society_id=sid, email="secondadmin@societybylaw.example.com").first():
            second_admin = User(society_id=sid, name="Priya Deshmukh", email="secondadmin@societybylaw.example.com",
                                 phone="9820011223", role=RoleEnum.ADMIN, is_primary_admin=False)
            second_admin.set_password("Admin@123")
            db.session.add(second_admin)

        # --- 4 more demo members (5 total including Ramesh above) ---
        demo_members_data = [
            ("Sunita Patil", "sunita.patil@societybylaw.example.com", "9820011224"),
            ("Amit Shah", "amit.shah@societybylaw.example.com", "9820011225"),
            ("Kavita Joshi", "kavita.joshi@societybylaw.example.com", "9820011226"),
            ("Rahul Verma", "rahul.verma@societybylaw.example.com", "9820011227"),
        ]
        demo_members = {}
        for name, email, phone in demo_members_data:
            m = User.query.filter_by(society_id=sid, email=email).first()
            if not m:
                m = User(society_id=sid, name=name, email=email, phone=phone, role=RoleEnum.MEMBER)
                m.set_password("Member@123")
                db.session.add(m)
                db.session.flush()
            demo_members[email] = m

        layout = Layout.query.filter_by(society_id=sid, name="Standard Wing").first()
        if not layout:
            layout = Layout(society_id=sid, name="Standard Wing",
                             description="Default layout with Water, Security, Federation and Electricity charges.")
            db.session.add(layout)
            db.session.flush()
            db.session.add_all([
                BreakageRule(society_id=sid, name="Water", byelaw_reference="Bye-law 66", calc_type="per_sqft",
                              value=0.5, layout_id=layout.id, sort_order=1),
                BreakageRule(society_id=sid, name="Security", byelaw_reference="Bye-law 66", calc_type="fixed",
                              value=400, layout_id=layout.id, sort_order=2),
                BreakageRule(society_id=sid, name="Federation", byelaw_reference="Bye-law 70", calc_type="fixed",
                              value=50, layout_id=layout.id, sort_order=3),
                BreakageRule(society_id=sid, name="Electricity (Common Area)", byelaw_reference="Bye-law 66",
                              calc_type="fixed", value=250, layout_id=layout.id, sort_order=4),
            ])

        if not Flat.query.filter_by(society_id=sid, wing="A", flat_no="101").first():
            db.session.add(Flat(society_id=sid, wing="A", flat_no="101", floor=1, unit_type=UnitTypeEnum.FLAT,
                                 bhk_type=BHKEnum.BHK2, carpet_area_sqft=650, owner_id=member.id, layout_id=layout.id))
        if not Flat.query.filter_by(society_id=sid, wing="A", flat_no="G-01").first():
            db.session.add(Flat(society_id=sid, wing="A", flat_no="G-01", floor=0, unit_type=UnitTypeEnum.SHOP,
                                 carpet_area_sqft=300))

        # --- flats for the 4 additional demo members ---
        extra_flats = [
            ("A", "102", 1, 720, "2.5bhk", "sunita.patil@societybylaw.example.com"),
            ("A", "103", 1, 610, "1bhk", "amit.shah@societybylaw.example.com"),
            ("B", "201", 2, 680, "2bhk", "kavita.joshi@societybylaw.example.com"),
            ("B", "202", 2, 750, "3bhk", "rahul.verma@societybylaw.example.com"),
        ]
        for wing, flat_no, floor, area, bhk, owner_email in extra_flats:
            if not Flat.query.filter_by(society_id=sid, wing=wing, flat_no=flat_no).first():
                db.session.add(Flat(society_id=sid, wing=wing, flat_no=flat_no, floor=floor,
                                     unit_type=UnitTypeEnum.FLAT, bhk_type=BHKEnum(bhk), carpet_area_sqft=area,
                                     owner_id=demo_members[owner_email].id, layout_id=layout.id))

        if not MaintenanceSlab.query.filter_by(society_id=sid).first():
            # NOTE: effective_from is deliberately set well in the past (not date.today())
            # so bills can be generated for any current/past billing period immediately
            # after seeding, without the "no slab active yet for this period" edge case.
            slab_effective_from = date(2020, 4, 1)
            db.session.add_all([
                MaintenanceSlab(society_id=sid, unit_type=UnitTypeEnum.FLAT, min_area_sqft=0, max_area_sqft=600,
                                 rate_per_sqft=3.5, base_fixed_amount=500, periodicity=PeriodicityEnum.MONTHLY,
                                 effective_from=slab_effective_from),
                MaintenanceSlab(society_id=sid, unit_type=UnitTypeEnum.FLAT, min_area_sqft=600.01, max_area_sqft=None,
                                 rate_per_sqft=4.0, base_fixed_amount=500, periodicity=PeriodicityEnum.MONTHLY,
                                 effective_from=slab_effective_from),
                MaintenanceSlab(society_id=sid, unit_type=UnitTypeEnum.SHOP, min_area_sqft=0, max_area_sqft=None,
                                 rate_per_sqft=7.0, base_fixed_amount=800, periodicity=PeriodicityEnum.MONTHLY,
                                 effective_from=slab_effective_from),
            ])

        if not BreakageRule.query.filter_by(society_id=sid, layout_id=None).first():
            db.session.add_all([
                BreakageRule(society_id=sid, name="Sinking Fund", byelaw_reference="Bye-law 68", calc_type="percent",
                              value=0.25, sort_order=1),
                BreakageRule(society_id=sid, name="Repair & Maintenance Fund", byelaw_reference="Bye-law 67",
                              calc_type="percent", value=0.75, sort_order=2),
                BreakageRule(society_id=sid, name="Car Parking Charges", byelaw_reference="Bye-law 69",
                              calc_type="fixed", value=300, applies_to=UnitTypeEnum.FLAT, sort_order=3),
                BreakageRule(society_id=sid, name="Festival / Cultural Fund", byelaw_reference="Bye-law 70",
                              calc_type="fixed", value=100, sort_order=4),
            ])

        db.session.commit()
        click.echo(f"Demo data seeded for society '{society.name}'.\n"
                    "-- Admins --\n"
                    "  Primary:   admin@societybylaw.example.com / Admin@123\n"
                    "  Secondary: secondadmin@societybylaw.example.com / Admin@123\n"
                    "-- Members (5) --\n"
                    "  member@societybylaw.example.com / Member@123 (Ramesh Kulkarni, A-101)\n"
                    "  sunita.patil@societybylaw.example.com / Member@123 (A-102)\n"
                    "  amit.shah@societybylaw.example.com / Member@123 (A-103)\n"
                    "  kavita.joshi@societybylaw.example.com / Member@123 (B-201)\n"
                    "  rahul.verma@societybylaw.example.com / Member@123 (B-202)\n"
                    f"Society Name to type at login: {society.name}")

    @app.cli.command("build-byelaw-index")
    def build_byelaw_index():
        """Ingest every PDF in data/byelaws/ into the FAISS vector store for
        the chatbot (not just a single file — see BYELAWS_DIR in .env).
        NOTE: currently one shared index is used for all societies — every
        society's ByeLaw AI chatbot answers from the same uploaded PDF(s)."""
        from app.chatbot.ingest import build_index
        count = build_index()
        click.echo(f"FAISS index built successfully ({count} chunks).")

    @app.cli.command("seed-website-handler")
    @click.argument("password")
    @click.option("--email", default=None, help="Defaults to WEBSITE_HANDLER_EMAIL in config/.env")
    @click.option("--name", default="Website Handler")
    def seed_website_handler(password, email, name):
        """Create the platform's Website Handler account (full platform
        access — manages societies, registration keys, pricing):
          flask seed-website-handler SomeStrongPass123
        """
        from app.models import WebsiteHandler
        email = (email or app.config["WEBSITE_HANDLER_EMAIL"]).strip().lower()
        if WebsiteHandler.query.filter_by(email=email).first():
            click.echo(f"Website Handler {email} already exists.")
            return
        wh = WebsiteHandler(name=name, email=email)
        wh.set_password(password)
        db.session.add(wh)
        db.session.commit()
        click.echo(f"Website Handler created: {email} — sign in via the 'Website Handler' tab on the login page.")

    @app.cli.command("seed-pricing-plans")
    def seed_pricing_plans():
        """Seed illustrative Monthly/Quarterly/Half-Yearly/Yearly pricing
        plans shown on the public login page. Edit real prices later from
        the Website Handler panel -> Pricing."""
        from app.models import PricingPlan
        if PricingPlan.query.first():
            click.echo("Pricing plans already exist — skipping.")
            return
        db.session.add_all([
            PricingPlan(name="Monthly", billing_cycle_months=1, price=999, sort_order=1),
            PricingPlan(name="Quarterly", billing_cycle_months=3, price=2699, sort_order=2),
            PricingPlan(name="Half-Yearly", billing_cycle_months=6, price=4999, sort_order=3),
            PricingPlan(name="Yearly", billing_cycle_months=12, price=8999, sort_order=4),
        ])
        db.session.commit()
        click.echo("Illustrative pricing plans seeded (edit real prices in the Website Handler panel -> Pricing).")

    @app.cli.command("generate-registration-key")
    @click.option("--note", default=None)
    def generate_registration_key(note):
        """Quickly generate a registration key from the CLI (equivalent to
        doing it from the Website Handler panel):
          flask generate-registration-key --note "For Sunrise CHS"
        """
        import secrets
        from app.models import RegistrationKey, WebsiteHandler
        wh = WebsiteHandler.query.first()
        if not wh:
            click.echo("No Website Handler exists yet — run 'flask seed-website-handler' first.")
            return
        key = RegistrationKey(key_code="SBL-" + secrets.token_hex(6).upper(), note=note, issued_by_id=wh.id)
        db.session.add(key)
        db.session.commit()
        click.echo(f"Registration key: {key.key_code}")
