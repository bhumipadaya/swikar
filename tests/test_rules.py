import sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).parent.parent))
from datetime import date as D
import rules

def c(today, agreed=30, confirmed=False, obj=(), pay=(), amount=18400000, delivery=D(2026, 12, 20)):
    return rules.compute(amount=amount, delivery=delivery, agreed_days=agreed, confirmed=confirmed,
                         objections=list(obj), payments=list(pay), bank_rate="6.25", today=today)

def test_due_dates():
    assert c(D(2026,12,28)).due == D(2027,1,19)
    assert c(D(2026,12,28), None).due == D(2027,1,4)
    k = c(D(2026,12,28), 90); assert k.due == D(2027,2,3) and k.capped

def test_acceptance_window():
    assert c(D(2027,1,4)).status == "awaiting"
    assert c(D(2027,1,5)).status == "deemed"
    assert c(D(2026,12,21), confirmed=True).status == "confirmed"

def test_objection_pauses_then_restarts():
    k = c(D(2027,3,1), obj=[(D(2027,1,4), None)]); assert k.status == "objection" and k.due is None and k.interest == 0
    assert c(D(2027,1,12), obj=[(D(2027,1,4), D(2027,1,10))]).due == D(2027,2,9)

def test_late_objection_does_not_stop_clock():
    assert c(D(2027,1,20), obj=[(D(2027,1,5), None)]).status == "overdue"

def test_interest():
    assert c(D(2027,1,19)).status == "deemed"
    assert c(D(2027,1,19)).interest == 0
    assert c(D(2027,2,19)).interest == 287500
    assert abs(c(D(2027,3,19)).interest - 18400000*((1+.1875/12)**2-1)) < 1

def test_payments():
    k = c(D(2027,3,1), pay=[(D(2027,1,15), 18400000)]); assert k.status == "paid" and k.interest == 0
    half = c(D(2027,2,19), pay=[(D(2027,1,10), 9200000)]); assert half.interest == 143750
    late = c(D(2027,6,1), pay=[(D(2027,2,19), 18400000)]); assert late.status == "paid" and late.interest == 287500

def test_month_end():
    assert rules.add_months(D(2027,1,31), 1) == D(2027,2,28)
