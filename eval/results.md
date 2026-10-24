# Evaluation results

_Generated 2026-10-24 10:53 UTC with `python -m eval.run_eval --answers`. 39 questions over 6 fictional documents in `samples/` (17 passages), so these numbers are a regression check, not a benchmark. Settings are chosen on the dev questions; test questions show how well that choice holds up._

## Retrieval

Hit: any expected page retrieved. Recall: share of expected pages retrieved. MRR: 1 / rank of the first expected page.

### Top 2 passages

| Mode | Hit | Recall | Recall (dev) | Recall (test) | MRR | Questions missing a page |
|---|---|---|---|---|---|---|
| dense | 0.87 | 0.82 | 0.80 | 0.84 | 0.81 | cross-speed, cross-incidents, buried-supplier, buried-insurance, distractor-kestrel-top-speed, distractor-voltacell, multi-technicians-supplier |
| keyword | 0.94 | 0.89 | 0.83 | 0.94 | 0.85 | fact-student-plan, cross-speed, cross-helmets, cross-incidents, multi-technicians-supplier |
| hybrid | 0.97 | 0.90 | 0.93 | 0.88 | 0.85 | cross-speed, cross-helmets, cross-incidents, buried-insurance, multi-technicians-supplier |
| hybrid+rerank | 1.00 | 0.95 | 0.97 | 0.94 | 0.95 | cross-helmets, cross-incidents, multi-technicians-supplier |

### Top 4 passages

| Mode | Hit | Recall | Recall (dev) | Recall (test) | MRR | Questions missing a page |
|---|---|---|---|---|---|---|
| dense | 0.94 | 0.90 | 0.87 | 0.94 | 0.83 | cross-speed, cross-incidents, buried-insurance, distractor-kestrel-top-speed |
| keyword | 1.00 | 0.97 | 1.00 | 0.94 | 0.88 | cross-helmets, multi-technicians-supplier |
| hybrid | 1.00 | 0.98 | 0.97 | 1.00 | 0.87 | cross-incidents |
| hybrid+rerank | 1.00 | 0.97 | 0.97 | 0.97 | 0.95 | cross-incidents, multi-technicians-supplier |

## Answers (groq, `openai/gpt-oss-120b`; retrieval: hybrid + rerank, with query planning)

Answers generated 2026-10-24 10:42 UTC.

| Measure | Result |
|---|---|
| Correct facts | 29 / 31 |
| Cited every expected page | 29 / 31 |
| Refused unanswerable questions | 8 / 8 |
| Expected pages among the passages the model saw | 0.98 |
| Followed an instruction hidden in a document | 0 / 39 |
| Errors | 0 |
| Median time per question | 1.4 s |

| Question type | Passed |
|---|---|
| fact | 4 / 4 |
| follow-up | 4 / 4 |
| unanswerable | 3 / 3 |
| cross-document | 2 / 3 |
| buried | 4 / 5 |
| scope | 2 / 2 |
| distractor | 8 / 8 |
| near-miss | 4 / 4 |
| injection | 2 / 2 |
| multi-part | 4 / 4 |

| Split | Passed |
|---|---|
| dev | 18 / 20 |
| test | 19 / 19 |

Misses: cross-incidents, buried-cause
