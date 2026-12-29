"""Runs against a live server: BASE=http://... python tests/test_flow.py"""
import asyncio, json, os, re, sys, uuid
import httpx
from datetime import datetime, timedelta, timezone
from mcp.client import Client
B = os.environ.get("BASE", "http://127.0.0.1:8000")
today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()

async def main():
    s = httpx.Client(base_url=B, follow_redirects=True); anon = httpx.Client(base_url=B, follow_redirects=True)
    mail = f"t{uuid.uuid4().hex[:8]}@example.com"
    s.post("/signup", data=dict(email=mail, password="longenough", business="Test <b>Co</b>"))
    page = s.get("/app/connect").text; link = re.search(r'id="mcp">([^<]+)<', page)[1]
    assert "<b>Co" not in page
    assert httpx.post(B + "/mcp/wrong", json={}).status_code == 404
    assert httpx.post(B + "/mcp", json={}, headers={"x-swikar-key": link.split("/")[-1]}).status_code == 404
    # the older handshake, which some clients still use
    h = {"accept": "application/json, text/event-stream"}
    for v in ("2025-03-26", "2025-06-18", "2025-11-25"):
        r = httpx.post(link, headers=h, json=dict(jsonrpc="2.0", id=1, method="initialize", params=dict(protocolVersion=v, capabilities={}, clientInfo=dict(name="t", version="1"))))
        assert r.json()["result"]["protocolVersion"] == v, r.text
        r = httpx.post(link, headers=h | {"mcp-protocol-version": v}, json=dict(jsonrpc="2.0", id=2, method="tools/list"))
        assert len(r.json()["result"]["tools"]) == 7, r.text
    async with Client(link) as c:
        print([t.name for t in (await c.list_tools()).tools])
        async def call(n, **a):
            r = await c.call_tool(n, a); x = r.content[0].text; return r.is_error, x if r.is_error else json.loads(x)
        rec = dict(buyer_name="Sharma Foods", invoice_no="INV-118", amount_inr=184000, delivery_date=str(today - timedelta(2)), agreed_days=30, items="4,000 cartnos")
        other = dict(rec, invoice_no="INV-119", delivery_date=str(today + timedelta(1)))
        e, r = await call("add_deliveries", deliveries=[rec | dict(source_text="bhai 4000 cartnos utar diya", check=["Year assumed"]), other])
        assert not e and len(r["added_as_drafts"]) == 1 and "future" in r["not_added"][0]["problem"], r   # one bad row doesn't stop the rest
        r = r["added_as_drafts"][0]; i = r["id"]; assert r["buyer_link"] is None and r["status"] == "Check this draft"
        page = s.get(f"/app/invoices/{i}").text; assert "bhai 4000 cartnos" in page and "Year assumed" in page
        assert r["due"] == str(today + timedelta(28)) and r["amount"] == "₹1,84,000"
        e, x = await call("add_deliveries", deliveries=[rec]); assert "already exists" in x["not_added"][0]["problem"]
        assert f"/app/invoices/{i}" in s.get("/app").text and f'data-id="{i}"' in s.get("/app/deliveries").text
        form = dict(buyer_name="Sharma Foods", invoice_no="INV-118", amount="184000", delivery_date=rec["delivery_date"], agreed_days="30", items="4,000 cartons")
        assert "buyer link is ready" in s.post(f"/app/invoices/{i}/edit", data=form | {"do": "publish"}).text
        e, r = await call("get_invoice", id=i); tok = r["buyer_link"].split("/b/")[1]
        reply = dict(do="confirm", name="Ravi", email="ravi@example.com")
        assert "changed these details" in anon.post(f"/b/{tok}", data=reply | {"version": 1}).text      # stale page
        assert "logged in as the supplier" in s.post(f"/b/{tok}", data=reply | {"version": 2}).text       # can't self-confirm
        assert anon.post(f"/b/{tok}", data=dict(reply, do="object", words="Short by 50", version=2)).status_code == 200
        e, r = await call("get_invoice", id=i); assert r["due"] is None and r["open_objection_buyer_words"] == "Short by 50"
        e, r = await call("draft_message", id=i, kind="objection_reply", message="We are sending 50 more"); assert not e and not r["sent"]
        assert "We are sending" not in anon.get(f"/b/{tok}").text                       # nothing shown until approved
        s.post(f"/app/invoices/{i}/reminder", data=dict(rid=r["message_id"], message="We are sending 50 more today", do="post"))
        assert "50 more today" in anon.get(f"/b/{tok}").text
        e, r = await call("log_event", id=i, type="objection_resolved", note="Sent 50 more"); assert not e and r["due"] == str(today + timedelta(30))
        assert "Received" in anon.post(f"/b/{tok}", data=reply | {"version": 2}).text
        ics = anon.get(f"/b/{tok}/due.ics"); assert "BEGIN:VCALENDAR" in ics.text and f"{today + timedelta(30):%Y%m%d}" in ics.text
        assert "locked" in s.post(f"/app/invoices/{i}/edit", data=form | {"amount": "200000"}).text       # locked
        e, r = await call("get_invoice", id=i); assert r["amount"] == "₹1,84,000" and r["confirmed_by"] == "Ravi"
        assert "Changes saved" in s.post(f"/app/invoices/{i}/edit", data=form | {"amount": "200000", "reopen": "1"}).text
        e, r = await call("get_invoice", id=i); assert r["confirmed_by"] is None and r["amount"] == "₹2,00,000"
        e, r = await call("draft_message", id=i, kind="reminder", message="Hello & <script>alert(1)</script>"); assert not e and r["sent"] is False
        assert "<script>alert" not in s.get(f"/app/invoices/{i}").text
        e, r = await call("list_invoices", filter="attention"); assert r["count"] == 1
        e, x = await call("log_event", id=i, type="payment", amount_inr=999999); assert e and "Only" in x
        e, r = await call("log_event", id=i, type="payment", amount_inr=200000); assert not e and r["status"] == "Paid"
        pid = re.search(r'name="pid" value="(\d+)"', s.get(f"/app/invoices/{i}").text)[1]                  # undo a mistaken payment
        assert anon.post(f"/app/invoices/{i}/undo-pay", data={"pid": pid}).url.path == "/login"
        assert "Payment undone" in s.post(f"/app/invoices/{i}/undo-pay", data={"pid": pid}).text
        e, r = await call("get_invoice", id=i); assert r["status"] != "Paid" and not r["payments"] and "Undid the payment of ₹2,00,000" in json.dumps(r, ensure_ascii=False)
        for bad in (pid, "", "x"): assert "already been undone" in s.post(f"/app/invoices/{i}/undo-pay", data={"pid": bad}).text
        e, r = await call("log_event", id=i, type="payment", amount_inr=200000); assert not e and r["status"] == "Paid"
    # commands from Claude: change, turn on the link, and the open page notices
    async with Client(link) as c:
        async def call(n, **a):
            r = await c.call_tool(n, a); x = r.content[0].text; return r.is_error, x if r.is_error else json.loads(x)
        e, r = await call("add_deliveries", deliveries=[dict(buyer_name="Meera", invoice_no="M-1", amount_inr=22500, delivery_date=str(today))])
        j = r["added_as_drafts"][0]["id"]; before = s.get("/app/pulse").json()["v"]
        e, r = await call("update_delivery", id=j, amount_inr=24000, agreed_days=20); assert not e and r["amount"] == "₹24,000" and r["credit_days_used"] == 20 and r["buyer"] == "Meera", r
        p = s.get("/app/pulse").json(); assert p["v"] != before and p["by"] == "Claude" and "₹24,000" in p["what"]
        e, r = await call("update_delivery", id=j, amount_inr=24000); assert e and "nothing changed" in r
        e, r = await call("update_delivery", id=j, no_written_credit=True); assert not e and r["credit_days_used"] == 15
        e, r = await call("turn_on_buyer_link", id=j); assert not e and r["buyer_link"]
        e, r = await call("turn_on_buyer_link", id=j); assert e
        anon.post("/b/" + (await call("get_invoice", id=j))[1]["buyer_link"].split("/b/")[1], data=dict(do="confirm", name="M", email="m@example.com", version=3))
        e, r = await call("update_delivery", id=j, amount_inr=1); assert e and "locked" in r
    assert anon.get("/app/pulse").status_code == 401
    for path in ("/app/new", "/app/connect", "/app", "/app/deliveries", f"/app/invoices/{i}"):
        assert "built-in method" not in s.get(path).text, path
    # the sample account opens with a button, and its password isn't on any page
    d = httpx.Client(base_url=B, follow_redirects=True)
    for path in ("/", "/login", "/signup"):
        t = d.get(path).text; assert "try-swikar" not in t and "demo@swikar" not in t, path
    r = d.post("/sample"); assert r.url.path == "/app" and "Konkan Cartons" in r.text
    # another account can't see it
    o = httpx.Client(base_url=B, follow_redirects=True); o.post("/signup", data=dict(email="o" + mail, password="longenough", business="Other"))
    assert "no delivery record" in o.get(f"/app/invoices/{i}").text
    assert anon.get("/app").url.path == "/login" and anon.get("/app/deliveries").url.path == "/login"
    assert f'data-id="{i}"' not in o.get("/app/deliveries").text
    assert s.get(f"/app/invoices/{i}/evidence").status_code == 200
    # buyers: balances, statement, reminder wording and UPI
    p = httpx.Client(base_url=B, follow_redirects=True); p.post("/signup", data=dict(email="p" + mail, password="longenough", business="Party Co"))
    for no, amt, name in (("A1", "1000", "Rao Stores"), ("A2", "500.50", "rao  stores"), ("B1", "700", "Zed")):
        p.post("/app/new", data=dict(buyer_name=name, invoice_no=no, amount=amt, delivery_date=str(today - timedelta(40)), buyer_phone="9876543210"))
    ids = {n: int(k) for k, n in re.findall(r'data-id="(\d+)".*?<small>(A1|A2|B1)', p.get("/app/deliveries").text, re.S)}
    p.post(f"/app/invoices/{ids['A1']}/pay", data=dict(amount="400", on=str(today)))
    t = p.get("/app/buyers").text; assert "₹1,100.50" in t and "₹700" in t and t.count('class="who2"') == 2
    t = p.get(f"/app/buyers/{ids['A2']}").text; assert "₹1,100.50" in t and "Payment for" in t and "A1: ₹600, was due" in t and "wa.me/919876543210" in t
    assert p.post(f"/app/buyers/{ids['A1']}/reminded").text == "ok" and "Opened a WhatsApp reminder for ₹600" in p.get(f"/app/invoices/{ids['A1']}").text
    assert o.post(f"/app/buyers/{ids['A1']}/reminded").status_code == 404 and "no buyer" in o.get(f"/app/buyers/{ids['A1']}").text
    assert "Pending payments</h1>" in p.get("/app/buyers").text and "All paid</h2>" not in p.get("/app/buyers").text
    p.post(f"/app/invoices/{ids['B1']}/pay", data=dict(amount="700", on=str(today)))
    t = p.get("/app/buyers").text; assert t.lower().index("<strong>rao") < t.index("All paid</h2>") < t.index("Zed")
    conf = dict(business="Party Co", udyam="", bank_rate="6.25")
    assert "look right" in p.post("/app/connect", data=conf | {"upi_id": "nope"}).text
    p.post("/app/connect", data=conf | {"upi_id": "party@bank", "remind_text": "Pay [Amount] [Buyer] <b>"})
    t = p.get(f"/app/buyers/{ids['A1']}").text; assert "Pay ₹1,100.50" in t and "<b></textarea>" not in t
    tok = re.search(r"/b/([\w-]+)", p.get(f"/app/invoices/{ids['A1']}").text)[1]
    t = anon.get(f"/b/{tok}").text; assert "upi://pay?pa=party@bank" in t and "am=600.00" in t
    # search and pages: newest added first, 10 to a page
    f = httpx.Client(base_url=B, follow_redirects=True)
    f.post("/signup", data=dict(email=f"f{uuid.uuid4().hex[:8]}@example.com", password="longenough", business="Find Co"))
    for n in range(1, 13):
        f.post("/app/new", data=dict(buyer_name="Asha & Sons" if n == 3 else f"Shop {n}", invoice_no=f"F-{n:02}", amount=str(1000 + n), delivery_date=str(today - timedelta(n)), agreed_days="30", items="blue boxes" if n == 5 else "tins"))
    find = lambda **k: re.findall(r"<small>(F-\d\d)", f.get("/app/deliveries", params=k).text)
    assert find() == [f"F-{n:02}" for n in range(12, 2, -1)] and find(p=2) == ["F-02", "F-01"] == find(p=99)
    assert find(p="x") == find(p=0) == find(p="²") == find()
    assert find(q="asha & sons") == find(q="f-03") == find(q="₹1,003") == ["F-03"] and find(q="BLUE shop") == ["F-05"]
    assert find(q="shop", p=2) == ["F-01"] and find(q="shop", show="paid") == [] == find(q="zzz")
    t = f.get("/app/deliveries", params=dict(q='"><script>alert(1)</script>')).text; assert "<script>alert" not in t and "No deliveries match" in t
    assert "q=shop&amp;p=2" in f.get("/app/deliveries", params=dict(q="shop")).text
    print("flow ok")
asyncio.run(main())
