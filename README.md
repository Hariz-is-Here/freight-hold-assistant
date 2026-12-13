# Freight hold assistant

By Muhammad Hariz Bin Zulkarnain, Capstone 2 for the Generative AI for Industry 4.0 course at SHRDC.

For the operations team at Selat Bestari Logistics, a freight forwarder and customs broker at Port Klang. It answers the two questions customers keep asking: "why is my container held, delayed or not shipped?" and "why was I charged demurrage and detention, and whose fault is it?".

- **Shipment lookup for staff.** Type a job, B/L or container number. You get:
  - the most likely cause and the evidence, with a link to each email, remark or PDF page
  - the timeline
  - the D&D days and amount split by cause and party
  - document mismatches
  - the procedure that applies

  Numbers and dates are worked out in code, not by the AI.
- **Customer desk on Telegram.** Each message becomes a ticket. The agent drafts a reply with its sources, or hands the ticket to a person with the reason. A person approves, edits or rejects it. Nothing reaches a customer without that approval.
- **Procedures and closed cases.** Search with citations to document, section and page, and a link that opens that page. Current versions only. Closed cases are shown as history, not rules.
- **Assistant and supervisor view.** A read-only assistant for procedures, cases and your own tickets. Supervisors also get response times, overdue reviews and common causes.

Personal data stays on the company's PC. The cloud model only ever gets masked text, and no image goes to any model.

## Demo video

https://github.com/user-attachments/assets/bf0895f3-f2fe-4415-9a80-5ac9cabe91cf

What the video shows, in order:

- Looking up job IM260012: the most likely cause with its evidence, then the D&D days and amount split by cause and party, the missing evidence and the timeline.
- A customer asks on Telegram why their container was held and whose fault the demurrage is. It becomes a ticket with a drafted reply and numbered sources.
- A staff member approves it. The history shows who did what and when, and the reply arrives on Telegram.
- A hard case: the same customer asks about a container that isn't theirs. The ticket goes to Manual reply needed with the reason, and nothing about that container is shared.
- The staff assistant answers a procedure question and cites document, section and page.
- A supervisor signs in and sees response times, overdue reviews, common causes and why tickets went to a person.
- The reminder email for a draft nobody reviewed. It only has a link to the ticket.

Names show as tokens like [PARTY_P1010] the whole way through. The real name only goes in when an approved reply is sent. The reminder was set to 1 minute for the recording, the default is 120.

## How it fits together

```mermaid
flowchart LR
    subgraph sources["Legacy system and company files (read only)"]
        files["exports, emails, PDFs and scans,<br/>procedures, closed cases"]
    end
    subgraph pc["Company PC: personal data stays here"]
        ingest["readers, OCR, linking"] --> gateway{{"privacy gateway:<br/>vault and masking"}} --> db[("Postgres + pgvector")]
        db --> engine["shipment engine and<br/>knowledge search (code)"]
        engine --> web["staff web app"]
        engine --> worker["worker: Telegram, LangGraph agent,<br/>sender, reminders"]
        web --> guard{{"egress guard"}}
        worker --> guard
        ollama["Ollama: names, embeddings"] <--> gateway
        langfuse["Langfuse"]
        worker --> langfuse
        web --> langfuse
    end
    files --> ingest
    guard --> openai["OpenAI API<br/>(masked text only)"]
    worker <--> telegram["Telegram"] <--> customer(["customer"])
    web <--> staff(["staff"])
```

The full diagram, the users, and what's done by code, the AI and a person are in [docs/design.md](docs/design.md).

## Run it

You need Windows or Linux with Docker Desktop, Python 3.12 or newer (I built it on 3.14), and [Ollama](https://ollama.com) with two models:

```
ollama pull qwen3.5:4b
ollama pull bge-m3
```

The legacy system's files go next to this folder as `../Capstone2` (or set `DATA_DIR`). To try the Telegram side, start the legacy system with its `system_start.bat`. It brings up the Telegram simulator and the test mailbox on port 8082.

1. Install and make your settings:

   ```
   python -m venv .venv
   .venv\Scripts\pip install -e .
   .venv\Scripts\fha setup
   ```

   `setup` writes `.env` with new random keys. Open it and add your OpenAI key (`LLM_API_KEY`). For tracing, add the keys of your own Langfuse too. `.env.example` explains every setting. Never commit `.env`.

2. Start the database and create the tables:

   ```
   docker compose up -d db
   fha db-upgrade
   ```

3. Load the data. This reads every file, masks it and links it to jobs. OCR needs Tesseract, which is inside the Docker image:

   ```
   fha vault-seed
   docker compose run --rm worker fha ocr
   fha ingest
   fha extract-events
   fha kb-index
   fha kb-embed
   ```

4. Make the first accounts. It asks for each password (at least 12 characters). There are no default accounts.

   ```
   fha add-staff admin1 --role admin --name "Admin"
   fha add-staff ops1 --role ops --name "Ops desk 1"
   fha add-staff super1 --role supervisor --name "Supervisor"
   ```

5. Link Telegram chats to customers. An admin does this on the Chat links page. For the simulator you can link everything in `telegram_contacts.csv` at once, and the import is audited:

   ```
   fha import-contacts --admin admin1
   ```

6. Start it:

   ```
   docker compose up -d web worker
   ```

   Or run `fha web` and `fha worker` in two windows. Open http://127.0.0.1:8090.

   For your own Telegram bot, set `TELEGRAM_API_BASE=https://api.telegram.org` and put the BotFather token in `TELEGRAM_BOT_TOKEN`.

Checks you can run any time:

| Command | What it does |
| --- | --- |
| `fha leak-test` | Personal data in the repo, logs, masked output or database |
| `fha leak-test --canary` | Same, with made-up people put into a copy of the data |
| `fha eval` | Evaluation on the test jobs and my own customer messages |
| `fha load-test` | Many staff and customers at once, then the model switched off |
| `fha purge` | Delete data past its retention period. The worker also does it daily |
| `pytest` | Tests |

## Using it

**Lookup.** Sign in and type a job, B/L or container number.

- **Names:** they show as tokens like `[PERSON_0012]` until you click "Show real names" on the result. That's written to the audit log, like sign-ins, lookups and every email or PDF you open.
- **AI pick** is ticked by default, so the model picks the most likely cause from the ones code found. Untick it if the model is slow or down. The causes, evidence and D&D numbers don't need it.
- **Scans:** ID card pages are blacked out when you open a scan.

**Tickets.**

- Ops execs see their own and unassigned tickets. Supervisors see all and can reassign. Admins don't see tickets and can't approve.
- "Drafts waiting" in the header updates every 30 seconds.
- On a ticket, edit the draft and approve it, or reject it with a reason. Edits are kept as before and after, with your name and the time.
- A draft waiting longer than `REVIEW_REMINDER_MINUTES` (120 by default) sends one reminder email to its reviewer and the supervisors, with a link and no customer details. A restart doesn't send it again.
- If a send fails halfway, the reply stays as "sending" for a supervisor to check. It's never resent by itself.

**Assistant.** Ask about procedures, past cases or your tickets. It only reads. It can't approve or send, and says so if you ask. It only knows about the tickets your role lets you see.

**Supervisor view.**

- tickets by status
- response times
- overdue reviews and stuck sends
- what customers ask about and the common causes
- why tickets went to a person
- the latest approvals and rejections

## Assumptions

- "Today" is 20 November 2026 (`AS_OF_DATE`), as in the brief.
- The procedure register is right about which versions are current.
- D&D:
  - Free time and rates come from TAR-01 (current version) and the REF tariff file.
  - Who pays follows POL-01.
  - When the legacy charges disagree with the calculation, both are shown.
- The Telegram contacts file says truthfully which chat is which customer. With real customers an admin checks each one.
- Closed cases are history, not rules. Some record bad practice on purpose.
- Retention: closed tickets are kept 365 days, logs and cache 90 days. This needs agreeing with the company.

More in [docs/design.md](docs/design.md#assumptions).

## When not to trust the answer

- **"Not enough evidence" or a low confidence.** The cause depends on emails and remarks someone wrote. If they didn't write it down, the assistant can't know it.
- **A weak link.** The evidence line says how each email or document was linked. "vessel and voyage" or "the job number in the text is wrong" are weaker than a job number match.
- **Scans with low OCR confidence.** They're flagged. Check the page itself before acting on a number read from a scan.
- **D&D that differs from the legacy charges.** The page shows both. The calculation follows the tariff and policy as written. The legacy figure may include a waiver or a manual change.
- **A closed case.** It shows what happened before, not what to do now.
- **Drafts in general.** Read the sources before approving. The checks catch made-up sources, numbers and promises, but not a wrong reading of a true email.

## Risks

- **A masking miss.** A name OCR misspells badly enough could slip past masking. Four layers and the guard make that rare, not impossible. See [docs/privacy.md](docs/privacy.md).
- **Telegram is an overseas service,** and bot chats aren't end-to-end encrypted. Customers' replies go through it.
- **Linking chats is a trust decision.** If an admin links a chat to the wrong customer, that chat gets the customer's shipment details.
- **About half of ordinary questions go to a person** in the evaluation so far. That's safe, but it saves less time until it comes down.
- **One process only.** The rate limits and search cache live in memory, so this runs as one web process.

## Built, and only designed

Everything above is built and runs against the simulator and the data. Only designed, not built:

- customers linking their own chat with a one-time code sent to the email on file
- a read-only sales role
- uploading a new procedure version from the web page (today it's `fha kb-index`)
- `fha forget <party>` to delete a customer's vault entries
- running several web processes, with the limits moved to Postgres or Redis
- the improvement plan below

## Improvement plan

This is my view of what should happen next, in order.

**1. Get the evidence written down in the first place.** The assistant can only find a cause someone recorded. Today it's spread over free text emails and tracker remarks in two languages, and the job system keeps only HLD or QRY.

- When anyone sets a hold or query status, they pick a cause from the same list the assistant uses (HS code query, permit pending, documents late and so on) and paste the job number of the email that proves it.
- In the tracker, a fixed "cause" column with a drop-down replaces part of the remarks. Phone numbers and names stop going into remarks, and people go in by their party id.
- Carriers and customs keep writing however they like, but our own staff put the job number in every email subject.

This is mostly a process change for the ops manager, a day to set up and a few weeks of reminding people. It costs almost nothing and it does more for accuracy than any model change. It also means less personal data floating around in free text. The risk is people picking any cause to get past the field, so the supervisor view should show how often each cause is picked.

**2. Pilot in shadow mode.** Two ops execs use it for four weeks on real messages. The drafts are compared with what they actually sent, and nothing is sent from the assistant yet. This gives real numbers for the hand-over rate and the review time instead of my estimates. About a week of my time to set up on a small server with HTTPS and nightly backups. The model cost is under a dollar a month (see [docs/cost-and-time.md](docs/cost-and-time.md)). The risk is staff trusting drafts too quickly, so the pilot also tracks how often they open the sources.

**3. Lower the hand-over rate.** Use the pilot's hand-overs and the labelled test jobs to see why the agent gave up, and fix the biggest group first. Probably that's reading events from emails better, and drafting a partial answer ("customs is still checking, we'll update you") instead of handing over. Two or three days at a time, each change checked against the frozen evaluation.

**4. Let customers link their own chat.** A one-time code goes to the email on file, so linking doesn't depend on an admin's judgement and a customer's new staff can link themselves. About three days, plus a line in the customer privacy notice about Telegram and the AI.

**5. Run it like a company system.**

- Move the rate limits and cache to Postgres so it can run more than one web process.
- Add monitoring for the worker.
- Run the evaluation every month on new jobs.
- Have someone own the DPIA and check the DPO guideline thresholds.

A couple of weeks spread over months, and it needs someone in the company to own it, not just me.

## Documents

- [Design](docs/design.md): users, flow, who does what, architecture, data linking, assumptions
- [Privacy Design Note and DPIA](docs/privacy.md)
- [Security, load and AI harness](docs/security-load-harness.md)
- [Evaluation](docs/evaluation.md), with results in [eval/results](eval/results), the [load test](eval/load_test.md) and the [RAG against keyword comparison](eval/kb_compare.md)
- [Cost per run and time saved](docs/cost-and-time.md)
- [The plan I wrote before building](docs/plan.md)

## How this was built

I built this with Claude Code (Anthropic) as a coding assistant. Because it runs on a cloud model, it was treated like any other outside service and kept away from the personal data:

- It worked from the brief, data shapes (letters turned into A and digits into 9), counts and masked output.
- It never opened the emails, PDFs, scans, tracker, SE16 tables, closed cases or contacts file.
- The scripts it wrote ran on my PC.

One slip is recorded in the privacy note: it once fetched the Telegram simulator's front page, which lists contact names and the sample messages.

I reviewed, ran and tested what it wrote, and I can explain each part.

## Licence

MIT, see [LICENSE](LICENSE).
