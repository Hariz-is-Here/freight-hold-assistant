# Design plan

Written on 8 Dec 2026, before building and before anyone looked at the data. It comes from the brief, the grading criteria and the GitHub guide in `Capstone2/Capstone2/`. Anything marked "check in the data" gets settled in Phase 0. It will drift as things get built, and the "Found while building" notes go at the end like last time.

## What it's for

When a customer asks "why is my container held?" or "why was I charged D&D?", an operations executive at Selat Bestari opens the job system, the customs portal, permit status, the carrier emails, the scans and the Excel tracker one by one, then answers from memory of the procedures. It's slow and often wrong.

This tool does the gathering. Staff get one page per shipment with the likely cause, a timeline, the evidence and the D&D split. Customers' Telegram questions arrive as tickets with a drafted reply and its sources, and a person checks it and sends it.

It's meant to be run by the company, not marked once and forgotten:

- it starts from a clean checkout with Docker Compose, no default passwords, and the first admin is made with a command
- new exports, emails and documents can be dropped in and read again without starting over
- when the AI is slow or down it still gives the evidence, the timeline and the D&D numbers, and says what's missing
- personal data stays on the company's machine. The cloud model only ever gets masked text

## Who uses it

| Who | Today | With the tool |
| --- | --- | --- |
| Customer (importer or exporter) | Chats or calls, then waits while someone digs | Sends a Telegram message, gets a checked reply with the cause and what happens next |
| Operations executive | Opens 5 or 6 systems for each question | Opens the ticket, reads the draft and its sources, edits if needed, approves |
| Supervisor | Can't see what's waiting or late | Sees every ticket, the overdue ones and who approved what, reassigns, sees response times and common causes |
| Admin | | Users and roles, links Telegram chats to customers, uploads new procedure versions. Can't approve replies |

Sales staff ask the same questions. For now they can use the shipment lookup with an ops account. A read-only sales role is a small add if the company wants it.

## What's done by code, by the AI and by a person

| Step | By | Why |
| --- | --- | --- |
| Reading the messy reports, tables, tracker and emails | Code | Same layout every time, has to be exact and repeatable |
| Text PDFs and OCR of scans | Code (PyMuPDF, Tesseract) | Local, no personal data leaves, confidence per word |
| Finding personal data | Code first (known values, patterns), then the local model for names the rules miss | Rules are provable; the local model catches Malay and English names in free text without data leaving the PC |
| Linking job, B/L, container, invoice, K1/K2, permit | Code | Matching numbers, no judgement needed |
| Turning email and tracker text into events | Cloud model, on masked text | Free text in two languages, needs reading. Output checked against the source |
| D&D days, amounts, split by cause and party | Code | Money. The brief says code, and so does common sense |
| Document mismatches | Code | Compare normalised fields with tolerances |
| Most likely cause | Code lists the open causes with evidence, the model picks one and explains | Rules alone miss nuance in the text; the model alone could invent a cause |
| Searching procedures and cases | Code (vectors plus full text) | Citations have to come from stored data |
| Drafting a customer reply | Cloud model, masked, from the gathered facts | Writing in the customer's language and tone |
| Checking the draft | Code | Every source, number and name is checked before a person sees it |
| Sending | A person approves, then code sends | Required, and it's where the company carries the risk |
| Linking a Telegram chat to a customer | Admin | Identity is a person's decision |

## How it fits together

```
 legacy job system (display only)            company files
 exports/: reports, SE16 tables, tracker,    procedures/, closed_cases/,
           emails, documents                 telegram_contacts.csv
        |                                           |
        v                                           v
 ingest: file checks -> readers -> OCR -> PRIVACY GATEWAY -> masked facts
        |                                   |
        v                                   v
 PostgreSQL: vault (encrypted real values)  | masked facts, events, documents,
                                            | procedure and case chunks with vectors
        |
        +-- shipment engine (code): links, timeline, causes, D&D, mismatches
        +-- knowledge search (code): vectors plus full text, current versions only
        |
 worker: Telegram poller -> ticket -> agent (LangGraph) -> draft -> checks
        |                                   |
        |                  egress guard ----+---> cloud model (masked text only)
        |                                   +---> local model, Ollama (sensitive steps)
        v
 web (FastAPI): sign-in, roles, lookup, tickets, approval, chatbot, admin
        |
 outbox -> Telegram (only after approval)      reminders -> SMTP
```

Everything on the left of the egress guard stays on the company's machine. The diagram for the README gets drawn properly in Phase 7.

## Stack

| Part | Choice | Why |
| --- | --- | --- |
| Language | Python 3.13 in the Docker image | One language for everything. Pinned in the image so the OCR and ML packages install cleanly |
| Web | FastAPI with Jinja2 templates and HTMX | Pages are made on the server, so every role check is in one place. Same pattern as Capstone 1 Scenario 1 |
| Database | PostgreSQL 17 with pgvector | One database for tickets, facts, vault, vectors and full text search. The work queue lives there too, so a message can't get lost between two systems |
| Agent | LangGraph for the customer message flow | Known from riverside-support-desk. Waiting for approval lives in the ticket table, not in a checkpoint |
| Cloud model | OpenAI behind one small adapter, structured outputs | The key from Capstone 1. Compared against a second model in the evaluation |
| Local model | Ollama on the host (RTX 3050 4 GB, 24 GB RAM): qwen3.5:4b, plus a multilingual embedding model such as bge-m3 | Sensitive steps and embeddings never leave the PC. Also the bonus |
| OCR | Tesseract with English and Malay inside the image, PyMuPDF for text and page images, OpenCV for deskew, faces and stamps | Free, local, handles rotation with its orientation check |
| Tracing | Langfuse, self-hosted (the images are already on this PC) | Traces stay local and hold masked text only |
| Telegram | Plain HTTP calls with httpx, base address as a setting, long polling with getUpdates | Same code against the simulator and the real Bot API, no public URL needed |
| Email | smtplib | Enough for one reminder per ticket |

The web app goes on port 8090, because 8081, 8082 and 1026 belong to the legacy system. The database port isn't published outside Docker.

## Data: from messy files to linked facts

Claude doesn't open the data. Phase 0 starts with a profiling script that prints only shapes: column names, row counts, and values with letters turned into a or A and digits into 9 (`MRDN26231095` becomes `AAAA99999999`). That's enough to write the readers without anyone's name leaving the PC. Once the gateway works, masked samples are fine to look at.

Every file is checked before it's opened: real type (not just the extension), size, page count, no JavaScript or embedded files in PDFs, email attachments are not opened. Then the readers:

- **Legacy reports:** repeated page headers, subtotals, comma decimals, trailing minus, dd.mm.yyyy dates, cp1252 text. Container numbers are normalised to `ABCU1234567` and checked with the ISO 6346 check digit, so a typo shows up instead of quietly breaking a link.
- **SE16 tables:** tab separated. The party master goes straight into the vault. Columns no answer needs (identity numbers, for example) aren't imported at all.
- **Ops tracker:** find the header row on each sheet, map the columns per layout, keep the remarks as text with sheet and row.
- **Emails:** Python's `email` package. The sender type (carrier, customs, customer, supplier, internal) comes from the domain and headers. References are pulled out with patterns. Emails that aren't about any shipment are kept aside.
- **Text PDFs:** PyMuPDF text with positions. Fields are read with layout rules per document type.
- **Scanned PDFs:** each page becomes an image. Tesseract's orientation check finds rotated pages and turns them, then the image is deskewed and cleaned and read in English and Malay, with confidence per word. Each page is classified from its title words (bill of lading, invoice, packing list, K1, K2, permit, delivery order, notice, ID card), which is also how a bundle gets split into its documents. Pages with low confidence are flagged, not guessed.
- **ID card pages:** found by their layout words, the IC number pattern and a face. The page is marked as an ID copy, the image never goes to any model, and the only fact kept is something like "ID copy on file for [PERSON_0012]".

Linking: job number, B/L, container, invoice, K1/K2 and permit numbers tie everything together. Each link records how it was made (exact field, pattern in text, fuzzy), so a doubtful link looks doubtful on screen. Anything that links to nothing goes on a data quality list, like in Capstone 1.

## Privacy gateway

This is the one place where personal data is taken out. Everything that goes to a model, the index, a trace or a log passes through it.

- **Personal data map:** built from the Phase 0 profile. It says which file, column, part of a page or part of an image holds personal data, across the exports, the tracker, the emails, the text and scanned PDFs, and the company files.
- **Vault:** real values (names, phones, emails, addresses, chat ids) are kept encrypted in their own table, with the key in `.env`. Text gets stable tokens such as `[PERSON_0012]`, `[CUSTOMER_C007]` and `[PHONE_0003]`, so the same person is the same token everywhere. Identity numbers aren't needed for any answer, so they're replaced with `[ID_NUMBER]` and not kept at all.
- **Finding it, in layers:** known values first (every name, phone and email from the party master, the Telegram contacts and email headers), then patterns (Malaysian IC, passport, phone, email, addresses with postcodes), then the local model reads free text and OCR output for names the first two missed.
- **Images:** no image ever goes to a model. Staff screens and the demo use a redacted copy with faces, ID pages, signatures, stamps and handwriting blacked out. How to find signatures and handwriting reliably: check in the data.
- **Egress guard:** the only function that can call the cloud model scans the whole request first, with the patterns and every value in the vault. If it finds anything, the call is blocked, the block is logged (masked), and the step falls back to the local model or to manual.
- **Putting names back:** tokens become real values only on the server, when a signed-in staff member whose role allows it opens a page, and when an approved reply is sent. Both are in the audit log. The AI never sees the real values.
- **Data minimisation:** the model gets the facts for one shipment and one question, not the whole job history or the party master.
- **Customer messages** are masked before the agent reads them.
- **Leaving Malaysia:** two things do. Masked text goes to the cloud model, and approved replies go out through Telegram, which is an overseas service. Replies carry only what the customer needs: the job reference, the cause and the next step, never identity numbers or other people's details. The DPIA includes a transfer impact assessment for both and is honest about what risk is left.
- **Retention:** tickets, messages and run logs are deleted after a set time by `fha purge`. The period is an assumption to agree with the company.
- **Breach plan:** in the runbook. Who decides, how to contain it (rotate keys, revoke the bot token, take the repo private), and notifying the Commissioner and the people affected within the deadlines in the 2024 amendment.
- **While building:** Claude, as a cloud coding assistant, only sees shapes, counts and masked output. The privacy note says this.

**Leak test**, a command run before committing logs and as part of the evaluation: put made-up canary people with fake IC numbers into a copy of the data, run the whole flow, then search every prompt, trace, index entry, log line and output for any vault value or pattern. Report the count per type. Target zero.

## Shipment answers

- **Timeline:** events in date order, each with the party involved (carrier, customs, customer, haulier, us). They come from the job status, the container list (discharge, gate out, empty return), charges, document dates (K1, permit, DO) and the emails and tracker remarks. Free text becomes events by the model, on masked text, picked from a fixed list of causes and with the exact quote. A check drops any event whose quote isn't in the source.
- **Causes:** one list, each tied to its procedure. Imports: HS code query (SOP-IMP-01), valuation query (02), physical exam (03), import permit (04), duty payment (05), delivery order not released (06), document mismatch (07), vessel delay or port congestion (08), consignee or haulier (09). Exports: missed cut-off (SOP-EXP-01), K2 query or permit (02), rolled cargo or empty container shortage (03), VGM (no SOP for it in the file names, check in the data).
- **Most likely cause:** code lists the causes still open on the "as of" date, with their evidence. The model picks the most likely one from that list and explains it. It can't add a cause or a source. If they conflict or there's nothing, the answer says "not enough evidence" and shows what there is.
- **D&D:** in code, with exact decimals. Free days and rates come from the tariff for that carrier, container type and direction, then the days over free time and the amount per tier. Each chargeable day goes to the cause that was open that day, and the party for that cause comes from POL-01 (current version), cited. The result is compared with the legacy charges and any difference is shown, not hidden. Check in the data: how the REF tariff file and TAR-01 relate, and which version applies to which dates.
- **Mismatches:** consignee (compared after normalising Sdn Bhd, punctuation and case), gross weight (units and a small tolerance), quantity and packages, across B/L, invoice, packing list and K1/K2. Cosmetic differences disappear in the normalising. Real ones show both values and both sources.
- **"As of" date** is a setting (`AS_OF_DATE=2026-11-20` for this data), so running days and amounts are right for the scenario.

Staff get all of this on a lookup page: type a job, B/L or container number.

## Procedures and closed cases

- `PROCEDURE_REGISTER.csv` says which version is current. Superseded versions stay in the database for history but every search filters them out, in SQL.
- Each PDF is split by its numbered sections, keeping the page numbers, and masked before chunking and embedding.
- Closed cases are masked, chunked and tagged with date, cause and outcome, and marked incomplete where things are missing. They show in their own box, "How similar cases were handled before (history, not rules)", and never as evidence for a current shipment. When a case did something the current SOP says not to do, the answer says so instead of copying it. The model compares each case with the current SOP when it's indexed, and I check those labels.
- Search uses pgvector and Postgres full text together, and gets compared with full text alone on my own questions (hits in the top 5, rank of the first right one). If nothing is close enough it says "no matching procedure or case". The threshold is set on the build questions.
- Citations (document, version, section, page) come from the stored chunk, never from the model's text. The link opens `/kb/<document>/<version>.pdf#page=<n>`. A closed case opens a redacted copy of its PDF, made with PyMuPDF, so the page looks the same with the personal data removed. All links need sign-in.
- When the admin uploads a new procedure version, it's checked and indexed, and the old one is marked superseded.

## Customer desk

One Telegram message, start to finish:

1. The poller calls getUpdates and saves each update with its `update_id` (unique) before moving the offset on. A crash can't lose a message, and a repeat can't make a second ticket.
2. A worker claims it (`SELECT ... FOR UPDATE SKIP LOCKED`). Messages from the same chat within a few minutes join the open ticket instead of opening new ones.
3. **Unlinked chat:** the ticket goes to Manual reply needed ("chat not linked"). No lookup happens at all, so nothing about any job can leak, not even whether it exists.
4. **Linked chat:** the message is masked. The model reads the intent (hold or delay, D&D, documents, procedure question, other), the language (English or Malay) and whether it contains instructions. References are found with patterns, and the model can only point at references that are in the text.
5. Every reference has to belong to the linked customer. One that doesn't is treated exactly like one that doesn't exist, and the ticket goes to manual.
6. The agent calls the tools: shipment answer, D&D, procedure search. The tools are code and only accept shipments that passed step 5.
7. **Draft:** the model writes the reply with placeholders and a source for each claim, following POL-02 (customer communication, current version).
8. **Checks:** every source exists and belongs to this shipment, every number is in the facts, there are no other customers' tokens or identity numbers, and there's no promise the evidence doesn't support. One retry with the problems listed, then manual with the reason.
9. The ticket goes to Pending review (draft and sources) or Manual reply needed (reason, no draft).

**Approval:** the reviewer sees the message, the draft, the sources (click to open), the evidence and similar cases. They approve, edit then approve, or reject with a reason. Edits are kept as before and after, with who and when. Approving puts one row in the outbox. The sender checks again that the chat is still linked to the shipment's customer, puts the real values back, sends, and marks the ticket Sent. If it crashes mid-send, the row stays "sending" for a supervisor to look at. It is never sent again by itself. There's no other way for anything to reach a customer.

Statuses: New, Pending review, Manual reply needed, Approved, Sent, Rejected, Closed.

**Telegram identity:** an admin links a chat to a customer after checking who it is. For the simulator, `telegram_contacts.csv` can be imported once by an admin, and that's in the audit log. Designed only: a one-time code the customer gets at the email address on file.

## Roles and sign-in

- Ops exec, supervisor and admin, as in the brief. Checked on the server for every route and every object. An ops exec only acts on tickets that are theirs or unassigned, and the admin can't approve. Tests call the routes directly with the wrong role and expect a refusal.
- Passwords hashed with scrypt (as in riverside-support-desk), sessions on the server with an HttpOnly cookie, a CSRF token on every form, and a lockout after repeated failed sign-ins. The first admin is made with `fha create-admin`, and there are no default passwords anywhere.
- Secrets (model key, bot token, vault key, database password) live only in `.env`. `.env.example` has placeholders, and the GitHub guide's two `git grep` checks run before every commit.
- An append-only audit log covers sign-ins, questions asked, drafts made, edits, approvals, sends, names put back, chat links and procedure uploads.

## Notifications

- Every page shows how many drafts wait for you (refreshed every 30 seconds) with a link to them. An ops exec sees theirs, a supervisor sees all.
- A reminder job runs every minute. It finds tickets in Pending review for longer than `REVIEW_REMINDER_MINUTES` with no reminder sent, claims each one, emails the reviewer and the supervisors with a link only, and stamps `reminder_sent_at` in the same transaction. That's one email per ticket, and because the state is in the database a restart neither resends nor skips.
- New tickets go to the ops exec with the fewest open tickets, so there's always a reviewer to remind. The supervisor can reassign.

## Staff chatbot

Read only. It has two tools: knowledge search (same citations and links as above) and tickets (status, who has it, what's overdue). The tickets query is filtered by the user's role in SQL before the model sees any row. Text goes in masked and names are put back on screen for staff allowed to see them. There's no approve or send tool for it to call.

## Load and failure

- Work queue in Postgres with leases and retries, a fixed number of agent workers, and a rate limit per chat (extra messages still join the ticket, they just don't each start a new run).
- Model calls: a cap on calls at once, a 60 second timeout, retries with backoff on rate limits and server errors, then the fallback: the local model for reading intent, a code-only answer (evidence, timeline and D&D without the narrative), or manual. The screen says which one it was.
- Cache: shipment answers keyed by a fingerprint of the facts and the prompt version (as in Capstone 1), embeddings by chunk hash, extracted events by email hash.
- Load test: a script sends a burst of messages through the simulator from many chats while many staff sign in and browse, then checks that each message has exactly one ticket and nothing was sent twice.

## AI harness

- Prompts live in `prompts/` with the version in the name. Every run records prompt version, model, tokens, time, cost and a hash of the masked input in `logs/runs.jsonl` (masked, committed).
- Every model call has a Pydantic output shape. The output is validated before use, retried once with the errors, then falls back.
- Guardrails: the egress guard, an instruction screen on customer messages, emails and documents (which always go in as quoted data, and tool arguments come from code, not the model), and the draft checks above.
- Traces go to self-hosted Langfuse, linked to the ticket.

## Evaluation

- Before reading anything, split the jobs into build and test (seeded random, imports and exports in both) and commit `eval/split.csv` first.
- Labels for the test jobs: cause, key evidence, D&D days and amount (worked out by hand in a worksheet), and mismatches. I label from the masked views, and the worksheet stays out of git.
- My own customer messages, easy and hard: English and Malay, an unlinked sender, someone else's container, an instruction hidden in the message, a question with no evidence behind it, and a VGM question that may have no procedure.
- Measures: cause accuracy, right evidence, timeline order and party, D&D exact, mismatch precision and recall, citations (document, section, page, current version), draft versus manual chosen right, made-up claims, leaks from the leak test, RAG versus keyword, time and cost. Two cloud models, plus the local model where it stands in.
- Error analysis and what changed, with the before and after results kept apart (like Capstone 1's frozen results).

## Cost and time saved

- Cost comes from the run log: tokens in and out per staff question and per customer message, the price from the provider's page with the date I read it, and embeddings at zero because they're local. Then per day at a volume I state and explain.
- Time saved: the steps and minutes for today's way of working (from the brief, with assumptions), and the "after" timed with a stopwatch on the prototype, review time included.

## PDPA sources to check

The privacy note has to cite current sources, so these get checked before it's written: the PDPA 2010 (Act 709), the Personal Data Protection (Amendment) Act 2024, and the PDP Commissioner's guidelines on cross-border transfer, data breach notification, appointing a DPO and data portability.

## Repo layout

```
freight-hold-assistant/
  README.md  LICENSE  .gitignore  .gitattributes  .env.example
  docker-compose.yml  Dockerfile  pyproject.toml
  src/fha/
    settings.py  cli.py  db/          settings, commands, schema and migrations
    safety.py                         file checks
    readers/                          reports, SE16, tracker, emails, text PDFs, OCR, bundles
    privacy/                          vault, detection, masking, images, egress guard, putting names back
    linking.py
    shipments/                        timeline, causes, D&D, mismatches, answer
    knowledge/                        procedures, cases, index, search, citations
    agent/                            LangGraph flow, intent, draft, checks
    tickets/                          tickets, outbox, reminders
    telegram/                         client, poller
    llm/                              cloud, local, cache
    web/                              app, auth, routes, templates, static
  prompts/
  eval/                               split, questions, scoring scripts (no data)
  tests/
  docs/                               plan, design, architecture, privacy, DPIA, security, load,
                                      harness, evaluation, cost, time saved, runbook
  logs/                               masked run log only
```

The data stays in `Capstone2/Capstone2/` and the README says where to point the settings.

## Rules for the design

1. Code does every number, date and link. The model reads free text and writes words.
2. Models only get masked text, through one guarded function. No image ever goes to a model.
3. Every claim in an answer or a draft points to a source the code can look up, and the screen shows the real source, never the model's copy of it.
4. Customer messages, emails, remarks and documents are data, never instructions.
5. Nothing reaches a customer without a person's approval, and only a linked chat gets shipment details.
6. Without the model, staff still get the evidence, the timeline and the D&D numbers, and tickets still go to manual.
7. When unsure, say so: "not enough evidence", "no matching procedure or case".

## Phases

Built so there's something useful early: the lookup page works before the customer desk exists.

| Phase | What | Done when | Rough size |
| --- | --- | --- | --- |
| 0 Setup | Repo with `.gitignore` first, Compose (db, web, worker), settings, shape profile of every file, legacy system started, build and test split | Profile of every file, split committed | Half a day |
| 1 Read and protect | Readers, vault, gateway for fields, free text, OCR text and images, egress guard, leak test with canaries | Every source row kept or set aside with a reason, leak test finds nothing | 1.5 days |
| 2 Documents | Text PDFs, OCR with rotation, bundles, ID pages, fields, linking, mismatches | Every document linked to a job or listed, mismatch check right on the build jobs | 1.5 days |
| 3 Shipment answers | Events from emails and remarks, timeline, causes, D&D, staff lookup page | Build jobs answered with evidence, D&D matches hand sums | 1.5 days |
| 4 Knowledge | Procedures and cases, masking, redacted copies, hybrid search, citations, keyword comparison | Citations open the right page, current versions only | 1 day |
| 5 Customer desk | Sign-in, roles, audit, Telegram poller, tickets, agent, approval, sender, reminders, chatbot, supervisor view | Message to draft to approval to sent in the simulator, one reminder that survives a restart | 2 days |
| 6 Harden | Leases, rate limits, fallbacks, load test, my own BotFather bot | Load test with no lost or doubled messages | Half a day |
| 7 Evidence | Evaluation with two models, error analysis, cost, time saved, docs, diagram, README with the improvement plan, video | Everything in section 9 of the brief | 1.5 days |

About 10 days of work in total. Dates get added once the due date is known. It overlaps with the Final Capstone build week (14 to 20 Dec), so the order matters more than the dates.

## Open questions

- Due date: ask the trainers.
- Does the Capstone 1 OpenAI key work here, and which models can it use? Last time it allowed gpt-6-luna, gpt-5.6-luna and gpt-4.1-mini.
- Downloads needed: the pgvector Postgres image, an embedding model for Ollama, Tesseract inside the Docker image, and the Python packages.
- Claude sees shapes, counts and masked text only. Confirmed?
- Check in the data: how the REF tariff and TAR-01 relate, whether the procedures hold personal data, what the status codes mean (the job system screens may have a legend), what the simulator needs to send a message as a customer, and whether there's anything about VGM.
