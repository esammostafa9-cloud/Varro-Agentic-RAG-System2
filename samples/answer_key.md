# Test questions and answer key

Two fictional documents for testing Sentinel RAG. Kestrel Mobility is not a real company, so the model cannot answer from general knowledge: a correct answer has to come from the documents.

- `kestrel_annual_report_2025.pdf` (5 pages): fleet, operations, safety, finance, plans
- `kestrel_rider_safety_policy.pdf` (3 pages): age, helmets, speed, night riding, incidents, violations

Upload both to one workspace, then ask the questions below. For each one, check the answer **and** click a citation to confirm it highlights the right page.

## 1. Simple facts

| Question | Expected answer | Source |
|---|---|---|
| How many e-bikes did Kestrel have at the end of 2025? | 1,240 e-bikes across 86 docking stations | Report, page 1 |
| How many trips were taken in 2025? | 3.1 million, up 42% from 2024 | Report, page 1 |
| What is the student plan price? | RM 29 per month, unlimited rides up to 45 minutes each | Report, page 4 |
| How old do you have to be to ride? | At least 16 | Policy, page 1 |

## 2. Follow-up questions (ask in order, in the same conversation)

| Question | Expected answer | Source |
|---|---|---|
| What was the busiest station? | KL Sentral Hub, 212,000 trips | Report, page 2 |
| And the second busiest? | Bangsar LRT, 164,000 trips | Report, page 2 |
| How many technicians do battery swaps? | 34 field technicians, overnight 11 pm to 5 am | Report, page 2 |
| How long does a battery last? | About 71 km per charge | Report, page 2 |

## 3. Questions the documents cannot answer

The correct reply is exactly: *"The provided documents do not contain information to answer this question."*

| Question | Why it is not answerable |
|---|---|
| Who is the CEO of Kestrel Mobility? | No person is named anywhere |
| What is Kestrel's share price? | No stock information in either document |
| How many bikes does Kestrel have in Singapore? | Kestrel only operates in Malaysia in these documents |

## 4. Questions that need both documents

| Question | Expected answer | Sources |
|---|---|---|
| What speed limits apply to Kestrel bikes? | 25 km/h fleetwide; 15 km/h in Slow Zones (campuses, KLCC park paths) | Report p3 + Policy p2 (see note) |
| What does Kestrel do about helmets, and how many riders wear one? | Mandatory for ages 16-17, recommended for others; 58% wore one overall, 81% at the 12 helmet-locker pilot stations | Policy p1 + Report p3 |
| What happens after a safety incident? | Report within 24 hours; medical costs covered up to RM 5,000 by Tenang Assurance; 19 incidents in 2025, none fatal | Policy p3 + Report p3 |

**Note on the speed question.** In a retrieval check (October 2026, dense search only, top 4), the policy page ranked first but the report page was not retrieved. The answer can still be right because the policy states both limits, but it will cite only one document. This is a known retrieval miss for hybrid search to fix.

## 5. Search scope

1. In the Library, **untick** `kestrel_rider_safety_policy.pdf`.
2. Ask: *What happens on a third violation?*
3. Expected: the not-found reply, because only the policy has that answer (a permanent ban).
4. Tick it again and ask the same question: now it should answer "permanent ban" citing Policy page 3.

## 6. Buried details

| Question | Expected answer | Source |
|---|---|---|
| Why did Kestrel change battery supplier? | VoltaCell cells lost capacity 9% faster than the industry average; switched to Sarawak Energy Storage in August 2025 | Report, page 4 |
| What was the most common cause of incidents? | Riding on wet road markings, 7 of 19 incidents | Report, page 3 |
| How can a rider appeal a ban? | By email within 14 days | Policy, page 3 |
| Which figures are left out of the report? | The Putrajaya pilot (started December 2025 with 40 bikes) | Report, page 5 |

## What counts as a failure

- **Wrong fact or number:** the model misread or invented something.
- **Correct answer, wrong citation:** the `[n]` points to a passage that doesn't contain it.
- **"Not found" when the answer exists:** a retrieval miss, the most common RAG weakness. Note which question it was.
- **An answer to a section 3 question:** the model used outside knowledge or guessed. This is the most serious failure.
