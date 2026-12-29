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


def strip(r):
    """45 marks, one per day from acceptance. Each says what that day means."""
    k, now = r["clock"], store.today()
    start = k.accepted_on or r["delivery_date"]
    paid_on = r["payments"][-1]["paid_on"] if k.status == "paid" else None
    marks = []
    for i in range(1, 46):
        day, cls = start + timedelta(days=i), []
        if k.status == "objection":
            cls.append("hold")
        elif day <= (paid_on or now):
            cls.append("late" if k.status == "overdue" else "done")
        if k.due == day:
            cls.append("due")
        if i == 15 and k.acceptance != "resolved":
            cls.append("window")
        marks.append(" ".join(cls))
    return marks


pages.env.globals["strip"] = strip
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
    return go("/app") if me(request) else page(request, "home.html", demo=(store.DEMO_EMAIL, store.DEMO_PASSWORD))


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


@web.post("/logout")
def logout(request: Request):
    request.session.clear()
    return go("/")


@web.get("/app", response_class=HTMLResponse)
def dashboard(request: Request, show: str = "all"):
    acc = need(request)
    every = store.listing(acc)
    return page(request, "dashboard.html", rows=store.listing(acc, show), show=show, every=every,
                unpaid=sum(r["clock"].outstanding for r in every),
                late=[r for r in every if r["clock"].status == "overdue"],
                attention=[r for r in every if r["clock"].needs_attention or r["due_reminders"]])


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
                qr=segno.make(link, micro=False).svg_inline(scale=4, dark="#1A2140", border=0),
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
                chat=sample_chat())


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
            store.save_settings(acc["id"], f.get("business"), f.get("udyam"), f.get("bank_rate"))
            request.session["msg"] = "Settings saved."
    except store.Problem as e:
        request.session["msg"] = str(e)
    return go("/app/connect")


def buyer_page(request, token, status=200, **extra):
    r = store.by_token(token)
    if not r or r["draft"]:
        return page(request, "message.html", 404, title="This link isn't valid",
                    body="Ask your supplier to send it again. They may have copied only part of it.")
    own = request.session.get("id") == r["account_id"] and not r["is_demo"]
    trying = request.session.get("id") == r["account_id"] and r["is_demo"]
    return page(request, "buyer.html", status, r=r, own=own, trying=trying, **({"form": {}} | extra))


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
