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
