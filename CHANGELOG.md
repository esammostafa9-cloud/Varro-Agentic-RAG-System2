# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Security
- The embedding and reranking models are pinned to the exact versions evaluated, so a change on the Hugging Face Hub can't swap them under a new install.
- The Docker image is built on Python 3.11.18 (Debian 12 with current security fixes) instead of a two-year-old base, and Dependabot proposes base-image updates monthly.
- Docker and the demo no longer send a `server: uvicorn` header.
- transformers 5.25.0 (GHSA-p9cj-vqc4-6qf6, in the `transformers serve` command, which Varro never runs) with langchain-huggingface 1.3.0, which allows the newer huggingface-hub it needs.
- CI's dependency audit ignores four new orjson advisories and one Pillow advisory with no fixed release, all in code Varro never runs; SECURITY.md lists why.

### Documentation
- The README states the problem Varro solves, links to the website, and lists the planned work under Future work.
- SECURITY.md summarises the latest security review; CONTRIBUTING.md describes how releases are made.
- DEPLOY.md is now a short guide to running Varro on your own server.
- README Limitations: team mode has no per-person cap on stored files or model use.

### Removed
- `render.yaml` and the Render walkthrough: a hosted deployment is listed as future work.

### Community
- Issue forms for bugs, wrong or unsupported answers, and feature requests; questions and ideas go to Discussions.
- A full code of conduct (adapted from the Contributor Covenant 2.1), `SUPPORT.md`, `CODEOWNERS`, and an updated contributing guide and pull-request template.
- SECURITY.md: supported versions, what to expect after a report, and response times.

## [2.0.1] - 2026-11-13

### Fixed
- An answer the model left empty because it ran out of room is now reported as such, instead of being saved as "the documents don't contain this". Plain answers get more room (2,048 tokens), and an answer cut short says so.
- Scanned PDFs are rendered for OCR one page at a time, so a long scan no longer has to fit in memory at once.
- A PDF with text and many picture-only pages is no longer refused when OCR is installed: up to the page limit of them are read.
- A web page sent with corrupt compression is refused with a clear message instead of a server error.
- PyTorch is pinned (2.14.1) like every other dependency, so a new install gets the version that was tested.

### Security
- `APP_PASSWORD` can no longer be guessed by brute force: ten wrong passwords from one address lock it out for 15 minutes.
- An admin's export of someone's data leaves out the conversations of a person who is still active (they download their own); only the number is given.
- If team mode is switched off on a database with team accounts while other machines can reach the app and no `APP_PASSWORD` is set, the app refuses to start rather than make every visitor its admin.
- Behind a proxy, sign-in limits now count each visitor rather than the proxy (`render.yaml`, and DEPLOY.md for other proxies).
- CI scans the whole git history for secrets with gitleaks on every change.

### Documentation
- The README has a Team mode section: how to turn it on, add people and give them access, and what it protects.
- Troubleshooting notes, and docs that no longer describe Ollama or the OpenAI-compatible provider as usable.
- The landing page (`site/`) is redesigned: a turning stack of pages in the hero, the features on a wheel, team mode shown first through the ready-made demo, and copy buttons on every command. It loads nothing from other sites except GitHub's star count.

## [2.0.0] - 2026-11-13

The first public release of Varro RAG. It grew out of Sentinel RAG, an earlier single-page document Q&A app, and replaces it.

### Answers you can check
- Questions are answered from your own documents only, with every factual sentence citing a numbered passage. A citation opens the PDF page with the passage highlighted.
- Hybrid retrieval: keyword (BM25) and semantic (BGE) search, fused, then reranked by a cross-encoder. Multi-part and follow-up questions are planned into standalone searches, and an answer that falls short searches once more.
- Answers that cover only part of a question say what is missing; answers with nothing to go on say so instead of guessing.

### Agent mode
- An agent with role-limited tools: list, search and read documents through, follow the workspace graph, recall your own earlier conversations, look at the task board and the people, and work out sums and dates exactly.
- It drafts tasks and proposes changes, checklists, comments and notes; nothing takes effect until a person approves it.
- Tool names and the tools' own references are kept out of answers, and an answer claiming work that was not done is corrected.

### Tasks from documents
- Tasks drafted from a document, each with its owner, due date and source sentence, reviewed before they reach the board. Comments, checklists, history and an inbox; a new version of a document marks the tasks whose source changed.

### Safety and privacy
- Prompt-injection defence: sentences addressed to an AI are detected (through look-alike letters, invisible characters and base64), left out of the prompt and flagged; the rest is fenced as content.
- Strict security headers and CSP with no third-party hosts, trusted hosts, same-origin writes, upload checks, and API keys encrypted at rest and only sent to the address they were saved for.
- Logs carry error types and IDs, never document text or questions. Your data downloads in one file, and an account can be deleted.

### Running it
- Runs on your own computer; documents, embeddings and search stay there. Answers come from GPT-OSS 120B on Groq (20B as a faster option); local models through Ollama are listed and planned.
- Optional team mode with accounts and viewer, member and manager roles per workspace.
- Docker image and compose file, verified backups taken while the app runs, optional OCR for scanned PDFs, and a usage meter showing the tokens each answer used and each day's total.

### Measured
- An evaluation harness for retrieval, answers, task drafting, Agent mode, prompt injection, OCR and scale, with results in `eval/` and a write-up in `docs/EVALUATION.md`.

[2.0.1]: https://github.com/esammostafa9-cloud/Varro-Agentic-RAG-System2/releases/tag/v2.0.1
[2.0.0]: https://github.com/esammostafa9-cloud/Varro-Agentic-RAG-System2/releases/tag/v2.0.0
