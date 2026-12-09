# Design

What the freight hold assistant does, who uses it, and how the pieces fit together. This describes what's built. `docs/plan.md` is the plan I wrote before building, kept as it was.

## The problem

Customers and sales staff at Selat Bestari keep asking two things: "why is my container held, delayed or not shipped?" and "why was I charged demurrage and detention, and whose fault is it?". The job system only keeps a status code like HLD or QRY. The reason is spread over carrier and customs emails, the Ops tracker remarks, permits, scanned documents and the procedures. Today an operations executive opens all of those one by one and answers from memory, which takes a long time and goes wrong easily.

The assistant does the gathering, works out the numbers, and drafts the answer. A person still checks it before a customer sees anything.

## Users

| Who | Asks or answers | What they do in the assistant |
| --- | --- | --- |
| Customer (importer or exporter) | Asks | Writes to the company's Telegram bot about a job, container or B/L number, in English or Malay. Gets a reply only after a person approved it |
| Operations executive | Answers | Looks up any shipment. Works on their own and unassigned tickets: reads the draft and its sources, edits, approves or rejects. Asks the assistant about procedures, past cases and their tickets |
| Supervisor | Answers, oversees | Everything an ops exec does, on all tickets. Reassigns tickets. Gets the supervisor view (response times, overdue reviews, stuck sends, common causes, recent decisions) and the reminder emails |
| Admin | Neither | Links Telegram chats to customers after checking who they are. Can't see tickets or approve replies, so the person who decides identity isn't also the one who sends |
| Sales staff | Asks | Not a separate role yet. They can use the shipment lookup with an ops account, or a read-only role can be added |

## How a question gets answered

**A customer message:**

1. The worker fetches it from Telegram and stores it once, under its Telegram update id. The chat id goes into the vault and only a token is kept.
2. It becomes a ticket, or joins the chat's open ticket if the chat wrote in the last 10 minutes. New tickets go to the ops exec with the fewest open tickets.
3. The LangGraph agent works through fixed steps:
   - **check_link:** is this chat linked to a customer? If not, it goes to a person and nothing is looked up.
   - **understand:** what's being asked, in which language, and is it trying to give orders?
   - **resolve:** does every job, B/L or container number in it belong to this customer?
   - **gather:** shipment facts, D&D and matching procedure sections.
   - **draft:** the model writes the reply with its sources.
   - **check:** code checks the draft. One retry, then hand-over.
4. The ticket shows as "Pending review" with the draft, or "Manual reply needed" with the reason. Staff see the count in the header on every page.
5. A person approves, edits and approves, or rejects with a reason. Edits are kept as before and after.
6. The sender checks again that the chat is still linked to the shipment's customer, puts the real names back, sends, and marks the ticket Sent.
7. If no one reviews a draft within `REVIEW_REMINDER_MINUTES` (120 by default), the reviewer and the supervisors get one email with a link.

**A staff lookup:** type a job, B/L or container number and get one page with:

- the most likely cause, and the evidence for it
- the timeline
- the D&D days and amount, split by cause and party
- document mismatches
- missing or conflicting evidence
- the procedure that applies

Real names show only if the staff member clicks "Show real names", and that's logged.

## Who does what, and why

| Step | Done by | Why |
| --- | --- | --- |
| Reading the old reports, SE16 tables, tracker, emails and text PDFs | Code | Same layouts every time, has to be exact and repeatable |
| OCR of scanned PDFs, turning rotated pages, splitting bundles, spotting ID card pages | Code (Tesseract, OpenCV, PyMuPDF) on this PC | Images never leave the PC, and every page gets a confidence score |
| Finding personal data | Code first (known values from the vault, patterns), then a local model (qwen3.5:4b in Ollama) for names the rules miss | Rules can be tested. The local model catches Malay and English names in free text without data leaving the PC |
| Linking emails, remarks and documents to jobs | Code | Matching numbers, no judgement needed. Each link records how it was made |
| Turning masked emails and remarks into dated events | Cloud model, masked text | Free text in two languages needs reading. Every event must quote the source, and a quote that isn't in the source is dropped |
| D&D days, amounts and the split by cause and party | Code | It's money. Free days and rates from the tariff, the party from POL-01 |
| Document mismatches | Code | Compare cleaned-up fields with tolerances, so "Sdn. Bhd." against "Sdn Bhd" doesn't count |
| Most likely cause | Code lists the causes with evidence, the model picks one and explains | Rules alone miss what the text says. The model alone could invent a cause, so it can only choose from the list and cite evidence ids |
| Search over procedures and cases | Code (pgvector with local bge-m3 embeddings, plus Postgres full text) | Citations have to come from stored data, not from the model |
| Drafting a customer reply | Cloud model, masked, from the gathered facts | Writing in the customer's language and tone is what the model is good at |
| Checking drafts and answers | Code | Every source, number and token is checked before a person sees it |
| Approving and sending | A person approves, code sends | The company is responsible for what it tells a customer |
| Linking a Telegram chat to a customer | Admin | Identity is a person's decision |

## Architecture

```mermaid
flowchart LR
    subgraph sources["Legacy system and company files (read only)"]
        exports["exports: job list, containers, charges,<br/>SE16 tables, Ops tracker, REF files"]
        mail["575 emails"]
        pdfs["474 PDFs, 195 of them scans"]
        company["procedures, closed cases,<br/>Telegram contacts"]
    end

    subgraph pc["Company PC: personal data stays inside this box"]
        ingest["ingest: readers, OCR,<br/>linking"]
        gateway{{"privacy gateway:<br/>vault, masking,<br/>local name finder"}}
        db[("Postgres + pgvector:<br/>encrypted vault, masked facts,<br/>events, documents, chunks,<br/>tickets, audit log")]
        ollama["Ollama: qwen3.5:4b names,<br/>bge-m3 embeddings"]
        engine["shipment engine (code):<br/>timeline, causes, D&D, mismatches"]
        kb["knowledge search (code):<br/>current versions only"]
        worker["worker: Telegram poller,<br/>LangGraph agent, sender, reminders"]
        web["staff web app (FastAPI):<br/>sign-in, roles, lookup, tickets,<br/>assistant, supervisor view"]
        guard{{"egress guard"}}
        langfuse["Langfuse (self-hosted)"]
    end

    openai["OpenAI API<br/>(masked text only)"]
    telegram["Telegram<br/>(overseas service)"]
    smtp["mail server"]
    staff(["staff browser"])
    customer(["customer"])

    exports --> ingest
    mail --> ingest
    pdfs --> ingest
    company --> ingest
    ingest --> gateway --> db
    gateway <--> ollama
    db --> engine
    db --> kb
    engine --> web
    kb --> web
    engine --> worker
    kb --> worker
    worker --> guard
    web --> guard
    ingest --> guard
    guard --> openai
    worker --> langfuse
    web --> langfuse
    customer <--> telegram <--> worker
    worker --> smtp
    staff <--> web
```

Everything in the middle box is new. The legacy system and its files are only read, never changed, and its database is never touched. Personal data crosses the box's edge in two places only:

- **Telegram:** customer messages come in through it, and approved replies go out through it, with names put back. This is covered in the privacy note.
- **The staff browser:** shows real names only to signed-in staff who ask for them.

OpenAI only ever gets masked text that passed the guard. Langfuse runs on the same PC.

## Data linking

The job number (`IM260001`, `EX260007`) is the main key. Everything else gets to a job through the numbers it shares with it:

| Source | Linked by |
| --- | --- |
| Container list and charges | Job number. Container numbers are cleaned up to `ABCU1234567` and checked with the ISO 6346 check digit, so a typo shows up instead of quietly breaking a link |
| Emails | Job, B/L or container numbers in the subject or body. If the job number in the text is wrong but the vessel and voyage match, the link says so |
| Ops tracker remarks | The job number on the tracker row |
| Text PDFs | B/L number on the document, invoice number on the packing list, permit number in the permit table |
| Scans | The B/L, container, invoice, permit or declaration numbers read by OCR, or the same scan file as a B/L or packing list on an earlier page (for bundles) |
| Closed cases | Not linked to current jobs at all. They're history, shown separately and never used as evidence |
| Telegram chats | Linked to a customer (party) by an admin, then to jobs through the job's customer |

Every link stores how it was made, and the screen shows it, so a weak link looks weak. Anything that links to nothing, or links to two jobs, goes on the data notes list for a person: 69 scan notes, 43 wrong references, 33 missing documents and 5 unknown references in this data.

## Assumptions

- **"Today" is 20 November 2026** (`AS_OF_DATE`), as the brief says. Days running and amounts are worked out to that date.
- **Procedure versions:** the procedure register is right about which versions are current. Superseded versions stay stored but are never searched.
- **D&D rules:**
  - Free time and rates come from TAR-01 (current version) and the REF carrier tariff file.
  - Who pays for each day follows POL-01, and the cause open on a day gets that day.
  - When the legacy charges disagree with the calculation, both are shown.
- **Telegram contacts:** the contacts file is a true list of which chat belongs to which customer. Importing it is an admin action and it's audited. For real customers an admin should check each one.
- **Closed cases** are history, not rules. Some of them record bad practice on purpose, so the assistant labels them as past cases and never as what to do.
- **Data that isn't stored:** identity numbers aren't needed to answer anything, so they're removed. The text of ID card pages isn't kept at all.
- **Message volume:** the cost estimate assumes the volumes in `docs/cost-and-time.md`. This data has 100 jobs and 575 emails between June and November 2026.

## What's built and what's only designed

Built and working against the simulator and the data:

- **Reading:** readers for every source, OCR with rotation and bundles, ID page handling, linking, mismatches
- **Privacy:**
  - vault, masking with the local name finder, egress guard
  - leak test: files, database and canaries
  - retention purge
- **Answers:** shipment answers with timeline, causes and the D&D split; procedures and cases search with citations and page links
- **Customer desk and staff app:**
  - Telegram desk with tickets, LangGraph agent, approval, sender and reminders
  - staff app with roles, assistant and supervisor view
- **Running it:** rate limits, caching, outage fallback, load test, Langfuse tracing, evaluation runner

Only designed, not built:

- a one-time code sent to the customer's email on file, so customers can link their own chat
- a read-only sales role
- uploading a new procedure version from the web page (today it's `fha kb-index`)
- running more than one web process. The rate limits and search cache live in memory, so they'd have to move to Postgres or Redis
- the improvement plan in the README

## Stack

| Part | Choice |
| --- | --- |
| Language | Python 3.13 |
| Web | FastAPI, Jinja2 pages made on the server, one small script for the waiting count |
| Database | PostgreSQL 17 with pgvector, which also holds the work queue |
| Agent | LangGraph |
| Cloud model | OpenAI `gpt-6-luna` (default), `gpt-5.6-luna` compared in the evaluation, structured outputs |
| Local models | Ollama: `qwen3.5:4b` for names, `bge-m3` for embeddings |
| OCR | Tesseract (English and Malay), OpenCV, PyMuPDF |
| Tracing | Langfuse, self-hosted |
| Telegram | Bot API over plain HTTP with long polling, base address as a setting |
| Running it | Docker Compose: db, web and worker |
