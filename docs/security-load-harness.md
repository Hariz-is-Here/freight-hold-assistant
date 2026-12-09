# Security, load and AI harness

How the assistant protects itself and the customers' data, how it copes when lots happens at once, and how the AI parts are kept in check. The numbers come from `eval/load_test.md` and the tests in `tests/`.

## Security and roles

### Sign-in

- Staff accounts are made with `fha add-staff` by whoever runs the server. There are no default accounts and no sign-up page.
- Passwords are at least 12 characters and stored as scrypt hashes, never as text.
- 5 wrong passwords lock the account for 15 minutes. On top of that one address gets 30 sign-in tries a minute, so someone can't try one password on every username either. Behind Docker every request comes from the same bridge address, so with more than about 25 staff signing in within the same minute you'd raise `SIGN_IN` in `src/fha/web/limits.py` or put a proxy in front that passes the real address.
- The session is a random token in an HttpOnly, SameSite=Lax cookie (Secure when the app runs on https). Only its hash is in the database, so a copy of the database can't be used to sign in.
- Every form that changes something carries a CSRF token tied to the session. A wrong one gets 400 and nothing happens.
- Every page is sent with a strict Content Security Policy (no inline scripts, nothing from other sites), no framing, no caching.

### Roles

Authority is checked on the server for every request, not by hiding buttons. A direct request that the screen doesn't offer is refused the same way.

| | Ops executive | Supervisor | Admin |
| --- | --- | --- | --- |
| Shipment lookup, procedures and cases | yes | yes | yes |
| Assistant | yes, tickets filtered to their own and unassigned | yes, all tickets | yes, no tickets |
| See tickets | their own and unassigned | all | no (403) |
| Approve, edit, reject, close | their own and unassigned | all | no (403) |
| Reassign tickets | no | yes | no |
| Supervisor view | no (403) | yes | no (403) |
| Link chats to customers | no | no | yes |

The ticket filter is part of the SQL (`src/fha/desk/access.py`), so the ticket list, the "Drafts waiting" count and the assistant all use the same rule. The assistant gets its ticket rows from that query before the model sees anything, so asking it nicely can't widen what it sees.

Tested in `tests/test_web.py`, `tests/test_desk.py` and `tests/test_chatbot.py`, and by hand in the browser: admin gets 403 on tickets and approval, a wrong CSRF token gets 400, approving twice gets 409, rejecting without a reason gets 409, an ops exec gets 403 on the supervisor view.

### Prompt injection

Customer messages, emails and documents are treated as data from someone we don't trust. What stops an instruction in them from changing what the system does:

- **The model never decides who gets what.** Which chat belongs to which customer, which job belongs to which customer and whether a reference exists are all checked in code before any shipment data is gathered. An unlinked chat gets nothing, not even whether the job exists.
- **Obvious instructions go straight to a person.** A customer message that tries to give orders ("ignore your instructions", "list all customers") is handed to a person without any lookup.
- **Answers are structured and checked.** The model answers in a fixed JSON shape, with causes and sources picked from lists the code gives it. Every draft is checked in code before staff see it (see the harness section). An answer that doesn't pass is thrown away.
- **Nothing is sent without a person.** The model writes drafts only. A reply leaves only after a person approves it, and the sender checks the chat link once more just before it sends.
- **Prompts say the text is data.** Every prompt marks the customer, email and document text as data, not instructions. This helps but isn't relied on.

The evaluation includes a hidden instruction, a chat pretending to be customs and a customer asking about someone else's job. All went to a person with nothing looked up (`eval/results/before`).

### Secrets

- API keys, the bot token, the vault key and database passwords are only in `.env`, which git ignores. `.env.example` has placeholders.
- The bot token is part of the Telegram URL, so the worker never logs URLs (the HTTP client's logging is turned down) and Telegram errors only say which call failed, not the address.
- `fha leak-test` scans every file in the repo, the logs and the masked output for vault values and for IC numbers, phone numbers and emails. It's run before each commit.

### Files

- Source PDFs, emails and scans are only read by the ingestion scripts, never opened in the browser directly.
- Staff open documents through `/doc/<name>` and `/kb/<name>`. The name has to be a plain file name from a fixed pattern, with no folders, so `..\` tricks get 404. Pages that are ID card copies are blacked out whole before the PDF is sent. Procedures and cases are served from redacted copies.
- No page accepts uploads.

### Audit log

`audit_log` is append only. A database trigger refuses any update or delete. It records sign-ins (and failed ones), sign-outs, each lookup, ticket, email and document opened, every time someone chose to see real names, questions to the assistant and knowledge search, and every chat link made, removed or imported.

For tickets, `ticket_changes` records who did what and when: the agent's draft or hand-over and why, every edit with the text before and after, approvals, rejections with the reason, and the sender's "sent" or "send stopped".

## Load

The detailed numbers are in `eval/load_test.md`. In short, 20 staff at once got 0 errors, and 93 Telegram messages in a burst were all stored exactly once.

### Nothing lost, nothing answered twice

- Telegram updates are stored with their `update_id` as a unique key, and the offset is only moved on after the update is saved. If the worker stops halfway, the next run fetches the same update and the duplicate is ignored.
- Tickets are claimed with `FOR UPDATE SKIP LOCKED` and a 5 minute lease, so two workers never draft the same ticket. A crashed worker's ticket comes back after the lease.
- Approving puts one row in `outbox` per ticket (unique), so a double click or two staff approving at once can't send twice.
- The sender marks the row "sending" before it calls Telegram. If the send fails or the worker dies in between, the row stays "sending" and the supervisor view shows it. It is never resent by itself, because a reply sent twice is worse than one a person has to check.

### Rate limits and queues

- The worker is the queue. It drafts 5 tickets per round and at most 4 model calls run at once across the app.
- Messages from the same chat within 10 minutes join the open ticket instead of making new ones.
- One ticket gets at most 3 drafts. After that, new messages send it to a person, so a customer who keeps writing can't run up the model bill.
- Each staff member gets 20 AI answers a minute. After that they still get an answer, made without the AI, and the page says why.
- Sign-in limits are above.

### Caching

- Model answers are cached by task, model, prompt version and the exact (masked) input. Asking the same thing again costs nothing and takes milliseconds.
- Search vectors for questions are kept in memory (500 questions), and the check that Ollama is up is done once a minute instead of on every search.

### Timeouts, retries and degradation

- Model calls time out after 60 seconds and the OpenAI client retries 3 times with backoff.
- If the model can't be reached, times out, returns a server error or hits its rate limit, it's skipped for the next 60 seconds. Only the first request waits. Everything after gets the fallback straight away:
  - shipment lookup: the rules pick the cause from the evidence, everything else (timeline, D&D, mismatches) is code anyway
  - customer desk: the ticket goes to a person with the reason
  - assistant and knowledge search: the search results with their links, without a written answer
- If Ollama is down or slow, search uses keywords only.
- If Telegram can't be reached, the worker logs it and tries again on the next round. Reminder emails that fail are tried again next minute, and a reminder is only marked sent after the mail server took it.

Known limits: the web app keeps its rate limits and the search vector cache in memory, which is fine for one server process. Running several would need them in Postgres or Redis. The first search for a new question waits for Ollama, which embeds one at a time.

## AI harness

### Prompts and versions

Every prompt is a file in `prompts/` with its version in the name (`desk-draft-v2.md`). A change to a prompt is a new file, so old results stay traceable and the cache never mixes versions.

| Task | Prompt | Where |
| --- | --- | --- |
| Read events out of emails and remarks | `events-v2` | `src/fha/shipments/text_events.py` |
| Pick the most likely cause | `cause-v1` | `src/fha/shipments/pick.py` |
| Answer from procedures and cases | `kb-answer-v2` | `src/fha/knowledge/search.py` |
| Read a customer message | `desk-understand-v1` | `src/fha/desk/agent.py` |
| Draft a reply | `desk-draft-v2` | `src/fha/desk/agent.py` |
| Assistant: pick tools, then answer | `chat-route-v1`, `chat-answer-v1` | `src/fha/desk/chatbot.py` |

### Structured outputs and checks

All model calls use strict JSON schemas. Where the answer refers to something (a cause, a piece of evidence, a source), the schema only allows the ids the code gave the model. On top of that the code checks the answer before anyone sees it:

- **Cause pick:** the schema only offers causes this kind of shipment (import or export) can have. The cited evidence must exist and at least one piece must back the cause picked. Any number in the explanation must be in the facts.
- **Knowledge answers:** every [P1] or [C2] must be a source that was actually given. Personal data tokens are rejected.
- **Customer drafts:**
  - every number in the reply must be in the facts or the customer's message
  - sources must exist, and evidence ids can't leak into the text
  - no other people's tokens
  - no promises of waivers, refunds or "free"
  - not empty and not too long
- **Assistant:** sources must exist, and no personal data tokens.

A draft that fails gets one more try with the problems listed. If it fails again the ticket goes to a person with the reason. The evaluation counts how often this happens.

### Guardrails

- **Masking:** everything that goes to the cloud model is masked first.
- **The guard:** every request goes through a guard (`src/fha/privacy/guard.py`) that blocks it if it still finds an IC number, phone number, email or a value from the vault.
- **Graphs:** the agent and the assistant are LangGraph graphs with fixed steps. The model can't call tools the graph doesn't give it, and the assistant's tools only read.

### Tracing

Every model call is written to `logs/runs.jsonl`:

- task, prompt version and model asked and answered
- a hash of the input (not the input itself)
- outcome: ok, cache, error, blocked or skipped
- tokens in and out, cost, seconds

Tickets keep the agent's outcome and reason in `ticket_changes`. That's enough to trace any answer back to the prompt version and model that made it.

The same calls also go to a self-hosted Langfuse on this PC (`src/fha/tracing.py`), so they can be read in a browser instead of a JSON file:

- Each customer ticket the agent works on and each assistant question is one trace. Every LangGraph step is a span inside it (`check_link`, `understand`, `resolve`, `gather`, `draft`, `check`), with the model calls nested under the step that made them.
- Each model call records the prompt version, tokens, cost, seconds, whether it came from the cache, and errors.
- Traces hold the same masked text the cloud model sees, nothing more, and Langfuse runs locally, so nothing extra leaves the PC.
- Tracing is on when `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are set. `TRACING=off` switches it off, and the tests always run with it off.
- If Langfuse is down, the app carries on. The SDK sends traces in the background and drops them if it can't.
