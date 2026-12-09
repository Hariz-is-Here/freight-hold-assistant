# Freight hold assistant

Work in progress.

## Staff web app

Staff sign in and type a job, B/L or container number. The page shows the likely cause, the D&D split, the document check, the timeline and the evidence. Each piece of evidence is a link to the email or the PDF page it came from.

Make an account first (it asks for the password, at least 12 characters):

```
fha add-staff ops1 --role ops --name "Ops desk 1"
```

Roles are `ops`, `supervisor` and `admin`. There are no default accounts.

Then start it with `docker compose up -d web` or `fha web`, and open http://127.0.0.1:8090.

Some things to know:

- Names show as tokens like `[PERSON_0012]` until you click "Show real names". That click is written to the audit log, and so are sign-ins, lookups and every email or PDF opened.
- Scanned PDFs are served with ID card pages blacked out.
- Five wrong passwords lock the account for 15 minutes. Sessions end after 10 hours.
- Untick "AI pick" if the model is slow or down. The causes, evidence and D&D numbers don't need it.

## Customer desk (Telegram)

Customers write to the company's Telegram bot. Each message becomes a ticket, the agent drafts a reply with its sources or hands the ticket to a person with the reason, and a staff member approves, edits or rejects it. Nothing reaches a customer without that approval.

Run the worker with `docker compose up -d worker` or `fha worker`. It polls Telegram every few seconds, files tickets, drafts replies, sends approved ones and emails reminders. `TELEGRAM_API_BASE` decides where it talks to: the simulator (`http://127.0.0.1:8082`) or the real Telegram API (`https://api.telegram.org`) with your own bot token in `.env`.

Before any chat gets shipment details, an admin links it to its customer on the Chat links page. For the simulator you can link the chats in `telegram_contacts.csv` in one go with `fha import-contacts --admin <admin username>`, and that import goes in the audit log. A chat that isn't linked gets nothing, and its ticket says why.

What staff see:

- Tickets lists what's yours and what's unassigned. Supervisors see everything and can reassign. Admins don't see tickets and can't approve.
- "Drafts waiting" in the header updates every 30 seconds.
- On a ticket you can edit the draft and approve it, or reject it with a reason. Edits are kept as before and after, with your name and the time.
- The sender checks again that the chat is still linked to the shipment's customer before it sends. If the send fails halfway, the reply stays as "sending" for a supervisor to check and is never resent by itself.
- A ticket waiting for review longer than `REVIEW_REMINDER_MINUTES` (120 by default) gets one reminder email to its reviewer and the supervisors. The email only has a link, no customer details. Because the "sent" mark is in the database, a restart doesn't send it again.

## Assistant and supervisor view

The Assistant page answers questions about the current procedures, the closed cases and the tickets you're allowed to see, with a link for each source. It only reads. It can't approve, edit or send anything, and if you ask it to it says so. The ticket list it gets is filtered by your role in the database before the model sees a row, so an ops exec only hears about their own and unassigned tickets, and an admin about none.

Supervisors get a Supervisor page: tickets by status, response times (message to reply sent, message to draft, draft to approval), overdue reviews, replies stuck in "sending", what customers ask about, the common causes on the shipments they asked about, why tickets went to a person, and the latest approvals and rejections.
