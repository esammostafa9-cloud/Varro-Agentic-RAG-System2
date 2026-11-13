# Roadmap and maintenance notes

Where the project stands, what is left, and how it is kept healthy. Last updated 13 November 2026, at version 2.0.1.

## Where it stands

Varro RAG 2.0.1 is released. Every check passes (lint, Python tests at 93% coverage, frontend tests, `pip-audit`, gitleaks), the Docker image builds and runs, and a security review of a running copy passed (see [the last security review](#last-security-review)). The known limits are listed in the [README](../README.md#limitations).

## Going public

The repository is private until its owner decides to publish it. On the day:

1. **Settings > General > Change visibility > Public.**
2. **Settings > Code security:** turn on secret scanning, push protection and private vulnerability reporting ([SECURITY.md](../SECURITY.md) already tells people to use the last one). These only exist for public repositories on the free plan.
3. **Settings > Pages > Source: GitHub Actions**, then run the "Landing page" workflow once (Actions tab > Landing page > Run workflow). It skips itself while the repository is private and publishes `site/` once it is public.
4. **Settings > Environments > github-pages:** limit deployments to the `main` branch.
5. **Repository homepage:** set it to the Pages address, `https://esammostafa9-cloud.github.io/Varro-Agentic-RAG-System2/`.
6. **Settings > General > Social preview:** upload `docs/social-preview.png` (GitHub only allows this by hand).
7. Open the landing page and check that the GitHub button shows the star count and that the browser console shows no errors.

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

13 November 2026, on version 2.0.1 plus the fixes it led to.

| Area | What was tested | Result |
|---|---|---|
| Leaks in the repository | Every version of every file ever committed (844 blobs), deleted files included: keys and tokens of 10 providers, private keys, emails, phone numbers, local paths, private addresses, connection strings; metadata of every PDF and image; commit identities | Clean (only fake keys in tests); commits use GitHub's noreply address |
| GitHub | Collaborators, deploy keys, webhooks, secrets, branch protection, tag rules, workflow permissions, pinned actions, risky triggers | Clean: one collaborator, nothing stored, read-only workflows, every action pinned to a commit |
| Landing page | Content-Security-Policy, inline code, outside requests, links | Clean: only its own files plus GitHub's API |
| Web and API (OWASP Top 10) | 102 attacks on a running copy in team mode: headers, host and origin checks, CORS, sign-in, lockout, sessions, roles, ids swapped across workspaces, hostile uploads (disguised programs, SVG, macros, zip bomb, XXE), internal-network URLs, path traversal, header injection, stored XSS in a browser, size limits | All passed; found and fixed: the `server: uvicorn` header |
| AI risks (OWASP Top 10 for LLM apps) | Prompt-injection detector on 34 planted attacks and on ordinary sentences; agent tool rights and limits; workspace isolation in search; logs free of document text and questions; keys never returned; model supply chain | Detector 31 of 34 with no false alarms; 221 related tests pass; found and fixed: the models were not pinned to a version |
| Docker | User, contents, headers, base image age | Non-root, no secrets or data inside; found and fixed: a two-year-old base image (now updated monthly by Dependabot) |

Not covered: the model's own resistance to the three attacks the detector misses, and Agent mode under attack, both of which need a model key (the last recorded runs are in [EVALUATION.md](EVALUATION.md)); an automated scanner such as OWASP ZAP; a scan of the image's system packages (Docker Scout needs a Docker Hub sign-in).
