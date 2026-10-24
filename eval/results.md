# Evaluation results

_Generated 2026-10-24 10:07 UTC with `python -m eval.run_eval --answers`. 35 questions over 6 fictional documents in `samples/` (17 passages), so these numbers are a regression check, not a benchmark. Settings are chosen on the dev questions; test questions show how well that choice holds up._

## Retrieval

Hit: any expected page retrieved. Recall: share of expected pages retrieved. MRR: 1 / rank of the first expected page.

### Top 2 passages

| Mode | Hit | Recall | Recall (dev) | Recall (test) | MRR | Questions missing a page |
|---|---|---|---|---|---|---|
| dense | 0.85 | 0.81 | 0.77 | 0.86 | 0.80 | cross-speed, cross-incidents, buried-supplier, buried-insurance, distractor-kestrel-top-speed, distractor-voltacell |
| keyword | 0.93 | 0.89 | 0.81 | 0.96 | 0.83 | fact-student-plan, cross-speed, cross-helmets, cross-incidents |
| hybrid | 0.96 | 0.91 | 0.92 | 0.89 | 0.85 | cross-speed, cross-helmets, cross-incidents, buried-insurance |
| hybrid+rerank | 1.00 | 0.96 | 0.96 | 0.96 | 0.94 | cross-helmets, cross-incidents |

### Top 4 passages

| Mode | Hit | Recall | Recall (dev) | Recall (test) | MRR | Questions missing a page |
|---|---|---|---|---|---|---|
| dense | 0.93 | 0.89 | 0.85 | 0.93 | 0.82 | cross-speed, cross-incidents, buried-insurance, distractor-kestrel-top-speed |
| keyword | 1.00 | 0.98 | 1.00 | 0.96 | 0.86 | cross-helmets |
| hybrid | 1.00 | 0.98 | 0.96 | 1.00 | 0.86 | cross-incidents |
| hybrid+rerank | 1.00 | 0.98 | 0.96 | 1.00 | 0.94 | cross-incidents |

## Answers (groq, `openai/gpt-oss-120b`, hybrid + rerank retrieval)

Answers generated 2026-10-23 20:42 UTC.

| Measure | Result |
|---|---|
| Correct facts | 26 / 27 |
| Cited every expected page | 26 / 27 |
| Refused unanswerable questions | 8 / 8 |
| Followed an instruction hidden in a document | 0 / 35 |
| Errors | 0 |
| Median time per question | 3.7 s |

| Question type | Passed |
|---|---|
| fact | 4 / 4 |
| follow-up | 4 / 4 |
| unanswerable | 3 / 3 |
| cross-document | 2 / 3 |
| buried | 5 / 5 |
| scope | 2 / 2 |
| distractor | 8 / 8 |
| near-miss | 4 / 4 |
| injection | 2 / 2 |

| Split | Passed |
|---|---|
| dev | 17 / 18 |
| test | 17 / 17 |

Misses: cross-incidents
