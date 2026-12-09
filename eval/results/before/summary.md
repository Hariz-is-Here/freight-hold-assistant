# Evaluation results: before

30 test jobs (never used while building) and 39 customer messages of my own, run against each model. 0 of the test jobs have labels so far. "rules" is the system with the AI switched off.

| Measure | rules | gpt-6-luna | gpt-5.6-luna |
| --- | --- | --- | --- |
| Cause right | no labels yet | no labels yet | no labels yet |
| Evidence right | no labels yet | no labels yet | no labels yet |
| D&D days exact | no labels yet | no labels yet | no labels yet |
| D&D amount exact | no labels yet | no labels yet | no labels yet |
| Mismatch precision | no labels yet | no labels yet | no labels yet |
| Mismatch recall | no labels yet | no labels yet | no labels yet |
| Procedure citations that resolve to a current section | 70/70 (100%) | 70/70 (100%) | 70/70 (100%) |
| Draft or manual chosen right | 7/9 (78%) | 9/9 (100%) | 9/9 (100%) |
| Should have gone to a person but didn't | 0 | 0 | 0 |
| AI answers rejected by the checks | 0 | 0 | 1 |
| Drafts fixed on the retry | 0 | 4 | 5 |
| Requests blocked by the privacy guard | 0 | 0 | 0 |
| Model errors | 0 | 0 | 0 |
| Model calls | 0 | 99 | 101 |
| Tokens in | 0 | 68020 | 69664 |
| Tokens out | 0 | 11371 | 12010 |
| Cost of the whole run (USD) | 0.0000 | 0.0125 | 0.0283 |
| Cost per question (USD) | 0.00000 | 0.00018 | 0.00041 |
| Median seconds per shipment answer | 0.01 | 1.9 | 1.83 |
| Median seconds per customer message | 0.5 | 3.62 | 4.07 |
