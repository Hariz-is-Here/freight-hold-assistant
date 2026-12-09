# Cost per run and time saved

## Prices

| Model | Input, per million tokens | Output, per million tokens |
| --- | --- | --- |
| `gpt-6-luna` (default) | USD 0.10 | USD 0.50 |
| `gpt-5.6-luna` (compared) | USD 0.20 | USD 1.20 |

From OpenAI's API pricing page (developers.openai.com/api/docs/pricing), read on 7 December 2026. The same table is in `src/fha/llm/__init__.py`, which prices every call in `logs/runs.jsonl` and in Langfuse.

The embeddings (bge-m3), the name finder (qwen3.5:4b), OCR and the database all run on the company's PC, so they cost electricity, not tokens.

## Tokens per call, measured

Averages over the calls that succeeded in `logs/runs.jsonl`, which counts the tokens the API reported for each call.

| Task | Calls | Tokens in | Tokens out | Cost per call, gpt-6-luna | Median seconds |
| --- | --- | --- | --- | --- | --- |
| Read an email or remark into events (`events`) | 1,167 | 1,237 | 139 | USD 0.000193 | 1.7 |
| Pick the cause for a shipment (`cause`) | 134 | 852 | 146 | USD 0.000158 | 1.7 |
| Read a customer message (`desk_understand`) | 55 | 283 | 48 | USD 0.000052 | 1.3 |
| Draft a customer reply (`desk_draft`) | 57 | 966 | 179 | USD 0.000186 | 2.0 |
| Assistant: pick tools, then answer (`chat_route` + `chat_answer`) | 9 + 9 | 355 + 538 | 48 + 69 | USD 0.000148 for both | 1.9 each |
| Answer from procedures and cases (`kb_answer`) | 5 | 682 | 126 | USD 0.000131 | 4.1 |

## Cost per question

- **A customer message:** one call to read it, then usually one draft. It's sometimes two drafts when the first fails the checks, and none when the chat isn't linked or the message is handed over straight away. In the evaluation's 39 messages that averaged USD 0.00023 per message with gpt-6-luna and USD 0.00052 with gpt-5.6-luna.
- **A staff shipment lookup:** one call to pick the cause, USD 0.00016. It's free if the staff member unticks "AI pick". In 6 of the 30 test jobs no cause had any evidence, so the answer was "not enough evidence" without a call.
- **An assistant question:** two calls, USD 0.00015.
- **A new email or remark:** one call to read it into events, USD 0.00019. It's done once, when it's ingested.

**Checking the estimate against what was measured:** the evaluation run with gpt-6-luna made 99 calls.

- **Worked out from the averages above:** 24 cause picks, 37 message readings and 38 drafts come to USD 0.01280.
- **Measured:** the API's own token counts for that run come to USD 0.01249.
- **Difference:** 3%. For gpt-5.6-luna the two agree to under 1% (USD 0.02838 against USD 0.02834).

## Cost per day

This data has 100 jobs, 575 emails and 88 tracker remarks between 1 June and 20 November 2026. That's about 17 new jobs a month and 4 emails or remarks a day. If each open job gets a couple of customer messages a week and staff look a few up, a normal day looks like the first column. The second column is a desk ten times as busy, to show how it scales.

| Per day | This data's size | Ten times busier |
| --- | --- | --- |
| Customer messages | 6 | 60 |
| Staff lookups with the AI pick | 10 | 100 |
| Assistant questions | 5 | 50 |
| New emails and remarks read | 4 | 40 |
| **Cost with gpt-6-luna** | **USD 0.0045** | **USD 0.045** |
| Cost with gpt-5.6-luna | USD 0.0097 | USD 0.097 |
| Per month (22 working days), gpt-6-luna | USD 0.10 | USD 0.99 |

Even at ten times the volume it's under a dollar a month. The cloud model isn't where the money goes. The PC, someone to look after it, and staff time are.

The first load of the whole data set was a one-off: reading 663 emails and remarks into events, about USD 0.13 with gpt-6-luna.

## How it's kept down

- **gpt-6-luna is the default.** In the evaluation it handled every hard customer message as well as gpt-5.6-luna at less than half the price (`eval/results/before`).
- **Code first.** Unlinked chats, other customers' references, instructions in messages and two-job messages are caught by code before any model call. Numbers, dates, D&D and mismatches never use the model.
- **Cache.** The same question with the same facts and prompt version is answered from `model_cache` with no tokens. Emails are read into events once.
- **AI pick can be switched off.** Staff can untick it on the lookup page and still get the causes, evidence and D&D from code.
- **Short inputs.** The model gets one shipment's facts and up to four procedure sections, not whole documents.
- **Limits.** At most 3 drafts per ticket and 20 AI answers per staff member a minute.
- **If volume grew a lot:** move email reading to a batch job overnight, and try the local model for reading intent.

## Time saved

The question: a customer asks "why is my container held, and why was I charged demurrage?" about one import.

**Before**, as the brief describes the work today, with my assumptions: an experienced operations executive, all the systems already open, one shipment, and both the hold and the D&D question in one message.

**After**:

- **The system part** is measured on the prototype: the worker picks the message up within 3 seconds, and the evaluation's median from message to draft was 3.6 seconds with gpt-6-luna.
- **The review part** is my estimate of reading the draft and checking its sources on the ticket page. I'll replace it with stopwatch times from reviewing five tickets in the prototype.

| Step | Before (minutes) | After (minutes) |
| --- | --- | --- |
| Read the message and find the job from the container or B/L number | 3 | 0.1 (system: ticket filed, reference matched to the customer) |
| Check the job and container screens: status, discharge, gate dates | 3 | 0 (system: in the facts) |
| Search the mailbox for carrier, customs and customer emails and read them | 10 | 0 (system: linked and read into events at ingest) |
| Check the Ops tracker remarks | 3 | 0 (system) |
| Open documents and scans: permits, declarations, mismatches | 6 | 0 (system) |
| Find the procedure and who pays | 5 | 0 (system: cited in the draft) |
| Work out the D&D days and amount from the tariff | 8 | 0 (system: worked out in code) |
| Read the draft and the cause it gives | | 1 |
| Open one or two cited sources to check | | 1.5 |
| Write the reply, or edit and approve the draft | 5 | 0.5 |
| **Total** | **43** | **3.1** |

**Time saved: about 40 minutes per question (93%).**

For a hold question without charges, the D&D step drops out: 35 minutes before, 3 after, 91% saved.

**What this doesn't count:**

- **Manual hand-overs:** questions the agent hands to a person still take close to the "before" time. In the evaluation about half the ordinary questions went to a person, so until that number comes down the average saving per question is lower.
- **Reminders:** time saved by the review reminders isn't counted.
- **Speed for the customer:** customers getting an answer sooner isn't counted either.
