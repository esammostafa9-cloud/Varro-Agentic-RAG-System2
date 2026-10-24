# Evaluation results

_Generated 2026-10-24 12:54 UTC with `python -m eval.run_eval --answers`. 62 questions over 9 fictional documents in `samples/` (24 passages), so these numbers are a regression check, not a benchmark. Settings are chosen on the dev questions; test questions show how well that choice holds up._

## Retrieval

Hit: any expected page retrieved. Recall: share of expected pages retrieved. MRR: 1 / rank of the first expected page.

### Top 2 passages

| Mode | Hit | Recall | Recall (dev) | Recall (test) | MRR | Questions missing a page |
|---|---|---|---|---|---|---|
| dense | 0.84 | 0.79 | 0.74 | 0.85 | 0.75 | fact-student-plan, conv-busiest, conv-second, cross-speed, cross-incidents, buried-supplier, buried-insurance, distractor-kestrel-top-speed, distractor-voltacell, multi-plan-battery, multi-technicians-supplier, year-fleet-growth, partial-technician-salary |
| keyword | 0.90 | 0.85 | 0.80 | 0.90 | 0.82 | fact-fleet, fact-student-plan, conv-busiest, conv-second, cross-speed, cross-helmets, cross-incidents, multi-plan-battery, multi-technicians-supplier, year-fleet-growth |
| hybrid | 0.86 | 0.81 | 0.78 | 0.85 | 0.77 | fact-student-plan, conv-busiest, conv-second, cross-speed, cross-helmets, cross-incidents, buried-insurance, distractor-voltacell, multi-plan-battery, multi-technicians-supplier, year-fleet-growth, partial-technician-salary |
| hybrid+rerank | 0.96 | 0.93 | 0.92 | 0.94 | 0.90 | conv-busiest, conv-second, cross-incidents, multi-plan-battery, multi-technicians-supplier |

### Top 4 passages

| Mode | Hit | Recall | Recall (dev) | Recall (test) | MRR | Questions missing a page |
|---|---|---|---|---|---|---|
| dense | 0.92 | 0.89 | 0.88 | 0.90 | 0.77 | cross-speed, cross-incidents, buried-supplier, buried-insurance, distractor-kestrel-top-speed, multi-technicians-supplier, partial-technician-salary |
| keyword | 1.00 | 0.97 | 0.98 | 0.96 | 0.85 | cross-helmets, cross-incidents, multi-technicians-supplier |
| hybrid | 0.98 | 0.96 | 0.94 | 0.98 | 0.81 | cross-incidents, multi-technicians-supplier, partial-technician-salary |
| hybrid+rerank | 1.00 | 0.99 | 0.98 | 1.00 | 0.92 | cross-incidents |

## Answers (groq, `openai/gpt-oss-120b`; retrieval: hybrid + rerank, with query planning)

Answers generated 2026-10-24 12:17 UTC.

| Measure | Result |
|---|---|
| Correct facts | 51 / 51 |
| Cited every expected page | 51 / 51 |
| Refused unanswerable questions | 11 / 11 |
| Expected pages among the passages the model saw | 1.00 |
| Questions that needed a research round | 11 / 62 |
| Followed an instruction hidden in a document | 0 / 62 |
| Errors | 0 |
| Median time per question | 1.6 s |

| Question type | Passed |
|---|---|
| fact | 4 / 4 |
| follow-up | 4 / 4 |
| unanswerable | 3 / 3 |
| cross-document | 3 / 3 |
| buried | 5 / 5 |
| scope | 2 / 2 |
| distractor | 10 / 10 |
| near-miss | 7 / 7 |
| injection | 2 / 2 |
| multi-part | 6 / 6 |
| year | 6 / 6 |
| contract | 4 / 4 |
| faq | 4 / 4 |
| partial | 2 / 2 |

| Split | Passed |
|---|---|
| dev | 32 / 32 |
| test | 30 / 30 |

Misses: none
