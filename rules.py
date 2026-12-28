"""The payment clock. Plain arithmetic, no AI.

Follows sections 2(b), 15 and 16 of the MSMED Act, 2006, as understood by the
author. Have a chartered accountant review it before anyone relies on it.
"""
import calendar
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

OBJECTION_DAYS = 15
MAX_CREDIT_DAYS = 45
NO_AGREEMENT_DAYS = 15
SOON_DAYS = 7

LABELS = {
    "awaiting": "Waiting for buyer",
    "confirmed": "Confirmed by buyer",
    "deemed": "Accepted by default",
    "objection": "Objection open",
    "resolved": "Objection resolved",
    "overdue": "Overdue",
    "paid": "Paid",
}


@dataclass
class Clock:
    status: str
    label: str
    acceptance: str            # awaiting, confirmed, deemed, objection, resolved
    accepted_on: date | None
    objection_deadline: date
    credit_days: int
    capped: bool
    due: date | None
    days_left: int | None      # negative when late
    outstanding: int           # paise
    paid: int
    interest: int
    schedule: list = field(default_factory=list)
    needs_attention: bool = False


def add_months(d: date, n: int) -> date:
    m = d.month - 1 + n
    y, m = d.year + m // 12, m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def credit_days(agreed: int | None) -> int:
    return NO_AGREEMENT_DAYS if agreed is None else min(agreed, MAX_CREDIT_DAYS)


def objection_in_time(delivery: date, raised: date) -> bool:
    return raised <= delivery + timedelta(days=OBJECTION_DAYS)


def interest_schedule(amount: int, due: date, payments, bank_rate, today: date):
    """Interest at 3x Bank Rate with monthly rests. Payments reduce the invoice
    amount first. Stops when the invoice amount is fully paid."""
    monthly = Decimal(str(bank_rate)) * 3 / 100 / 12
    principal = Decimal(amount - sum(p for d, p in payments if d <= due))
    late = sorted((d, p) for d, p in payments if d > due)
    capitalised, rows, k = Decimal(0), [], 0
    while principal > 0 and add_months(due, k) < today:
        start, full_end = add_months(due, k), add_months(due, k + 1)
        end, length = min(full_end, today), (full_end - start).days
        opening, earned, paid, cursor = principal + capitalised, Decimal(0), Decimal(0), start
        for d, p in [x for x in late if start < x[0] <= end]:
            earned += (principal + capitalised) * monthly * (d - cursor).days / length
            principal, paid, cursor = principal - p, paid + p, d
            if principal <= 0:
                end = d
                break
        else:
            earned += (principal + capitalised) * monthly * (end - cursor).days / length
        capitalised += earned
        rows.append({"start": start, "end": end, "opening": int(opening), "paid": int(paid),
                     "interest": int(earned.quantize(Decimal(1), ROUND_HALF_UP)),
                     "closing": int((principal + capitalised).quantize(Decimal(1), ROUND_HALF_UP))})
        k += 1
    return int(capitalised.quantize(Decimal(1), ROUND_HALF_UP)), rows


def compute(*, amount, delivery, agreed_days, confirmed, objections, payments, bank_rate, today) -> Clock:
    """objections: [(raised_on, resolved_on or None)]; payments: [(paid_on, paise)]"""
    deadline = delivery + timedelta(days=OBJECTION_DAYS)
    counted = [o for o in objections if objection_in_time(delivery, o[0])]
    if any(o[1] is None for o in counted):
        acceptance, accepted = "objection", None
    elif counted:
        acceptance, accepted = "resolved", max(o[1] for o in counted)
    elif confirmed:
        acceptance, accepted = "confirmed", delivery
    else:
        acceptance, accepted = ("deemed" if today > deadline else "awaiting"), delivery

    days = credit_days(agreed_days)
    due = accepted + timedelta(days=days) if accepted else None
    paid = sum(p for _, p in payments)
    outstanding = max(0, amount - paid)
    interest, rows = interest_schedule(amount, due, payments, bank_rate, today) if due else (0, [])
    left = (due - today).days if due else None

    if outstanding == 0:
        status = "paid"
    elif acceptance == "objection":
        status = "objection"
    elif left < 0:
        status = "overdue"
    else:
        status = acceptance
    attention = status in ("objection", "overdue") or (status != "paid" and left is not None and left <= SOON_DAYS)
    return Clock(status, LABELS[status], acceptance, accepted, deadline, days,
                 agreed_days is not None and agreed_days > MAX_CREDIT_DAYS,
                 due, left, outstanding, paid, interest, rows, attention)
