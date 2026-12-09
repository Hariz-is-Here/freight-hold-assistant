# Load test

Run with `fha load-test` on 09/12/2026 on my laptop, with the web app, the worker, Postgres, Ollama and the Telegram simulator all on the same machine.

## Staff pages: 20 staff at once

20 signed-in staff each opened the ticket count, the ticket list, a shipment lookup and a procedures search 5 times, all at the same time. 400 requests in 16.1 seconds (24.8 a second), 0 errors.

| Page | Requests | Median (s) | 95% within (s) |
| --- | --- | --- | --- |
| /kb | 100 | 0.563 | 7.876 |
| /lookup | 100 | 0.284 | 0.402 |
| /tickets | 100 | 0.134 | 0.224 |
| /tickets/count | 100 | 0.134 | 0.28 |

The slow searches are the first time a question is asked. Its search vector comes from Ollama, which embeds one question at a time, so 20 new questions arriving together wait in line. After that the vector is kept in memory. If Ollama takes more than 15 seconds the search goes on with keywords only. The test reuses my 29 questions, so it hits that memory more than real staff would.

## Customer messages: a burst on Telegram

93 messages from 33 chats sent to the simulator 20 at a time while `fha worker` was running. 0 send errors. All of them stored: 93 rows for 93 different Telegram updates, so nothing lost and nothing stored twice. Messages from the same chat joined one ticket: 32 Manual reply needed, 1 Pending review. Everything was filed and read by the agent 44.4 seconds after the first message.

## One chat that keeps writing

A linked chat sent 8 messages in 4 waves, waiting each time for the agent. The agent ran 3 times, then the ticket went to "Manual reply needed" for a person with the reason that the customer kept writing, so one customer can't run up the model bill.

## Rate limits

The same person asked the assistant 21 questions in a row. Answer 21 came back without the AI and said why. Sign-ins are capped at 30 a minute from one address. This run had already signed in 21 staff from the same address, so wrong sign-ins got "too many attempts" (429) from try 10.

## When the model is down

The OpenAI address was pointed at a closed port, so every model call failed. Then a shipment lookup, a customer message and an assistant question, one after the other.

- Shipment lookup still answered, by rules (cause `k2_query`), in 11.8 seconds. That's the OpenAI client trying 3 more times before giving up. After that failure the model is skipped for 60 seconds.
- The customer desk sent the ticket to a person: "AI not available (the AI service failed a moment ago, so it is skipped for up to 60 seconds)", in 0.0 seconds.
- The assistant gave the search results without the AI (6 sources) in 0.0 seconds.

So only the first request after an outage waits. Everyone else gets the answer without the AI straight away, and the model is tried again after a minute.

## Repeated work

A new question to the assistant asked twice: 4.0 seconds the first time (two model calls), 0.03 seconds the second, from the model cache with no tokens spent. Search vectors for questions are cached in memory too, so the same question isn't embedded twice.

Test chats, tickets, links and their vault entries are removed at the end of the run.
