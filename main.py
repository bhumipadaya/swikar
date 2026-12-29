import hashlib
import os
import secrets
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

import segno
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

import mcp_server
import rules
import store

HERE = Path(__file__).parent


@asynccontextmanager
async def lifespan(_):
    store.seed_demo()
    async with mcp_server.server.session_manager.run():
        yield


web = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
SECURE = bool(os.environ.get("RENDER") or os.environ.get("BASE_URL", "").startswith("https"))
web.add_middleware(SessionMiddleware, secret_key=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
                   same_site="lax", https_only=SECURE, max_age=14 * 86400)
web.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
pages = Jinja2Templates(directory=HERE / "templates")
pages.env.filters |= {"rs": store.rupees, "d": store.nice, "iso": lambda d: d.isoformat() if d else "",
                      "when": lambda t: f"{store.nice(store.ist(t))}, {store.ist(t):%H:%M} IST", "enc": lambda s: quote(s or "", safe="")}


# Changes whenever a design file changes, so browsers never show an old one.
pages.env.globals["ver"] = hashlib.md5(b"".join((HERE / "static" / f).read_bytes() for f in ("style.css", "live.js"))).hexdigest()[:8]


def base(request):
    fixed = os.environ.get("BASE_URL") or os.environ.get("RENDER_EXTERNAL_URL")
    return (fixed or str(request.base_url)).rstrip("/")


def me(request):
    return store.account(id=request.session.get("id"))


def page(request, name, status=200, **ctx):
    msg = request.session.pop("msg", None)
    return pages.TemplateResponse(request, name, dict(acc=me(request), msg=msg, today=store.today(), **ctx), status_code=status)


def go(url):
    return RedirectResponse(url, 303)


class NeedLogin(Exception):
    pass


def need(request):
    acc = me(request)
    if not acc:
        raise NeedLogin
    return acc


@web.exception_handler(NeedLogin)
async def _login_first(request, _):
    return go("/login")


@web.exception_handler(store.Problem)
async def _problem(request, exc):
    return page(request, "message.html", 404, title="That didn't work", body=str(exc))


@web.exception_handler(404)
async def _missing(request, _):
    return page(request, "message.html", 404, title="There's no page here", body="Check the link, or go back to the start.")


@web.middleware("http")
async def headers(request, call_next):
    r = await call_next(request)
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "no-referrer"
    r.headers["X-Frame-Options"] = "DENY"
    if not request.url.path.startswith("/static"):
        r.headers["Cache-Control"] = "no-store"
    return r


@web.get("/healthz")
def health():
    return PlainTextResponse("ok")


@web.get("/", response_class=HTMLResponse)
def home(request: Request):
    return go("/app") if me(request) else page(request, "home.html")


@web.get("/login", response_class=HTMLResponse)
@web.get("/signup", response_class=HTMLResponse)
def login_page(request: Request):
    return page(request, "login.html", new=request.url.path == "/signup", form={})


@web.post("/login")
@web.post("/signup")
async def login_do(request: Request):
    f, new = dict(await request.form()), request.url.path == "/signup"
    try:
        if new:
            i = await run_in_threadpool(store.create_account, f.get("email"), f.get("password"), f.get("business"))
        else:
            i = await run_in_threadpool(store.login, f.get("email"), f.get("password"))
    except store.Problem as e:
        return page(request, "login.html", 400, new=new, form=f, error=str(e))
    request.session.clear()
    request.session["id"] = i
    return go("/app/connect" if new else "/app")


@web.post("/sample")
def sample(request: Request):
    """Opens the sample account without putting its password on any page."""
    i = store.login(store.DEMO_EMAIL, store.DEMO_PASSWORD)
    request.session.clear()
    request.session["id"] = i
    return go("/app")


@web.post("/logout")
def logout(request: Request):
    request.session.clear()
    return go("/")


def overview(every):
    """The figures at the top of the overview. Drafts aren't counted as money owed until someone has checked them."""
    live = [r for r in every if not r["draft"] and r["clock"].status != "paid"]
    groups = {"late": [], "soon": [], "later": [], "hold": []}
    for r in live:
        k = r["clock"]
        groups["late" if k.status == "overdue" else "hold" if k.due is None else
               "soon" if k.days_left <= rules.SOON_DAYS else "later"].append(r)
    total = lambda rows: sum(r["clock"].outstanding for r in rows)
    drafts = [r for r in every if r["draft"]]
    rank = lambda r: (0 if r["clock"].status == "overdue" else 1 if r["clock"].status == "objection" else 2 if r["draft"] else 3,
                      r["clock"].due or store.today())
    return dict(owed=total(live), live=live, groups={k: (total(v), len(v)) for k, v in groups.items()},
                drafts=drafts, draft_total=total(drafts), interest=sum(r["clock"].interest for r in groups["late"]),
                todo=sorted((r for r in every if r["clock"].needs_attention or r["due_reminders"]), key=rank),
                coming=sorted(groups["soon"] + groups["later"], key=lambda r: r["clock"].due),
                recent=sorted(((e, r) for r in every for e in r["events"]), key=lambda x: (x[0]["at"], x[0]["id"]), reverse=True)[:5])


@web.get("/app", response_class=HTMLResponse)
def dashboard(request: Request):
    acc = need(request)
    every = store.listing(acc)
    return page(request, "dashboard.html", every=every, o=overview(every))


PER_PAGE = 10


def matches(r, q):
    """Every word must appear in the buyer's name, bill number, items or amount. 96500, 96,500 and ₹96,500 all work."""
    text = f"{r['buyer_name']} {r['invoice_no']} {r['items'] or ''} {r['amount'] / 100:.2f}".casefold()
    return all(w in text or (w.strip("₹").replace(",", "") or w) in text for w in q.casefold().split())


@web.get("/app/deliveries", response_class=HTMLResponse)
def deliveries(request: Request, show: str = "all", q: str = "", p: str = "1"):
    """Newest added first, one page at a time."""
    acc, q = need(request), q.strip()[:100]
    rows = sorted((r for r in store.listing(acc, show) if matches(r, q)), key=lambda r: (r["created_at"], r["id"]), reverse=True)
    last = max(1, -(-len(rows) // PER_PAGE))
    p = min(max(int(p) if p.isdecimal() and len(p) < 7 else 1, 1), last)
    first = (p - 1) * PER_PAGE
    return page(request, "deliveries.html", rows=rows[first:first + PER_PAGE], total=len(rows), first=first, p=p, last=last,
                q=q, show=show, every=store.listing(acc), waiting=len(store.listing(acc, "attention")))


@web.get("/app/buyers", response_class=HTMLResponse)
def buyers(request: Request):
    acc = need(request)
    every = store.buyers(acc)
    link = lambda r: f"{base(request)}/b/{r['token']}"
    return page(request, "buyers.html", buyers=every, texts={b["id"]: store.reminder_text(acc, b, link) for b in every if b["ask"]})


@web.get("/app/buyers/{i}", response_class=HTMLResponse)
def buyer_statement(request: Request, i: int):
    acc = need(request)
    b = store.buyer(acc, i)
    return page(request, "statement.html", y=b, text=store.reminder_text(acc, b, lambda r: f"{base(request)}/b/{r['token']}"))


@web.post("/app/buyers/{i}/reminded")
def buyer_reminded(request: Request, i: int):
    store.reminded(need(request), i)
    return PlainTextResponse("ok")


@web.get("/app/pulse")
def pulse(request: Request):
    acc = me(request)
    return JSONResponse(store.pulse(acc) if acc else {}, 200 if acc else 401)


@web.post("/app/reset")
def reset(request: Request):
    if need(request)["is_demo"]:
        store.seed_demo(reset=True)
        request.session["msg"] = "Sample records reset."
    return go("/app")


@web.get("/app/new", response_class=HTMLResponse)
def new_page(request: Request):
    need(request)
    return page(request, "new.html", form={})


@web.post("/app/new")
async def new_do(request: Request):
    acc, f = need(request), dict(await request.form())
    try:
        r = store.create(acc, f, "You")
    except store.Problem as e:
        return page(request, "new.html", 400, form=f, error=str(e))
    return go(f"/app/invoices/{r['id']}")


def show_invoice(request, acc, i, status=200, **extra):
    r = store.invoice(acc, i)
    link = f"{base(request)}/b/{r['token']}"
    return page(request, "invoice.html", status, r=r, link=link, **({"form": None} | extra),
                qr=segno.make(link, micro=False).svg_inline(omitsize=True, dark="#1A2140", border=0),
                ask=f"Hello, this is {r['supplier']}. Please confirm you received invoice {r['invoice_no']}: {link}")


@web.get("/app/invoices/{i}", response_class=HTMLResponse)
def invoice(request: Request, i: int):
    return show_invoice(request, need(request), i)


@web.post("/app/invoices/{i}/{what}")
async def change(request: Request, i: int, what: str):
    acc, f = need(request), dict(await request.form())
    done, anchor = None, ""
    try:
        if what == "edit":
            done = "Changes saved." if store.edit(acc, i, f, f.get("reopen") == "1") else "Nothing had changed."
            if f.get("do") == "publish":
                store.publish(acc, i)
                done = "Checked. The buyer link is ready to send."
        elif what == "discard":
            store.discard(acc, i)
            request.session["msg"] = "Draft discarded."
            return go("/app")
        elif what == "pay":
            store.pay(acc, i, f.get("amount"), f.get("on"), "You")
            done = "Payment recorded."
        elif what == "undo-pay":
            pid = f.get("pid") or ""
            store.undo_pay(acc, i, int(pid) if pid.isdecimal() else 0, "You")
            done = "Payment undone. The amount is unpaid again."
        elif what == "resolve":
            store.resolve(acc, i, f.get("on"), f.get("note"), "You")
            done = "Objection marked as resolved."
        elif what == "note":
            store.note(acc, i, f.get("note"), "You")
            done = "Note added."
        elif what == "remind":
            store.remind(acc, i, f.get("message"), f.get("send_on"), "You")
            done, anchor = "Draft saved.", "#messages"
        elif what == "reminder":
            store.reminder_update(acc, i, int(f.get("rid") or 0), f.get("message"), f.get("do"))
            done, anchor = {"sent": "Marked as sent.", "post": "Approved for the buyer's page."}.get(f.get("do"), "Draft saved."), "#messages"
        else:
            raise store.Problem("There's no such action.")
    except store.Problem as e:
        return show_invoice(request, acc, i, 400, error=str(e), form=f if what == "edit" else None)
    request.session["msg"] = done
    return go(f"/app/invoices/{i}{anchor}")


@web.get("/app/invoices/{i}/evidence", response_class=HTMLResponse)
def evidence(request: Request, i: int):
    return page(request, "evidence.html", r=store.invoice(need(request), i))


def sample_chat():
    a, b = (store.today() - timedelta(days=n) for n in (3, 1))
    a, b = (f"{d.day}/{d.month}/{d:%y}" for d in (a, b))
    return f"""Add the deliveries in this chat to Swikar:

[{a}, 6:12 pm] Ramesh Driver: Sharma Foods ka maal utar diya, 4000 carton, bill INV-118
[{a}, 6:15 pm] Me: ok. 1,84,000 ka hai na? PO me 30 din likha hai
[{a}, 6:16 pm] Ramesh Driver: haan same
[{b}, 11:40 am] Me: Gokul Dairy ko 2500 lassi cup sleeve de diye? INV-119, 61500
[{b}, 11:52 am] Ramesh Driver: haan abhi diya. unka guard bola 45 din me payment
[{b}, 5:05 pm] Ramesh Driver: Poonam Pickles ke 1200 label bhi de diye
[{b}, 5:06 pm] Me: uska bill kal banaunga"""


@web.get("/app/connect", response_class=HTMLResponse)
def connect(request: Request):
    acc = need(request)
    return page(request, "connect.html", link=f"{base(request)}/mcp/{acc['mcp_key']}",
                chat=sample_chat(), remind_default=store.REMIND_TEXT)


@web.post("/app/connect")
async def connect_do(request: Request):
    acc, f = need(request), dict(await request.form())
    try:
        if f.get("do") == "key":
            if acc["is_demo"]:
                raise store.Problem("The sample account's link stays the same so everyone can test it. Create your own account to get a private one.")
            store.new_key(acc["id"])
            request.session["msg"] = "New link created. The old one no longer works."
        else:
            store.save_settings(acc["id"], f.get("business"), f.get("udyam"), f.get("bank_rate"),
                                f.get("upi_id"), (f.get("remind_text") or "").replace("\r\n", "\n"))
            request.session["msg"] = "Settings saved."
    except store.Problem as e:
        request.session["msg"] = str(e)
    return go("/app/connect")


def upi(r):
    """A standard UPI link. The money goes straight from the buyer to the supplier."""
    k = r["clock"]
    if not r["upi_id"] or not k.outstanding or not k.due or k.acceptance == "awaiting":
        return None
    link = (f"upi://pay?pa={quote(r['upi_id'], safe='@')}&pn={quote(r['supplier'])}&am={k.outstanding / 100:.2f}"
            f"&cu=INR&tn={quote('Invoice ' + r['invoice_no'])}")
    return {"link": link, "qr": segno.make(link, micro=False).svg_inline(omitsize=True, dark="#1A2140", border=0)}


def buyer_page(request, token, status=200, **extra):
    r = store.by_token(token)
    if not r or r["draft"]:
        return page(request, "message.html", 404, title="This link isn't valid",
                    body="Ask your supplier to send it again. They may have copied only part of it.")
    own = request.session.get("id") == r["account_id"] and not r["is_demo"]
    trying = request.session.get("id") == r["account_id"] and r["is_demo"]
    return page(request, "buyer.html", status, r=r, own=own, trying=trying, upi=upi(r), **({"form": {}} | extra))


@web.get("/b/{token}", response_class=HTMLResponse)
def buyer(request: Request, token: str):
    return buyer_page(request, token)


@web.post("/b/{token}/opened")
def opened(request: Request, token: str):
    r = store.by_token(token)
    if r and request.session.get("id") != r["account_id"]:
        store.buyer_opened(token)
    return PlainTextResponse("ok")


@web.post("/b/{token}")
async def buyer_do(request: Request, token: str):
    f, r = dict(await request.form()), store.by_token(token)
    try:
        if r and request.session.get("id") == r["account_id"] and not r["is_demo"]:
            raise store.Problem("You're logged in as the supplier, so you can't reply for the buyer.")
        store.buyer_reply(token, f.get("do"), f.get("name"), f.get("email"), f.get("words"), f.get("version"))
    except store.Problem as e:
        return buyer_page(request, token, 400, error=str(e), form=f)
    return go(f"/b/{token}")


@web.get("/b/{token}/due.ics")
def calendar(token: str):
    """A calendar entry, so the due date reminds the buyer without anyone chasing them."""
    r = store.by_token(token)
    if not r or r["draft"] or not r["clock"].due:
        raise store.Problem("There's no due date to add yet.")
    esc = lambda s: s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")
    due = r["clock"].due
    title = esc(f"Pay {r['supplier']} {store.rupees(r['clock'].outstanding)}, invoice {r['invoice_no']}")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Swikar//EN", "BEGIN:VEVENT", f"UID:{token}@swikar",
             f"DTSTAMP:{store.now():%Y%m%dT%H%M%SZ}", f"DTSTART;VALUE=DATE:{due:%Y%m%d}",
             f"DTEND;VALUE=DATE:{due + timedelta(days=1):%Y%m%d}", f"SUMMARY:{title}",
             "BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{title}", "TRIGGER:-P3D", "END:VALARM", "END:VEVENT", "END:VCALENDAR", ""]
    return Response("\r\n".join(lines), media_type="text/calendar",
                    headers={"Content-Disposition": 'attachment; filename="payment-due.ics"'})


async def app(scope, receive, send):
    if scope["type"] == "http" and (scope["path"] == "/mcp" or scope["path"].startswith("/mcp/")):
        await mcp_server.with_key(scope, receive, send)
    else:
        await web(scope, receive, send)
