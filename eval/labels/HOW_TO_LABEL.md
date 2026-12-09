# Labelling the test jobs

These labels are the answers the evaluation checks the system against. They come from a person reading the evidence, not from the system, so do them before looking at what the system says about these jobs.

Run `fha eval-sheets` once. It writes one sheet per test job to `work/eval/sheets/` (masked, not in git) and an empty `eval/labels/test_labels.csv` with one row per test job. Read the sheet, open the source files when you need more, and fill in the row.

Columns:

- **cause**: the main reason the shipment was held, delayed or charged, as one code from the list at the top of the sheet. Write `none` if nothing held or charged it, and `unclear` if the evidence is missing or conflicts so much that you couldn't tell a customer.
- **evidence**: the sources that prove the cause, separated by `;`, written the way the sheet names them, for example `email 20260615_0015.eml; Ops_Tracker sheet JUN-JUL 26 row 14`. One good source is enough.
- **dd_days** and **dd_amount**: total chargeable D&D days and the amount in RM as of 20/11/2026, worked out by hand from the container dates, the free days and the rates in TAR-01 (current version) and the REF tariff file. Leave blank for jobs with no D&D.
- **mismatches**: real differences between the B/L, invoice, packing list and K1/K2, separated by `;`, using `consignee name`, `shipper name`, `gross weight` or `packages`. Leave blank if the documents agree. Spelling, "Sdn Bhd" versus "Sdn. Bhd." and rounding inside 1% don't count.
- **notes**: anything odd, for the error analysis.

Keep your working (the hand sums) outside the repo. The CSV itself has only job numbers, codes and numbers, so it can be committed.
