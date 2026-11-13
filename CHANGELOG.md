# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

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

[2.0.0]: https://github.com/esammostafa9-cloud/Varro-Agentic-RAG-System2/releases/tag/v2.0.0
