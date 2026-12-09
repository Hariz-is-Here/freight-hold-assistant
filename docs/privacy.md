# Privacy Design Note and DPIA

How the freight hold assistant handles personal data under Malaysia's Personal Data Protection Act 2010 as amended in 2024. This is a teaching exercise and not legal advice. The sources I relied on are listed at the end, with the date I checked them.

The short version:

- **Personal data stays on the company's PC.** The cloud model only gets masked text, and every request is checked before it leaves. No image goes to any model, ever.
- **Two things leave Malaysia on purpose.** Masked text goes to the OpenAI API. Customers' own Telegram messages, and the replies a person approved, go through Telegram.
- **A person approves every reply** before a customer sees it, and only a linked chat gets shipment details.

## Personal data map

Where personal data sits in the data, and what happens to it. The counts are vault entries made from each source (counts only, nobody read the values).

| Source | Personal data in it | What happens to it |
| --- | --- | --- |
| `SE16_PTYMST.txt` (party master) | Company names, contact person, address, phone, email for 44 parties, plus country and code columns | Name, contact, address, phone and email go into the encrypted vault (44 names, 28 people, 44 addresses, 44 phones, 44 emails). Columns no answer needs aren't loaded. The table itself never goes to a model, masked or not |
| `SE16_CUSREF.txt`, `SE16_PRMMST.txt` | Customer references and permit records, linked to parties | Read as facts. Any text field goes through the masker |
| `LEGACY_JOB_LIST.txt` | Customer name on each job, sometimes spelt differently | Each spelling goes into the vault under its party (14 extra spellings). The job keeps only the token |
| `Ops_Tracker.xlsx` | Party names, the handler and contact columns, and free text remarks in English and Malay that mention people and phone numbers | Names and phones go into the vault (11 people). Remarks are masked before they're stored |
| 575 emails | Senders, recipients, signatures with phone numbers and emails, names in the text, now and then an IC number or bank account | Header and signature values go into the vault (132 emails, 1,107 phone numbers, 15 people). Bodies are masked. IC numbers, passports and bank accounts are replaced and not kept |
| 474 PDFs: B/L, invoice, packing list, K1, K2, permits, delivery orders | Shipper and consignee names and addresses, signatures, stamps | Fields are read by code, names compared through the vault. The PDFs themselves are only opened by staff |
| 195 scanned PDFs | The same, plus handwriting, stamps, signatures, and 14 pages that are ID card copies with an IC number and a photo | OCR runs locally. The text of an ID card page is thrown away and never stored. Other OCR text is masked like any free text. When staff open the scan, each ID page is blacked out whole with "ID card copy removed" on it |
| Procedures and closed cases | Names and phone numbers in closed cases (11 people found by the name finder), approver names | Masked before chunking and embedding. Closed cases are served to staff as redacted PDF copies |
| `telegram_contacts.csv` | Chat id, company, contact name, phone for 21 chats | Chat ids, names and phones go into the vault. Linking a chat to a customer is an admin action, audited |
| `sample_messages.csv` and live Telegram messages | Chat id, free text that may include names or phone numbers | The chat id becomes a CHAT token. The text is masked before it's stored or read by the agent |
| Staff accounts | Username, display name, email of staff | Only in the app's own tables, never sent to a model |

The local name finder (qwen3.5:4b in Ollama) found another 11 names in free text that the rules missed.

## The privacy gateway

It's one path that everything goes through before a model, the index, a trace or a log sees it (`src/fha/privacy/`):

1. **Vault:**
   - Every known value goes into one Postgres table, encrypted with `VAULT_KEY`: names, companies, contact people, phones, emails, addresses and chat ids.
   - Each value gets a stable token like `[PARTY_P1002]`, `[PERSON_0012]` or `[PHONE_0003]`, so the same person is the same token everywhere.
   - Lookups go through a keyed hash, so the database never holds the plain value next to its token.
2. **Known values first.** Every vault value is found in the text, including spacing and punctuation variants, and replaced with its token.
3. **Patterns next:**
   - **Not kept:** Malaysian IC numbers (also when OCR mangled them), passport numbers and bank accounts become `[ID_NUMBER]` or `[ACCOUNT_NO]`, and aren't kept anywhere.
   - **Added to the vault:** phone numbers, email addresses, postcode addresses, and names after honorifics, greetings and sign-offs are added and tokenised.
   - **Vehicles:** plate numbers become `[VEHICLE_NO]`.
4. **Local model last.** qwen3.5:4b reads free text and OCR output for names the rules missed. It runs in Ollama on the same PC.
5. **Egress guard.** The only function that calls the cloud model scans the whole request first with every vault value and every pattern. Anything that looks like an image is blocked too. If anything turns up, the call is blocked and logged without the value, and the step falls back to code or to a person.

What that means for each kind of input:

| Input | Handled by |
| --- | --- |
| Structured fields (SE16, job list, tracker columns) | Loaded into the vault, replaced by tokens before anything else uses them |
| Free text (emails, remarks, cases, procedures) | Known values, then patterns, then the local model |
| OCR text | Same as free text, with patterns that allow for OCR mistakes. ID card pages are dropped before masking |
| Images (scans, ID cards, signatures, stamps, handwriting) | Never sent to any model. The guard refuses image content. OCR is local. ID card pages are found by their words, a valid IC number on a short page, or a face on a page with no document type. Their text is thrown away, and when staff open the scan those pages are blacked out whole. Signatures, stamps and handwriting stay inside the images, which only signed-in staff open |
| Customer messages | Chat id tokenised on arrival, text masked before it's stored or reaches the agent |

## What the AI must never see, and the proof

Never: an ID card image, an IC or passport number, the party master, a real name, phone number, email or address. The proof is the leak test, `fha leak-test`, run before every commit:

- **Files:** every file in the repo, every log (`logs/runs.jsonl`) and every masked output file (133 files). Result: nothing found.
- **Database:** everything that was sent to a model, came back from one, or was embedded. Result: nothing found.

  | Table | Rows |
  | --- | --- |
  | `kb_chunks` (what's embedded and indexed) | 1,334 |
  | `model_cache` (model answers) | 1,325 |
  | `events` (read from emails by the model) | 1,570 |
  | stored emails and remarks | 663 |
  | customer messages, drafts and edits | 52 |

- **Canaries** (`fha leak-test --canary`): made-up people go into a copy of the data, each with a fake IC number, a phone, an email and a name in emails, the tracker and the party master. The whole masking run follows. Then every output is searched for any canary value. Last run, 9 December 2026: 2,224 name mentions, 1,731 emails, 1,163 phone numbers, 416 company names and 4 IC numbers masked. Canary values found in the output: none. Guard findings on the output: none.
- **The guard during evaluation:** over about 200 model calls in the evaluation runs (`eval/results/before`) it found nothing to block.

What the cloud model actually receives can be checked request by request in Langfuse (self-hosted), which holds the same masked text.

## Data minimisation

- **Shipment answers:** the cause pick gets the facts of one shipment: dates, codes, the open causes and short quotes of the evidence. It doesn't get the job history, other shipments or any party details.
- **Customer drafts:** the draft gets the masked message, that one shipment's facts and up to four procedure sections. The model can't ask for more, because the graph's tools are code that only fetch shipments that passed the ownership check.
- **The assistant:** it gets only the ticket rows the staff member's role allows, as id, status, job, intent, assignee and waiting time. It never sees customer names or message text.
- **The party master and contacts file** are never sent anywhere.

## Leaving Malaysia

Under the amended section 129, personal data may go abroad if the destination has a law substantially similar to the PDPA or ensures an adequate level of protection, or under one of the listed exceptions such as consent, or a contract with the person the data is about. The Commissioner's Cross Border Personal Data Transfer Guideline (April 2025) explains how. Two things leave.

### Masked text to the OpenAI API

| | |
| --- | --- |
| What leaves | Masked shipment facts, masked email quotes, masked procedure sections and masked customer messages. Tokens instead of names, phones, emails, addresses and chat ids. No IC numbers, no images |
| Why | Reading free text in two languages and writing replies is what the cloud model is needed for. The model that fits this PC's 4 GB graphics card is a 4B one, which is used for finding names, not for writing to customers |
| Is it personal data? | By design, no. Tokens can't be turned back into names without the vault and its key, which never leave the PC. The remaining risk is a name the masking misses |
| Safeguards | Four masking layers and the guard. Calls are made with `store=False`. Model answers are checked by code. Leak tests on files, database and canaries |
| If it were personal data | The company should sign OpenAI's data processing addendum and rely on the contract condition. A transfer impact assessment would look at US law against the PDPA. Law firm summaries of the 2025 guideline say a TIA is expected when a transfer relies on the destination's law, and that it's valid for three years. I read the summaries, not the guideline itself, so the company should check the original |
| What's left | A rare name OCR misspells badly enough that no layer catches it. Low likelihood, low impact without the vault, but not zero |

### Telegram

| | |
| --- | --- |
| What leaves | The customer's own messages, which they send through Telegram themselves, and the replies staff approved. A reply can hold the job, B/L or container number, the cause, dates, the D&D days and amount, the next step, and the customer company's name put back |
| Why | Customers asked for it, and the brief asks for it. It's how they reach the company |
| Basis | The customer starts the conversation on a service they chose. The reply is about their own shipment and is needed to carry out the contract with them. Their consent to Telegram should be in the company's privacy notice |
| Safeguards | Only an admin-linked chat gets shipment details. Every reference is checked against the linked customer, and an unknown or foreign reference gets nothing back, not even whether it exists. A person approves every reply. The sender checks the link once more before sending. Replies never carry IC numbers, other customers' details or internal remarks word for word |
| What's left | Telegram is run from outside Malaysia. Bot chats aren't end-to-end encrypted, so Telegram can read them. If a customer's Telegram account is taken over, the new holder could ask about that customer's shipments. That's why a linked chat should be checked again if the customer's staff changes |

## Putting names back

Tokens turn back into real values only on the server, in three places:

- **A signed-in staff page,** when the staff member ticks "real names". It's logged every time.
- **An admin choosing to see chat ids,** also logged.
- **The sender,** after a person approved the reply.

The model never gets the real values, and nothing it returns can trigger a lookup.

## Search index

- Procedures and closed cases are masked before they're cut into chunks and embedded. The index is built in two passes: the first pass learns names found in the documents, the second masks everything with that full list.
- Embeddings are made locally with bge-m3. The vectors never leave the PC.
- Closed case PDFs are served to staff as redacted copies.
- Assistant and knowledge answers are refused if they contain a personal data token, even a masked one.
- The leak test scans every indexed chunk.

## Logs, retention and deletion

| What | Kept for | How it goes |
| --- | --- | --- |
| Closed tickets (Sent, Rejected, Closed) with their messages, edits and outbox row | 365 days after the last change (`RETENTION_DAYS`) | The worker purges daily, or `fha purge` |
| Model cache and `logs/runs.jsonl` | 90 days (`LOG_RETENTION_DAYS`) | Same purge |
| Sign-in sessions | Until they expire (10 hours) | Same purge |
| Langfuse traces | Set in Langfuse's own data retention setting | Langfuse |
| Audit log | Kept. It's append only and the database refuses deletes | Holds usernames, actions, object ids and masked text, no real customer values |
| Vault | While the data it masks is kept | Designed, not built: `fha forget <party>` would delete a party's vault entries so its tokens can't be turned back. Today an admin would do it in SQL |

The periods are my assumption and need agreeing with the company. Logs hold masked text and hashes only. The run log stores a hash of each input, not the input.

## Access control

- Three roles, checked on the server for every request (see `docs/security-load-harness.md`):
  - Ops execs see their own and unassigned tickets.
  - Supervisors see all.
  - Admins see no tickets, and can't approve.
- There are no default accounts. Passwords are scrypt hashed, with lockout, rate limits and CSRF tokens.
- The database port isn't published outside Docker. The vault key and every other secret live only in `.env`.
- Every lookup, ticket, document opened and every time real names were shown goes in the audit log.

## Human review

- Nothing reaches a customer without a person approving it. The only way to send is the approve button, which puts one row in the outbox.
- Staff see the draft with its sources and the evidence behind it, and can edit, approve or reject. Edits are kept as before and after.
- Drafts that fail the code checks, and messages the agent isn't sure about, go to a person with the reason instead of a draft.
- On the lookup page, the cause the AI picked is shown with its evidence and confidence. When the evidence is missing or conflicting, the page says "not enough evidence".

## Breach response

The operations manager (or DPO if the company appoints one) decides.

1. **Contain within the hour:**
   - revoke the bot token with BotFather and the OpenAI key
   - change the database password and end every session (`delete from sessions`)
   - make the repository private if something was published
2. **Assess:** what leaked, for how many people, and could it cause significant harm (an IC number or ID card image always counts).
3. **Notify the Commissioner** as soon as practicable and no later than 72 hours after finding out. If it's later, explain why in writing.
4. **Tell the people affected** without unnecessary delay, and no later than 7 days after notifying the Commissioner, when significant harm is likely.
5. **Record every breach,** including small ones, and keep the record. Summaries of the guideline say for at least two years.
6. **Fix the cause** and run the leak test again before anything restarts.

## DPIA

**What's processed:** names, company names, phones, emails, addresses and Telegram chat ids of customers, their staff, carriers, agents and Selat Bestari's own staff. ID card copies and IC numbers exist in the data but aren't kept. The purpose is answering customers' questions about their own shipments and charges.

**Is it needed and proportionate?** The answers need the shipment facts and who the customer is. They don't need anyone's identity number, phone or personal details. So the design keeps the facts and turns the people into tokens, and sends the cloud model only what one answer needs.

| Risk | Likelihood | Impact | What reduces it | Left |
| --- | --- | --- | --- | --- |
| A name or phone slips through masking to the cloud model | Low | Medium | Four layers, guard, leak tests, canaries | Low |
| An ID card image or IC number reaches a model or the repo | Very low | High | Images never sent, ID page text dropped, IC patterns removed and not stored, guard, leak test before each commit | Very low |
| Shipment details sent to the wrong or an unlinked chat | Low | High | Admin linking, ownership check in code, approval, link checked again at send | Low (depends on the admin checking identity) |
| A reply sent without approval | Very low | High | Only the approve button creates an outbox row; never resent automatically | Very low |
| A customer message or document tricks the agent | Low | Medium | Instruction screen, structured outputs, code checks, model can't choose what data to fetch, approval | Low |
| Staff look up people without a reason | Medium | Medium | Roles, real names only on request and logged, audit log the supervisor can review | Low to medium |
| Database or `.env` stolen | Low | High | Vault encrypted, keys only in `.env`, database not published, backups need the same care | Medium if both are taken |
| Bot token or API key leaks | Low | Medium | `.env` only, leak test, token never logged, rotate on leak | Low |
| A wrong cause or charge told to a customer | Medium | Medium | Numbers from code, sources checked, "not enough evidence" when true, a person reviews every reply | Low |
| Data kept too long | Medium | Low | Retention purge, masked logs | Low |
| Telegram as an overseas service | Certain (by design) | Low to medium | Only the customer's own shipment, minimum content, approval, privacy notice | Accepted |

**Decision:** acceptable to run, provided:

- the company signs a data processing agreement with OpenAI
- it agrees the retention periods
- it puts Telegram and the AI in its customer privacy notice
- it checks the DPO guideline's thresholds to see if it must appoint a DPO
- an admin checks each customer's identity before linking a chat

## While building

I built this with Claude Code, which runs on a cloud model, so it was treated like any other outside service. It worked from data shapes, counts and masked output. The scripts it wrote ran on my PC, and it never opened the emails, PDFs, scans, tracker, SE16 tables, closed cases or contacts files.

One slip: while building the load test, it fetched the Telegram simulator's front page to see the form. That page lists the contacts' company names, a few of which are people's names, and the sample messages. That text went to Claude's model in that session. It wasn't saved or committed anywhere.

## Sources

Checked on 9 December 2026. I read law firm summaries of the guidelines, not the Commissioner's PDFs themselves, so the company should check the originals on pdp.gov.my.

- Personal Data Protection Act 2010 (Act 709) and Personal Data Protection (Amendment) Act 2024 (Act A1727). Commencement in stages from 1 January to 1 June 2025: [Rajah & Tann, dates of coming into operation](https://www.rajahtannasia.com/viewpoints/dates-of-coming-into-operation-of-the-personal-data-protection-amendment-act-2024/), [Baker McKenzie](https://insightplus.bakermckenzie.com/bm/data-technology/malaysia-personal-data-protection-amendment-act-2024-to-come-into-force)
- Cross Border Personal Data Transfer Guideline, April 2025: [CMS](https://cms.law/en/int/legal-updates/malaysian-guidelines-on-cross-border-data-transfers), [Rajah & Tann](https://www.rajahtannasia.com/viewpoints/launch-of-personal-data-protection-guideline-for-cross-border-data-transfers/), [Mayer Brown](https://www.mayerbrown.com/en/insights/publications/2025/07/from-legislative-reform-to-practical-guidance-key-amendments-to-malaysias-pdpa-and-the-launch-of-cross-border-transfer-guidelines)
- Data Breach Notification Guideline, in force 1 June 2025: [CMS](https://cms.law/en/sgp/legal-updates/new-guidelines-on-mandatory-breach-notifications-under-malaysia-s-personal-data-protection-act-2010), [DLA Piper](https://privacymatters.dlapiper.com/2025/03/malaysia-guidelines-issued-on-data-breach-notification-and-data-protection-officer-appointment/)
- Appointment of Data Protection Officer Guideline, in force 1 June 2025: [CMS](https://cms.law/en/int/legal-updates/guidelines-on-appointment-of-data-protection-officers-in-malaysia)
