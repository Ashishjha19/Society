"""
Maintenance Rule Engine
========================
Implements Model Co-operative Society Bye-laws 2014, Bye-laws 66-71
(Maharashtra Co-operative Societies Act, 1960):

  - Bye-law 66: Contribution to Repair & Maintenance Fund, Service charges
                apportioned per area / equally, as the Society's AGM decides.
  - Bye-law 67: Repair & Maintenance Fund.
  - Bye-law 68: Sinking Fund.
  - Bye-law 69: Common area electricity / other service charges.
  - Bye-law 70: Festival, cultural, other funds — as approved by AGM.
  - Bye-law 71: Interest on defaults — Society may charge up to 21% p.a.
                simple interest (we default to a simpler flat 2%/month
                late fee after the due date, configurable).

The engine is deliberately data-driven: Admins configure `MaintenanceSlab`
rows (area-wise base rate) and any number of `BreakageRule` rows (extra
line items — sinking fund %, repair fund %, parking, festival fund, etc.)
from the Admin Panel; no code change is needed to alter charges.
"""
from decimal import Decimal, ROUND_HALF_UP
from datetime import date
from dateutil.relativedelta import relativedelta

from app.models import MaintenanceSlab, BreakageRule, UnitTypeEnum, PeriodicityEnum, Bill, BillStatusEnum


def _round(amount) -> Decimal:
    return Decimal(amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def get_slab_for(flat, on_date=None):
    """Pick the active, area-matching slab for this flat's unit_type,
    scoped to the flat's own Society."""
    on_date = on_date or date.today()
    q = (MaintenanceSlab.query
         .filter(MaintenanceSlab.society_id == flat.society_id)
         .filter(MaintenanceSlab.unit_type == flat.unit_type)
         .filter(MaintenanceSlab.is_active.is_(True))
         .filter(MaintenanceSlab.effective_from <= on_date)
         .order_by(MaintenanceSlab.effective_from.desc()))
    area = Decimal(flat.carpet_area_sqft or 0)
    for slab in q.all():
        lo = Decimal(slab.min_area_sqft)
        hi = Decimal(slab.max_area_sqft) if slab.max_area_sqft is not None else None
        if area >= lo and (hi is None or area <= hi):
            return slab
    return None


def compute_base_amount(flat, slab):
    if not slab:
        return Decimal("0.00")
    area = Decimal(flat.carpet_area_sqft or 0)
    variable = area * Decimal(slab.rate_per_sqft)
    fixed = Decimal(slab.base_fixed_amount or 0)
    return _round(variable + fixed)


def compute_breakage_breakdown(flat, base_amount: Decimal):
    """Apply every active BreakageRule applicable to this flat on top of the
    base amount. A rule applies if BOTH:
      - unit type matches (rule.applies_to == flat.unit_type, or rule is
        unit-type-agnostic with applies_to=None), AND
      - layout matches (rule.layout_id == flat.layout_id, or rule is a
        "global" rule with layout_id=None that applies regardless of layout)
    Returns (breakdown_dict, total_extra)."""
    breakdown = {}
    total_extra = Decimal("0.00")
    rules = (BreakageRule.query
             .filter(BreakageRule.society_id == flat.society_id)
             .filter(BreakageRule.is_active.is_(True))
             .filter((BreakageRule.applies_to == flat.unit_type) | (BreakageRule.applies_to.is_(None)))
             .filter((BreakageRule.layout_id == flat.layout_id) | (BreakageRule.layout_id.is_(None)))
             .order_by(BreakageRule.sort_order.asc())
             .all())
    area = Decimal(flat.carpet_area_sqft or 0)
    for rule in rules:
        value = Decimal(rule.value)
        if rule.calc_type == "percent":
            amount = base_amount * (value / Decimal(100))
        elif rule.calc_type == "per_sqft":
            amount = area * value
        else:  # fixed
            amount = value
        amount = _round(amount)
        breakdown[rule.name] = float(amount)
        total_extra += amount
    return breakdown, total_extra


def compute_arrears(flat):
    """Sum of balance_due on every prior unpaid/partial bill for this flat."""
    prior_bills = (Bill.query
                   .filter(Bill.flat_id == flat.id)
                   .filter(Bill.status.in_([BillStatusEnum.UNPAID, BillStatusEnum.PARTIAL, BillStatusEnum.OVERDUE]))
                   .all())
    return _round(sum((Decimal(b.balance_due_decimal) for b in prior_bills), Decimal("0.00")))


def compute_late_fee(subtotal: Decimal, due_date: date, late_fee_percent: float, as_of: date = None):
    """
    Bye-law 71 style penal interest: `late_fee_percent`% is applied on the
    outstanding subtotal once the due date has passed (default: after the
    5th of the month, per Bye-law 66 AGM-approved practice).
    """
    as_of = as_of or date.today()
    if as_of <= due_date:
        return Decimal("0.00")
    return _round(subtotal * (Decimal(str(late_fee_percent)) / Decimal(100)))


def period_for(periodicity: PeriodicityEnum, start: date):
    if periodicity == PeriodicityEnum.QUARTERLY:
        end = start + relativedelta(months=3, days=-1)
    else:
        end = start + relativedelta(months=1, days=-1)
    return start, end


def generate_bill_number(flat, period_start: date):
    # Prefixed with the society id so two different societies that happen to
    # both have a flat "A-101" never collide on the same bill number (the
    # Bill.bill_number column is globally unique across all societies).
    return f"MB-S{flat.society_id}-{period_start.strftime('%Y%m')}-{flat.wing or 'X'}{flat.flat_no}"


def compute_full_bill(flat, period_start: date, due_day_of_month: int, late_fee_percent: float):
    """
    Master function used by billing.routes to build a Bill row.
    Returns a dict ready to construct/update a Bill instance.
    """
    slab = get_slab_for(flat, period_start)
    base_amount = compute_base_amount(flat, slab)
    breakdown, extra_total = compute_breakage_breakdown(flat, base_amount)
    arrears = compute_arrears(flat)

    period_start_d, period_end_d = period_for(slab.periodicity if slab else PeriodicityEnum.MONTHLY, period_start)
    due_date = period_start_d.replace(day=min(due_day_of_month, 28))

    subtotal_before_late_fee = base_amount + extra_total + arrears
    late_fee = compute_late_fee(subtotal_before_late_fee, due_date, late_fee_percent)

    total = subtotal_before_late_fee + late_fee

    return {
        "bill_number": generate_bill_number(flat, period_start_d),
        "period_start": period_start_d,
        "period_end": period_end_d,
        "due_date": due_date,
        "base_amount": base_amount,
        "breakage_breakdown_json": breakdown,
        "arrears_amount": arrears,
        "late_fee_amount": late_fee,
        "total_amount": _round(total),
        "status": BillStatusEnum.UNPAID,
    }
