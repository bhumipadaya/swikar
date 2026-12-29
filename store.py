"""Database and every change that can be made to a record. The web pages and
the Claude connection both go through here, so the same rules always apply."""
import hashlib
import hmac
import os
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

import sqlalchemy as sa

import rules

IST = timezone(timedelta(hours=5, minutes=30))
url = os.environ.get("DATABASE_URL", "sqlite:///swikar.db")
url = re.sub(r"^postgres(ql)?://", "postgresql+psycopg://", url)
engine = sa.create_engine(url, pool_pre_ping=True)
meta = sa.MetaData()
S, I, T = sa.String, sa.Integer, sa.Text

accounts = sa.Table("accounts", meta,
    sa.Column("id", I, primary_key=True), sa.Column("email", S(200), unique=True, nullable=False),
    sa.Column("password", S(300), nullable=False), sa.Column("business", S(200), nullable=False),
    sa.Column("udyam", S(40), default=""), sa.Column("bank_rate", S(10), nullable=False),
    sa.Column("mcp_key", S(60), unique=True, nullable=False), sa.Column("is_demo", sa.Boolean, default=False),
    sa.Column("upi_id", S(100)), sa.Column("remind_text", T))
invoices = sa.Table("invoices", meta,
    sa.Column("id", I, primary_key=True), sa.Column("account_id", I, sa.ForeignKey("accounts.id"), index=True),
    sa.Column("token", S(40), unique=True, nullable=False), sa.Column("buyer_name", S(200), nullable=False),
    sa.Column("buyer_email", S(200), default=""), sa.Column("buyer_phone", S(30), default=""),
    sa.Column("invoice_no", S(80), nullable=False), sa.Column("amount", sa.BigInteger, nullable=False),
    sa.Column("delivery_date", sa.Date, nullable=False), sa.Column("agreed_days", I),
    sa.Column("items", T, default=""), sa.Column("created_by", S(20)), sa.Column("version", I, default=1),
    sa.Column("confirmed_at", sa.DateTime), sa.Column("confirmed_by", S(200)), sa.Column("confirmed_email", S(200)),
    sa.Column("created_at", sa.DateTime), sa.Column("published_at", sa.DateTime),
    sa.Column("source_text", T), sa.Column("checks", T))
objections = sa.Table("objections", meta,
    sa.Column("id", I, primary_key=True), sa.Column("invoice_id", I, sa.ForeignKey("invoices.id"), index=True),
    sa.Column("text", T), sa.Column("by_name", S(200)), sa.Column("by_email", S(200)),
    sa.Column("raised_at", sa.DateTime), sa.Column("resolved_on", sa.Date))
payments = sa.Table("payments", meta,
    sa.Column("id", I, primary_key=True), sa.Column("invoice_id", I, sa.ForeignKey("invoices.id"), index=True),
    sa.Column("amount", sa.BigInteger), sa.Column("paid_on", sa.Date))
events = sa.Table("events", meta,
    sa.Column("id", I, primary_key=True), sa.Column("invoice_id", I, sa.ForeignKey("invoices.id"), index=True),
    sa.Column("at", sa.DateTime), sa.Column("actor", S(20)), sa.Column("text", T))
reminders = sa.Table("reminders", meta,
    sa.Column("id", I, primary_key=True), sa.Column("invoice_id", I, sa.ForeignKey("invoices.id"), index=True),
    sa.Column("message", T), sa.Column("send_on", sa.Date), sa.Column("sent_at", sa.DateTime),
    sa.Column("kind", S(20)), sa.Column("approved_at", sa.DateTime))


class Problem(ValueError):
    """Something the person (or Claude) can fix. The message says how."""


def prepare():
    """Create tables, and add columns that an older database doesn't have yet."""
    meta.create_all(engine)
    have = {t.name: {c["name"] for c in sa.inspect(engine).get_columns(t.name)} for t in meta.sorted_tables}
    with engine.begin() as c:
        for t in meta.sorted_tables:
            for col in t.columns:
                if col.name not in have[t.name]:
                    c.execute(sa.text(f"ALTER TABLE {t.name} ADD COLUMN {col.name} {col.type.compile(engine.dialect)}"))
                    if col.name == "published_at":
                        c.execute(sa.text("UPDATE invoices SET published_at = created_at"))


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def today():
    return datetime.now(IST).date()


def ist(d):
    return d.replace(tzinfo=timezone.utc).astimezone(IST)


def rupees(paise, paise_too=False):
    whole, p = divmod(abs(int(paise)), 100)
    s = str(whole)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        s = re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", head) + "," + tail
    return ("-" if paise < 0 else "") + "₹" + s + (f".{p:02d}" if p or paise_too else "")


def nice(d):
    return f"{d.day} {d:%b %Y}"


# ---- checking what was typed

def to_paise(v):
    try:
        n = Decimal(re.sub(r"[₹,\s]", "", str(v)))
        paise = n * 100
        if not n.is_finite() or paise != paise.to_integral_value():
            raise InvalidOperation
    except InvalidOperation:
        raise Problem("Enter the amount in rupees, such as 184000 or 1,84,000.50.")
    if not 0 < paise <= 10**13:
        raise Problem("The amount must be more than zero.")
    return int(paise)


def to_date(v, name="date"):
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v).strip())
    except ValueError:
        raise Problem(f"Enter the {name} as YYYY-MM-DD, such as 2026-12-20.")


def past(d, name):
    if d > today():
        raise Problem(f"The {name} can't be in the future. Today is {today().isoformat()}.")
    return d


def text(v, name, limit, required=True):
    v = (v or "").strip()
    if required and not v:
        raise Problem(f"Enter the {name}.")
    if len(v) > limit:
        raise Problem(f"Shorten the {name} to {limit} characters or fewer.")
    return v


def email(v, required=False):
    v = text(v, "email address", 200, required).lower()
    if v and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v):
        raise Problem("That email address doesn't look complete.")
    return v


def clean(f):
    days = f.get("agreed_days")
    if days in ("", None):
        days = None
    else:
        try:
            days = int(days)
        except (TypeError, ValueError):
            raise Problem("Enter the agreed credit period as a number of days.")
        if not 0 <= days <= 365:
            raise Problem("The agreed credit period must be between 0 and 365 days.")
    phone = re.sub(r"[^\d]", "", f.get("buyer_phone") or "")
    if phone and not 10 <= len(phone) <= 15:
        raise Problem("Enter the buyer's phone number with 10 digits, or with a country code.")
    if len(phone) == 10:
        phone = "91" + phone
    return dict(buyer_name=text(f.get("buyer_name"), "buyer's name", 200),
                buyer_email=email(f.get("buyer_email")), buyer_phone=phone,
                invoice_no=text(f.get("invoice_no"), "invoice number", 80),
                amount=to_paise(f.get("amount")),
                delivery_date=past(to_date(f.get("delivery_date"), "delivery date"), "delivery date"),
                agreed_days=days, items=text(f.get("items"), "item description", 1000, False))


# ---- accounts

def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + "$" + hashlib.scrypt(pw.encode(), salt=salt.encode(), n=2**14, r=8, p=1).hex()


def create_account(mail, pw, business, demo=False):
    mail, business = email(mail, True), text(business, "business name", 200)
    if len(pw or "") < 8:
        raise Problem("Use a password with at least 8 characters.")
    try:
        with engine.begin() as c:
            return c.execute(accounts.insert().values(
                email=mail, password=hash_pw(pw), business=business, udyam="", is_demo=demo,
                bank_rate=os.environ.get("BANK_RATE", "6.25"),
                mcp_key=secrets.token_urlsafe(24))).inserted_primary_key[0]
    except sa.exc.IntegrityError:
        raise Problem("There's already an account with that email. Log in instead.")


def login(mail, pw):
    with engine.connect() as c:
        a = c.execute(accounts.select().where(accounts.c.email == (mail or "").strip().lower())).mappings().first()
    ok = hmac.compare_digest(hash_pw(pw or "", a["password"].split("$")[0]), a["password"]) if a else False
    if not ok:
        raise Problem("That email and password don't match an account.")
    return a["id"]


def account(id=None, key=None):
    if not id and not key:
        return None
    q = accounts.c.id == id if id else accounts.c.mcp_key == key
    with engine.connect() as c:
        return c.execute(accounts.select().where(q)).mappings().first()


def save_settings(acc_id, business, udyam, bank_rate, upi_id="", remind_text=""):
    upi_id, remind_text = text(upi_id, "UPI ID", 100, False), text(remind_text, "reminder message", 1000, False)
    if upi_id and not re.fullmatch(r"[A-Za-z0-9._-]{2,}@[A-Za-z][A-Za-z0-9.]+", upi_id):
        raise Problem("That UPI ID doesn't look right. It should look like name@bank.")
    if upi_id and account(id=acc_id)["is_demo"]:
        raise Problem("The sample account is shared, so it can't have a UPI ID. Create your own account to add one.")
    try:
        r = Decimal(bank_rate)
        if not (r.is_finite() and 0 < r < 25):
            raise InvalidOperation
    except InvalidOperation:
        raise Problem("Enter the RBI Bank Rate as a percentage, such as 6.25.")
    with engine.begin() as c:
        c.execute(accounts.update().where(accounts.c.id == acc_id).values(
            business=text(business, "business name", 200), udyam=text(udyam, "Udyam number", 40, False),
            bank_rate=str(r), upi_id=upi_id, remind_text="" if remind_text == REMIND_TEXT else remind_text))


def new_key(acc_id):
    with engine.begin() as c:
        c.execute(accounts.update().where(accounts.c.id == acc_id).values(mcp_key=secrets.token_urlsafe(24)))


# ---- reading records

REMIND_TEXT = """Hello [Buyer], this is a friendly reminder from [Business]. [Amount] is unpaid:

[Invoices]

If you've already paid, please ignore this message. Thank you."""


def _log(c, inv_id, actor, msg, at=None):
    c.execute(events.insert().values(invoice_id=inv_id, at=at or now(), actor=actor, text=msg))


def _full(c, row, acc):
    r = dict(row)
    get = lambda t, *o: [dict(x) for x in c.execute(t.select().where(t.c.invoice_id == r["id"]).order_by(*o)).mappings()]
    r["objections"], r["payments"] = get(objections, objections.c.id), get(payments, payments.c.paid_on)
    r["events"], r["reminders"] = get(events, events.c.at, events.c.id), get(reminders, reminders.c.send_on)
    r["supplier"], r["bank_rate"], r["udyam"] = acc["business"], acc["bank_rate"], acc["udyam"]
    r["locked"], r["draft"] = bool(r["confirmed_at"]), r["published_at"] is None
    r["is_demo"], r["upi_id"] = acc["is_demo"], acc["upi_id"]
    r["check_list"] = [x for x in (r["checks"] or "").split("\n") if x]
    r["clock"] = rules.compute(
        amount=r["amount"], delivery=r["delivery_date"], agreed_days=r["agreed_days"], confirmed=r["locked"],
        objections=[(ist(o["raised_at"]).date(), o["resolved_on"]) for o in r["objections"]],
        payments=[(p["paid_on"], p["amount"]) for p in r["payments"]], bank_rate=acc["bank_rate"], today=today())
    r["open_objection"] = next((o for o in reversed(r["objections"]) if not o["resolved_on"]), None)
    k = r["clock"]
    if r["draft"] and k.status != "paid":
        k.status, k.label, k.needs_attention = "draft", "Check this draft", True
    open_msgs = [m for m in r["reminders"] if not m["sent_at"] and not m["approved_at"]]
    r["due_reminders"] = [m for m in open_msgs if m["send_on"] <= today() and k.status != "paid"]
    r["posted"] = [m for m in r["reminders"] if m["approved_at"] and m["send_on"] <= today()]
    return r


def listing(acc, which="all"):
    with engine.connect() as c:
        rows = [_full(c, x, acc) for x in c.execute(
            invoices.select().where(invoices.c.account_id == acc["id"])).mappings().all()]
    keep = {"all": lambda r: True, "attention": lambda r: r["clock"].needs_attention or r["due_reminders"],
            "awaiting": lambda r: r["clock"].status == "awaiting",
            "overdue": lambda r: r["clock"].status == "overdue", "paid": lambda r: r["clock"].status == "paid"}
    if which not in keep:
        raise Problem("Use one of these filters: " + ", ".join(keep))
    order = {"draft": -1, "overdue": 0, "objection": 1, "paid": 3}
    return sorted(filter(keep[which], rows),
                  key=lambda r: (order.get(r["clock"].status, 2), r["clock"].due or date.min, r["id"]))


def invoice(acc, inv_id):
    with engine.connect() as c:
        row = c.execute(invoices.select().where(invoices.c.id == inv_id, invoices.c.account_id == acc["id"])).mappings().first()
        if not row:
            raise Problem("There's no delivery record with that ID in this account.")
        return _full(c, row, acc)


def buyers(acc):
    """Deliveries grouped by buyer name, with what each one owes. Drafts aren't counted."""
    groups = {}
    for r in listing(acc):
        if not r["draft"]:
            groups.setdefault(" ".join(r["buyer_name"].lower().split()), []).append(r)
    out = []
    for rows in groups.values():
        rows.sort(key=lambda r: (r["delivery_date"], r["id"]))
        unpaid = [r for r in rows if r["clock"].outstanding]
        late = [r for r in unpaid if r["clock"].status == "overdue"]
        asked = [e["at"] for r in rows for e in r["events"] if e["text"].startswith(REMINDED)]
        out.append(dict(id=rows[0]["id"], name=rows[-1]["buyer_name"], rows=rows, unpaid=unpaid, late=late,
                        phone=next((r["buyer_phone"] for r in reversed(rows) if r["buyer_phone"]), ""),
                        owed=sum(r["clock"].outstanding for r in unpaid), overdue=sum(r["clock"].outstanding for r in late),
                        # A buyer isn't chased for a delivery they have an open objection on.
                        ask=sorted((r for r in unpaid if r["clock"].due), key=lambda r: r["clock"].due),
                        reminded=max(asked, default=None)))
    return sorted(out, key=lambda b: (-b["overdue"], -b["owed"], b["name"].lower()))


def buyer(acc, inv_id):
    b = next((b for b in buyers(acc) if any(r["id"] == inv_id for r in b["rows"])), None)
    if not b:
        raise Problem("There's no buyer with that ID in this account.")
    lines = [(r["delivery_date"], 0, r["id"], r, r["amount"]) for r in b["rows"]]
    lines += [(p["paid_on"], 1, p["id"], r, -p["amount"]) for r in b["rows"] for p in r["payments"]]
    b["statement"], balance = [], 0
    for day, _, _, r, amount in sorted(lines, key=lambda x: x[:3]):
        balance += amount
        b["statement"].append(dict(on=day, r=r, amount=amount, balance=balance))
    return b


def reminder_text(acc, b, link):
    """The supplier's own wording, filled in. link(r) gives the buyer's page for a delivery."""
    due = lambda k: f"was due {nice(k.due)}" if k.days_left < 0 else "due today" if k.days_left == 0 else f"due {nice(k.due)}"
    lines = [f"{r['invoice_no']}: {rupees(r['clock'].outstanding)}, {due(r['clock'])}\n{link(r)}" for r in b["ask"][:8]]
    if len(b["ask"]) > 8:
        lines.append(f"and {len(b['ask']) - 8} more")
    fill = {"[Buyer]": b["name"], "[Business]": acc["business"], "[Invoices]": "\n".join(lines),
            "[Amount]": rupees(sum(r["clock"].outstanding for r in b["ask"]))}
    return re.sub(r"\[(?:Buyer|Business|Invoices|Amount)\]", lambda m: fill[m[0]], acc["remind_text"] or REMIND_TEXT)


def by_token(token):
    with engine.connect() as c:
        row = c.execute(invoices.select().where(invoices.c.token == token)).mappings().first()
        if not row:
            return None
        return _full(c, row, c.execute(accounts.select().where(accounts.c.id == row["account_id"])).mappings().one())


# ---- changing records

def create(acc, f, actor, source="", checks=()):
    """Records from Claude arrive as drafts. The buyer can't see one until a person has checked it."""
    v = clean(f)
    v["source_text"] = text(source, "source text", 6000, False)
    v["checks"] = "\n".join(text(str(x).replace("\n", " "), "note to check", 300) for x in checks if str(x).strip())
    v["published_at"] = None if actor == "Claude" else now()
    with engine.begin() as c:
        for old in c.execute(invoices.select().where(invoices.c.account_id == acc["id"])).mappings():
            if old["invoice_no"].lower() == v["invoice_no"].lower() and old["buyer_name"].lower() == v["buyer_name"].lower():
                raise Problem(f"Invoice {v['invoice_no']} for {old['buyer_name']} already exists as record {old['id']}. "
                              "Nothing was changed. Edit it in Swikar if it needs correcting.")
        i = c.execute(invoices.insert().values(account_id=acc["id"], token=secrets.token_urlsafe(16), version=1,
                                              created_by=actor, created_at=now(), **v)).inserted_primary_key[0]
        _log(c, i, actor, ("Wrote a draft" if actor == "Claude" else "Created the record") +
             f" for {rupees(v['amount'])}, delivered {nice(v['delivery_date'])}.")
    return invoice(acc, i)


def pulse(acc):
    """A cheap check the open pages use to notice changes made from Claude or by a buyer."""
    with engine.connect() as c:
        n = c.execute(sa.select(sa.func.count()).select_from(invoices).where(invoices.c.account_id == acc["id"])).scalar()
        e = c.execute(sa.select(events.c.id, events.c.actor, events.c.text, invoices.c.buyer_name, invoices.c.id.label("invoice"))
                      .join(invoices, invoices.c.id == events.c.invoice_id).where(invoices.c.account_id == acc["id"])
                      .order_by(events.c.id.desc()).limit(1)).mappings().first()
    return {"v": f"{n}-{e['id'] if e else 0}", "by": e["actor"] if e else "", "buyer": e["buyer_name"] if e else "",
            "invoice": e["invoice"] if e else 0, "what": e["text"][:160] if e else ""}


def update(acc, inv_id, changes, actor):
    """Change only the fields that were given."""
    r = invoice(acc, inv_id)
    f = {k: r[k] for k in NAMES} | {"amount": f"{r['amount'] / 100:.2f}"} | changes
    if not edit(acc, inv_id, f, actor=actor):
        raise Problem("Those details are already what the record says, so nothing changed.")
    return invoice(acc, inv_id)


def publish(acc, inv_id, actor="You"):
    if not invoice(acc, inv_id)["draft"]:
        return
    with engine.begin() as c:
        if c.execute(invoices.update().where(invoices.c.id == inv_id, invoices.c.published_at.is_(None))
                     .values(published_at=now())).rowcount:
            _log(c, inv_id, actor, "Turned on the buyer link, as you asked." if actor == "Claude" else "Checked the draft and turned on the buyer link.")


def discard(acc, inv_id):
    if not invoice(acc, inv_id)["draft"]:
        raise Problem("Only a draft can be discarded. This record is already live.")
    with engine.begin() as c:
        for t in (objections, payments, events, reminders):
            c.execute(t.delete().where(t.c.invoice_id == inv_id))
        c.execute(invoices.delete().where(invoices.c.id == inv_id))


NAMES = dict(buyer_name="buyer", buyer_email="buyer email", buyer_phone="buyer phone", invoice_no="invoice number",
             amount="amount", delivery_date="delivery date", agreed_days="credit period", items="items")


def edit(acc, inv_id, f, reopen=False, actor="You"):
    v, old = clean(f), invoice(acc, inv_id)
    show = lambda k, x: rupees(x) if k == "amount" else nice(x) if k == "delivery_date" else (
        "no written agreement" if x is None else f"{x} days") if k == "agreed_days" else (x or "blank")
    changed = [f"{NAMES[k]} from {show(k, old[k])} to {show(k, x)}" for k, x in v.items() if x != old[k]]
    if not changed:
        return False
    if v["amount"] < sum(p["amount"] for p in old["payments"]):
        raise Problem("The amount can't be less than what's already been paid.")
    if old["locked"] and not reopen:
        raise Problem("The buyer has confirmed this record, so it's locked. To change it, open it in Swikar and tick the box that asks them to confirm again.")
    with engine.begin() as c:
        q = invoices.update().where(invoices.c.id == inv_id, invoices.c.version == old["version"])
        q = q.where(invoices.c.confirmed_at.is_not(None) if old["locked"] else invoices.c.confirmed_at.is_(None))
        if not c.execute(q.values(version=old["version"] + 1, confirmed_at=None, confirmed_by=None,
                                  confirmed_email=None, **v)).rowcount:
            raise Problem("This record changed while you were editing. Reload the page and try again.")
        _log(c, inv_id, actor, "Changed " + "; ".join(changed) + "." +
             (f" This cancelled the confirmation by {old['confirmed_by']}, who needs to confirm again." if old["locked"] else ""))
    return True


def buyer_opened(token):
    r = by_token(token)
    if r and not any(e["text"].startswith("Opened the link") for e in r["events"]):
        with engine.begin() as c:
            _log(c, r["id"], "Buyer", "Opened the link for the first time.")


def buyer_reply(token, action, name, mail, words, version):
    r = by_token(token)
    if not r or r["draft"]:
        raise Problem("This link isn't valid.")
    name, mail = text(name, "your name", 200), email(mail, True)
    if str(r["version"]) != str(version):
        raise Problem("The supplier changed these details while the page was open. Check them again before you reply.")
    if r["locked"]:
        raise Problem("This delivery is already confirmed.")
    with engine.begin() as c:
        if action == "confirm":
            done = c.execute(invoices.update().where(
                invoices.c.id == r["id"], invoices.c.version == r["version"], invoices.c.confirmed_at.is_(None))
                .values(confirmed_at=now(), confirmed_by=name, confirmed_email=mail)).rowcount
            if not done:
                raise Problem("This record changed while the page was open. Reload it and check again.")
            c.execute(objections.update().where(objections.c.invoice_id == r["id"], objections.c.resolved_on.is_(None))
                      .values(resolved_on=today()))
            _log(c, r["id"], "Buyer", f"{name} ({mail}) confirmed receipt of {rupees(r['amount'])}, version {r['version']}."
                 + (" The open objection is settled." if r["open_objection"] else ""))
        elif action == "object":
            words = text(words, "reason for your objection", 2000)
            if r["open_objection"]:
                raise Problem("There's already an open objection on this delivery.")
            late = not rules.objection_in_time(r["delivery_date"], today())
            c.execute(objections.insert().values(invoice_id=r["id"], text=words, by_name=name, by_email=mail, raised_at=now()))
            _log(c, r["id"], "Buyer", f"{name} ({mail}) raised an objection: {words}" +
                 (" (After the 15-day window, so the payment clock keeps running.)" if late else ""))
        else:
            raise Problem("Choose whether to confirm or object.")


def resolve(acc, inv_id, on, note, actor):
    r, on = invoice(acc, inv_id), past(to_date(on or today(), "date it was resolved"), "date it was resolved")
    o = r["open_objection"]
    if not o:
        raise Problem("There's no open objection on this record.")
    if on < ist(o["raised_at"]).date():
        raise Problem("The objection can't be resolved before it was raised.")
    note = text(note, "note", 1000, False)
    with engine.begin() as c:
        c.execute(objections.update().where(objections.c.id == o["id"]).values(resolved_on=on))
        _log(c, inv_id, actor, f"Marked the objection as resolved on {nice(on)}." + (f" {note}" if note else ""))


def pay(acc, inv_id, amount, on, actor):
    r, amount = invoice(acc, inv_id), to_paise(amount)
    on = past(to_date(on or today(), "payment date"), "payment date")
    if amount > r["clock"].outstanding:
        raise Problem(f"Only {rupees(r['clock'].outstanding)} is still unpaid on this invoice.")
    with engine.begin() as c:
        c.execute(payments.insert().values(invoice_id=inv_id, amount=amount, paid_on=on))
        _log(c, inv_id, actor, f"Recorded a payment of {rupees(amount)} received on {nice(on)}.")



def undo_pay(acc, inv_id, pay_id, actor):
    """Takes a payment recorded by mistake off the totals. The history keeps both entries."""
    p = next((p for p in invoice(acc, inv_id)["payments"] if p["id"] == pay_id), None)
    with engine.begin() as c:
        if not p or not c.execute(payments.delete().where(payments.c.id == pay_id, payments.c.invoice_id == inv_id)).rowcount:
            raise Problem("That payment has already been undone.")
        _log(c, inv_id, actor, f"Undid the payment of {rupees(p['amount'])} dated {nice(p['paid_on'])}. It was recorded by mistake.")


def note(acc, inv_id, words, actor):
    invoice(acc, inv_id)
    with engine.begin() as c:
        _log(c, inv_id, actor, "Note: " + text(words, "note", 2000))


REMINDED = "Opened a WhatsApp reminder"


def reminded(acc, inv_id):
    """Swikar can't see WhatsApp, so the history says it was opened, not that it was sent."""
    b = buyer(acc, inv_id)
    with engine.begin() as c:
        for r in b["ask"]:
            _log(c, r["id"], "You", f"{REMINDED} for {rupees(r['clock'].outstanding)}.")


def remind(acc, inv_id, message, send_on, actor, kind="reminder"):
    r, message = invoice(acc, inv_id), text(message, "message", 3000)
    if kind == "objection_reply" and not r["open_objection"]:
        raise Problem("There's no open objection to reply to on this record.")
    if r["clock"].status == "paid":
        raise Problem("This invoice is already paid, so it doesn't need a reminder.")
    send_on = to_date(send_on or today(), "send date")
    if send_on < today():
        raise Problem("Choose today or a later date for the reminder.")
    with engine.begin() as c:
        i = c.execute(reminders.insert().values(invoice_id=inv_id, message=message, send_on=send_on, kind=kind)).inserted_primary_key[0]
        _log(c, inv_id, actor, ("Drafted a reply to the objection." if kind == "objection_reply" else f"Drafted a reminder for {nice(send_on)}."))
    return i


def reminder_update(acc, inv_id, rem_id, message=None, do="save"):
    """Nothing reaches the buyer until a person approves it here."""
    r = invoice(acc, inv_id)
    if do == "post" and r["draft"]:
        raise Problem("Check the draft and turn on the buyer link first.")
    with engine.begin() as c:
        q = reminders.update().where(reminders.c.id == rem_id, reminders.c.invoice_id == inv_id, reminders.c.sent_at.is_(None), reminders.c.approved_at.is_(None))
        if do == "post":
            if c.execute(q.values(message=text(message, "message", 3000), approved_at=now())).rowcount:
                m = next(m for m in r["reminders"] if m["id"] == rem_id)
                _log(c, inv_id, "You", "Approved a message for the buyer's page" + (f", to appear on {nice(m['send_on'])}." if m["send_on"] > today() else "."))
        elif do == "sent":
            if c.execute(q.values(sent_at=now())).rowcount:
                _log(c, inv_id, "You", "Marked a message as sent.")
        elif c.execute(q.values(message=text(message, "message", 3000))).rowcount:
            _log(c, inv_id, "You", "Edited a message.")


# ---- sample account

DEMO_EMAIL = os.environ.get("DEMO_EMAIL", "demo@swikar.test")
DEMO_PASSWORD = os.environ.get("DEMO_PASSWORD", "try-swikar-45")


def seed_demo(reset=False):
    prepare()
    with engine.connect() as c:
        a = c.execute(accounts.select().where(accounts.c.email == DEMO_EMAIL)).mappings().first()
    if a and not reset:
        return
    if not a:
        a = account(create_account(DEMO_EMAIL, DEMO_PASSWORD, "Konkan Cartons", True))
    with engine.begin() as c:
        ids = sa.select(invoices.c.id).where(invoices.c.account_id == a["id"])
        for t in (objections, payments, events, reminders):
            c.execute(t.delete().where(t.c.invoice_id.in_(ids)))
        c.execute(invoices.delete().where(invoices.c.account_id == a["id"]))
        c.execute(accounts.update().where(accounts.c.id == a["id"]).values(
            business="Konkan Cartons", udyam="", upi_id="", remind_text="", bank_rate=os.environ.get("BANK_RATE", "6.25")))
    ago = lambda n: today() - timedelta(days=n)
    at = lambda n, h=6: datetime.combine(ago(n), datetime.min.time()) + timedelta(hours=h)
    rows = [("Malabar Tea Traders", "KC-104", "96500", 83, 45, "2,000 printed tea cartons", "accounts@malabar.example"),
            ("Deccan Snacks", "KC-111", "142000", 38, 45, "3,500 snack boxes, 5-ply", "payables@deccan.example"),
            ("Sahyadri Ayurveda", "KC-115", "58750", 9, 30, "1,200 bottle sleeves", "stores@sahyadri.example"),
            ("Powai Bake House", "KC-117", "37200", 5, None, "800 cake boxes with window", "hello@powaibake.example"),
            ("Bandra Candle Co", "KC-098", "64000", 52, 30, "1,500 candle tubes", "ops@bandracandle.example")]
    ids = {}
    with engine.begin() as c:
        for b, no, amt, d, days, items, mail in rows:
            i = c.execute(invoices.insert().values(account_id=a["id"], token=secrets.token_urlsafe(16), buyer_name=b,
                buyer_email=mail, buyer_phone="", invoice_no=no, amount=to_paise(amt), delivery_date=ago(d),
                agreed_days=days, items=items, created_by="You", version=1, created_at=at(d, 7), published_at=at(d, 7))).inserted_primary_key[0]
            _log(c, i, "You", f"Created the record for {rupees(to_paise(amt))}, delivered {nice(ago(d))}.", at(d, 7))
            ids[no] = i
        for no, d, who, mail in (("KC-111", 36, "Farah Khan", "payables@deccan.example"), ("KC-098", 50, "Neil D'Souza", "ops@bandracandle.example")):
            c.execute(invoices.update().where(invoices.c.id == ids[no]).values(confirmed_at=at(d), confirmed_by=who, confirmed_email=mail))
            amt = next(r[2] for r in rows if r[1] == no)
            _log(c, ids[no], "Buyer", f"{who} ({mail}) confirmed receipt of {rupees(to_paise(amt))}, version 1.", at(d))
        o = "150 sleeves have smudged print. Please replace them."
        c.execute(objections.insert().values(invoice_id=ids["KC-115"], text=o, by_name="Asha Kulkarni", by_email="stores@sahyadri.example", raised_at=at(6)))
        _log(c, ids["KC-115"], "Buyer", f"Asha Kulkarni (stores@sahyadri.example) raised an objection: {o}", at(6))
        c.execute(payments.insert().values(invoice_id=ids["KC-098"], amount=6400000, paid_on=ago(25)))
        _log(c, ids["KC-098"], "You", f"Recorded a payment of ₹64,000 received on {nice(ago(25))}.", at(25))
        c.execute(reminders.insert().values(invoice_id=ids["KC-115"], kind="objection_reply", send_on=today(), message=(
            "Dear Asha ji, sorry about the 150 sleeves with smudged print. Could you please keep them aside and send us "
            "a photo? Once we've seen it, we'll confirm when replacements can reach you. Regards, Konkan Cartons")))
        _log(c, ids["KC-115"], "Claude", "Drafted a reply to the objection.", at(1))
        i = c.execute(invoices.insert().values(account_id=a["id"], token=secrets.token_urlsafe(16), buyer_name="Anand Sweets",
            buyer_email="", buyer_phone="", invoice_no="KC-121", amount=4050000, delivery_date=ago(1), agreed_days=None,
            items="900 mithai boxes, 500 g", created_by="Claude", version=1, created_at=now() - timedelta(minutes=20),
            source_text="Anand Sweets ka maal pahunch gaya kal, 900 mithai box 500g, bill KC-121, 40500 ka hai",
            checks="No credit period was mentioned, so the 15-day rule was used.")).inserted_primary_key[0]
        _log(c, i, "Claude", f"Wrote a draft for ₹40,500, delivered {nice(ago(1))}.", now() - timedelta(minutes=20))
