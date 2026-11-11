# OCR results

_Generated 2026-11-11 10:46 UTC with `python -m eval.ocr_eval`: 6 sample pages (691 words) scanned at 200 dpi with one kind of damage at a time, read by the app's own PDF reading (RapidOCR), and compared with each page's real text. A small set: a regression check, not a benchmark._

| Scan | Word accuracy | Worst page | Word recall | Number recall | Seconds a page |
|---|---|---|---|---|---|
| clean: a clean 200 dpi scan | 0.98 | 0.94 | 0.98 | 0.95 | 7.1 |
| skew 2°: fed at a slight angle | 0.92 | 0.89 | 0.98 | 0.96 | 5.1 |
| skew 5°: fed clearly crooked | 0.60 | 0.40 | 0.98 | 0.96 | 5.9 |
| noise: speckled: grain and dust | 0.95 | 0.92 | 0.95 | 0.91 | 5.5 |
| blur: out of focus | 0.06 | 0.03 | 0.06 | 0.03 | 5.8 |
| poor lighting: faded, with a shadow across the page | 0.89 | 0.82 | 0.89 | 0.64 | 5.6 |
| JPEG 25: saved with heavy compression | 0.98 | 0.95 | 0.98 | 0.96 | 5.4 |
| fax: 100 dpi, black and white only | 0.93 | 0.89 | 0.93 | 0.90 | 5.5 |
| realistic: slight skew, yellowed paper, grain, softness and jpeg together | 0.92 | 0.89 | 0.99 | 0.96 | 4.9 |
| upside down: fed the wrong way round | 0.97 | 0.92 | 0.97 | 0.94 | 10.2 |

Word accuracy is 1 minus the word error rate; recall counts the page's words (or its words with digits) found anywhere in the reading. Pages: kestrel_annual_report_2025.pdf#2, kestrel_annual_report_2025.pdf#3, kestrel_staff_handbook_2026.pdf#2, kestrel_station_operations_review.pdf#9, kestrel_rider_safety_policy.pdf#1, kestrel_penang_launch_plan.pdf#1.
