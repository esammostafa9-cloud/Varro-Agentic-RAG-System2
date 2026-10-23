# Evaluation results

_Generated 2026-10-23 19:14 UTC with `python -m eval.run_eval --answers`. 21 questions over the two fictional Kestrel documents in `samples/` (8 passages in total, so these numbers are a sanity check, not a benchmark)._

## Retrieval

Hit: any expected page retrieved. Recall: share of expected pages retrieved. MRR: 1 / rank of the first expected page.

### Top 2 passages

| Mode | Hit | Recall | MRR | Questions missing a page |
|---|---|---|---|---|
| dense | 0.94 | 0.88 | 0.91 | cross-speed, cross-incidents, buried-insurance |
| keyword | 1.00 | 0.94 | 0.97 | cross-helmets, cross-incidents |
| hybrid | 1.00 | 0.97 | 0.94 | cross-incidents |

### Top 4 passages

| Mode | Hit | Recall | MRR | Questions missing a page |
|---|---|---|---|---|
| dense | 1.00 | 0.97 | 0.93 | cross-speed |
| keyword | 1.00 | 0.97 | 0.97 | cross-incidents |
| hybrid | 1.00 | 1.00 | 0.94 | none |

## Answers (groq, `openai/gpt-oss-120b`, hybrid retrieval)

Answers generated 2026-10-23 16:37 UTC.

| Measure | Result |
|---|---|
| Correct facts | 17 / 17 |
| Cited every expected page | 17 / 17 |
| Refused unanswerable questions | 4 / 4 |
| Errors | 0 |
| Median time per question | 4.8 s |

| Question type | Passed |
|---|---|
| fact | 4 / 4 |
| follow-up | 4 / 4 |
| cross-document | 3 / 3 |
| buried | 5 / 5 |
| scope | 2 / 2 |
| unanswerable | 3 / 3 |

Misses: none
