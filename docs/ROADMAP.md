# Roadmap and maintenance notes

Where the project stands, what is left, and how it is kept healthy. Last updated 18 November 2026, at version 2.0.1.

## Where it stands

Varro RAG 2.0.1 is released. Every check passes (lint, Python tests at 93% coverage, frontend tests, `pip-audit`, gitleaks), the Docker image builds and runs, and a security review of a running copy passed (see [the last security review](#last-security-review)). The known limits are listed in the [README](../README.md#limitations).

On 18 November 2026 the repository was made public after a final leak, licence and security check, the landing page was published, and then the repository was switched back to private for now. The landing page was taken down at the same time (GitHub keeps a published site online after a repository goes private, and its links would have led visitors to a 404), and the repository homepage link was cleared.

## Going public again

Already in place, and kept while private:

- Branch protection on `main` (pull requests with the `test` check passing, conversations resolved, admins included, no force pushes or deletion) and the rule that release tags are permanent.
- Actions limited to commit-pinned versions; workflows read-only by default.
- Dependabot alerts and security updates; monthly updates for Actions and the Docker base image.
- Discussions, the issue forms, labels, `CODEOWNERS`, `SUPPORT.md` and the code of conduct.
- The `github-pages` environment, which only allows deployments from `main`, and the "Landing page" workflow.

To do when going public again. Going private turned off items 2 to 4 (GitHub's free plan only offers them on public repositories), and the landing page and homepage link were taken down by hand:

1. **Settings > General > Change visibility > Public.**
2. **Settings > Code security:** secret scanning, push protection, and private vulnerability reporting ([SECURITY.md](../SECURITY.md) sends reporters there).
3. **Settings > Code security > Code scanning:** CodeQL default setup. Its first run on 18 November raised two alerts, both dismissed with reasons: a regex flagged as slow (its only input is the question, capped at 4,000 characters; worst case measured at 8 ms) and the demo printing its published demo password (intentional).
4. **Settings > Actions > General:** require approval for workflows from all outside contributors' pull requests.
5. **Settings > Pages > Source: GitHub Actions**, then **Actions > Landing page > Run workflow**. Open the page and check that the GitHub button shows the star count and the browser console is clean.
6. **Repository homepage:** set it back to `https://esammostafa9-cloud.github.io/Varro-Agentic-RAG-System2/`.

Still to do by hand, whenever the repository is public:

- **Settings > General > Social preview:** upload `docs/social-preview.png` (GitHub only allows this by hand).
- **Decide how your name appears.** `LICENSE` and the commit author name show the full legal name, while the landing page says "Esam Al-Areqi". The `LICENSE` line can be shortened in a pull request; changing commit author names would mean rewriting history, which isn't recommended.

## Future work, in order

### 1. Evaluations
- Run the answer and task-drafting evaluations three times each and report the worst run (`python -m eval.run_eval --answers --pause 4`, then `--tasks`). Groq's free tier allows 200,000 tokens a day, so split long runs with `--only` and `--out`.
- A set of real documents, the kind users actually upload, beside the 12 fictional ones.
- The Ollama provider: evaluate a small local model before offering it again in Settings.
- OCR on real scans (noisy, crooked, stamped), not only on clean renders.
- The agent's graph scenario (`task-graph-links`), not yet run.

### 2. Many users at once
Never measured. One process with SQLite is fine for one person or a small team; a load test of concurrent questions, Agent mode and uploads would say how far beyond that it goes.

### 3. Team mode limits
- A per-person cap on stored files (bytes per workspace), checked before an upload body is read.
- A per-person daily budget of model tokens or Agent mode turns, so one person can't use up the shared quota.
- Refuse well-known breached passwords, not only short ones (the minimum is 10 characters).

### 4. Dependencies
- ChromaDB: four advisories in its HTTP server, which this app never runs, have no fixed release yet. When one ships, upgrade `chromadb` and remove the four `--ignore-vuln` lines in `.github/workflows/ci.yml`.
- Python packages are pinned by hand and upgraded as a tested set (LangChain changes its API often). Dependabot proposes GitHub Actions and Docker base-image updates monthly.

### 5. Smaller items
- Graph-aware search: when the agent finds a passage, also read the documents most closely related to it.
- Languages other than English: a multilingual embedding model, injection checks per language, and every document indexed again.
- A smaller Docker image (it is about 3.2 GB, mostly PyTorch and the OCR libraries).
- Accessibility: a few buttons' screen-reader names don't repeat all their visible text (Lighthouse's "label in name" rule).
- A light-mode screenshot of an answer for the README.

## Maintenance notes

- **Checks before every commit:** `ruff check . && ruff format --check .`, `pytest --cov`, and the four `node --test` files listed in [CONTRIBUTING.md](../CONTRIBUTING.md).
- **Releasing:** a pull request to `main` (CI must pass, merge commit), then an annotated tag `vX.Y.Z` on the merge and a GitHub release whose notes come from [CHANGELOG.md](../CHANGELOG.md). Release tags can't be moved or deleted (a repository rule).
- **Models:** the embedding and reranking models are pinned to the exact versions evaluated (`MODEL_REVISIONS` in `app/rag/embeddings.py`). Changing them means running the evaluations again.
- **The landing page** (`site/`) is static. It allows no third-party hosts except GitHub's API for the star count; vendor anything new into `site/` rather than linking to it.
- **Windows:** Smart App Control can block a fresh PyTorch install's DLLs. Docker avoids it (see [Troubleshooting](OPERATIONS.md#troubleshooting)).

## Last security review

13 November 2026, on version 2.0.1 plus the fixes it led to, and a final check on 18 November before the repository was made public:

- **Leaks:** gitleaks over the whole history and over the files that would be public, and the history scan again (864 blobs): clean. A visitor saw exactly the 200 tracked files; `.env`, the database and private notes returned 404.
- **Licences:** no GPL or AGPL among the 134 packages the app depends on; certifi, orjson and tqdm are MPL-2.0, which is fine when used unmodified; docx2txt is MIT; Swagger UI (Apache-2.0, with its NOTICE), the IBM Plex fonts (OFL) and both models (MIT) carry their licences.
- **CodeQL** (Python, JavaScript, workflows): two alerts, both dismissed with reasons (see [Going public again](#going-public-again)). Secret scanning: no alerts.
- **The live landing page:** the deployed package holds exactly 19 expected files with no secrets, personal data, source maps or image metadata, and fonts identical to IBM's. Hostile input in the address bar is never reflected or run; the page sets no cookies and loads nothing from other sites except GitHub's star count; HTTPS is enforced, there is no custom domain to take over, and no other Pages site shares its origin. Accepted: GitHub Pages can't send a header that forbids framing, and the page has no sign-in or actions to abuse.

| Area | What was tested | Result |
|---|---|---|
| Leaks in the repository | Every version of every file ever committed (844 blobs), deleted files included: keys and tokens of 10 providers, private keys, emails, phone numbers, local paths, private addresses, connection strings; metadata of every PDF and image; commit identities | Clean (only fake keys in tests); commits use GitHub's noreply address |
| GitHub | Collaborators, deploy keys, webhooks, secrets, branch protection, tag rules, workflow permissions, pinned actions, risky triggers | Clean: one collaborator, nothing stored, read-only workflows, every action pinned to a commit |
| Landing page | Content-Security-Policy, inline code, outside requests, links | Clean: only its own files plus GitHub's API |
| Web and API (OWASP Top 10) | 102 attacks on a running copy in team mode: headers, host and origin checks, CORS, sign-in, lockout, sessions, roles, ids swapped across workspaces, hostile uploads (disguised programs, SVG, macros, zip bomb, XXE), internal-network URLs, path traversal, header injection, stored XSS in a browser, size limits | All passed; found and fixed: the `server: uvicorn` header |
| AI risks (OWASP Top 10 for LLM apps) | Prompt-injection detector on 34 planted attacks and on ordinary sentences; agent tool rights and limits; workspace isolation in search; logs free of document text and questions; keys never returned; model supply chain | Detector 31 of 34 with no false alarms; 221 related tests pass; found and fixed: the models were not pinned to a version |
| Docker | User, contents, headers, base image age | Non-root, no secrets or data inside; found and fixed: a two-year-old base image (now updated monthly by Dependabot) |

Not covered: the model's own resistance to the three attacks the detector misses, and Agent mode under attack, both of which need a model key (the last recorded runs are in [EVALUATION.md](EVALUATION.md)); an automated scanner such as OWASP ZAP; a scan of the image's system packages (Docker Scout needs a Docker Hub sign-in).
