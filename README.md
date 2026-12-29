# Swikar

A 45-day payment clock for India's micro and small suppliers. Tell Claude what you delivered. Your buyer confirms it on a link. Swikar counts the days until they have to pay.

**There is no AI in this app.** No AI library, no AI key and no calls to an AI company. Claude does the reading and writing on the customer's own plan. Swikar saves records, serves the buyer's page and does the date and interest arithmetic (`rules.py`).

## Connect it to Claude

1. Log in to Swikar and open **Connect Claude**. Copy your private link.
2. In Claude on the web, open **Customize > Connectors** and choose **Add custom connector**.
3. Name it Swikar and paste the link. If Claude asks about authentication, choose **No sign-in**.
4. In a new chat, open the **+** menu, choose Connectors and check that Swikar is on.
5. Try the sample challan photo, the messy WhatsApp chat or the question on the Connect Claude page.

Claude's Free plan allows one custom connector.

## How the work is split

| Claude does | A person does | Swikar does |
|---|---|---|
| Reads photos, chats and lists in Hindi, Marathi or English | Checks each draft beside the original words | Keeps the records and the history |
| Finds every delivery and flags doubts | Turns on the buyer's link | Serves the buyer's page, with no login |
| Writes reminders and replies to objections | Edits and approves each message | Runs the payment clock and adds up interest |

Open Swikar pages update by themselves within a few seconds when Claude or a buyer changes something.

Photos stay in Claude. It sends Swikar only the text it read.

## What Claude can do

| Action | What it does |
|---|---|
| `add_deliveries` | Saves up to 25 deliveries as drafts, with the original words and anything to check |
| `update_delivery` | Changes details on a record when you ask |
| `turn_on_buyer_link` | Makes a draft live when you ask, and returns the buyer's link |
| `list_invoices` | Lists records, including those needing attention |
| `get_invoice` | Opens one record with its history |
| `log_event` | Records a payment, a settled objection or a note |
| `draft_message` | Saves a reminder or a reply to an objection for the user to approve |

## Put it online with Render

1. Create a new GitHub repository and upload everything in this folder, with `render.yaml` at the top level.
2. In Render, choose **New > Blueprint** and pick the repository. It creates the app and database.
3. Open the address Render gives you and log in with the sample account shown on the home page.

`render.yaml` uses free plans. The app sleeps after 15 idle minutes, so the first visit can take about a minute. The free database lasts 30 days.

## Run it on your computer

    pip install -r requirements.txt
    uvicorn main:app --reload

Then open http://localhost:8000. Claude can't reach a localhost address, so test the connection after it's online.

Tests: `pip install pytest httpx`, then `pytest tests/test_rules.py`. With the app running, `python tests/test_flow.py`.

## Buyers, reminders and UPI

- **Deliveries** lists every delivery, with filters for the ones that need attention, are waiting, overdue or paid.
- **Buyers** groups deliveries by buyer name, shows what each one owes and gives a printable statement.
- **Remind** opens WhatsApp with a message ready. A person presses send. The history records that it was opened, since Swikar can't see whether it was sent.
- Add a **UPI ID** in settings and buyers see a QR code with the unpaid amount. Money goes straight to the supplier, who still records the payment.

## Rules used

- The buyer can object in writing within 15 days of delivery. Otherwise the delivery counts as accepted.
- Payment is due on the agreed date, up to 45 days after acceptance, or after 15 days if nothing was agreed in writing.
- An objection made in time pauses the clock, which restarts on the day it is resolved.
- Interest is three times the RBI Bank Rate, compounded monthly from the due date. Payments come off the invoice amount first.

The rules cover micro and small manufacturers and service providers with Udyam registration before the supply, and not traders.

These follow sections 2(b), 15 and 16 of the MSMED Act, 2006. A chartered accountant should review them before real use. This isn't legal advice.

## What this first version doesn't do

- It doesn't send WhatsApp messages or emails itself. Approved messages appear on the buyer's page on their date, and the buyer can add the due date to their calendar.
- It doesn't check the identity of the person who opens the buyer link.
- It doesn't take payments for its own plans. The prices shown are planned.
- It has no password reset or login rate limit yet.

Fonts: Anek Latin and Anek Devanagari by Ek Type, under the SIL Open Font License (`static/FONT-LICENSE.txt`).
