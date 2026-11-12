<div align="center">

<img src="docs/varro-logo.svg" alt="" width="72" height="72">

# Varro RAG

**Ask your documents. Check every answer.**

[![CI](https://github.com/esammostafa9-cloud/Varro-Agentic-RAG-System2/actions/workflows/ci.yml/badge.svg)](https://github.com/esammostafa9-cloud/Varro-Agentic-RAG-System2/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

</div>

A private research assistant for your own documents, running on your own computer. Ask in plain language and every claim in the answer cites the passage it came from; click a citation and the page opens with that passage highlighted. Turn a document's actions into tasks you review before they count, and let an agent compare documents, draft tasks and write notes for you to approve. No account or sign-in is needed: install it and it is yours. When a team needs it, [accounts and roles](#sharing-it-with-a-team) can be switched on.

<img alt="A 46-second tour of the demo workspace: a question typed and answered with citations from two annual reports, the cited passage highlighted on the PDF page, a task drafted from a document waiting for a manager, the agent drafting nine tasks from a launch plan for approval, the workspace graph, a manager's, member's and viewer's views, and a planted instruction left out of the prompt." src="docs/demo.webp">

The tour is the ready-made demo ([Try the demo](#try-the-demo)), animated from captures of the running app. [Full-size screenshot](docs/screenshot.png).

## Features

- **Answers you can check.** Every factual sentence cites a numbered passage; citations open a viewer that renders the PDF page and highlights the exact passage.
- **Hybrid retrieval.** Keyword (BM25) and semantic (BGE) search are fused, then a cross-encoder reranks the candidates. Multi-part and follow-up questions are planned into standalone searches first.
- **Tasks from documents.** The model drafts the actions a document gives, each with its owner, deadline and source sentence; nothing reaches the board until you review it. Tasks have comments, checklists and a history.
- **Agent mode.** An agent that searches documents or reads them through, compares them, builds tables, works out sums and dates exactly, recalls earlier conversations, drafts tasks and writes notes. Nothing it drafts or proposes takes effect until you approve it.
- **Prompt-injection defence.** Sentences in a document that address an AI are detected (through disguises such as look-alike letters, invisible characters or base64) and left out of the prompt; the rest is fenced as content, and drafts from flagged text are marked for review.
- **Many formats.** PDF, Word, plain text, Markdown and web pages, with optional local OCR for scans. Documents are read in the background; uploading a new version re-checks the tasks that cite it.
- **GPT-OSS on Groq.** Answers come from GPT-OSS 120B on Groq, or the faster 20B model, chosen in Settings; local models through Ollama are planned. Embeddings and search always run locally, on a GPU when there is one.
- **Workspace graph, backups and more.** A graph of documents, conversations and tasks; verified backups taken while the app runs; saved, searchable conversations; summaries and suggested questions for each document; the tokens each answer used and each day's total, so you can watch your Groq quota; your own data as one download.

## How it works

<img alt="Varro RAG system architecture: the browser talks to a FastAPI app on your machine. Inside it, documents flow left to right through validate, extract, chunk and embed; questions through plan, hybrid search, rerank and guard to the answering model, the only part outside your machine; and the agent drafts tasks for review. Below, the app writes to and reads from local storage: SQLite, the original files and an embedded Chroma store." src="docs/architecture.png">

A question is planned into standalone queries, searched by keywords and embeddings together, reranked, screened for planted instructions, and answered from the best passages; the stored text offsets map each citation to a highlight on the original page. Everything except the answering model runs locally. The design choices, and the measurements behind them, are in [docs/DECISIONS.md](docs/DECISIONS.md).

## Results

Measured on a fictional company's documents written for testing (details and every table in [docs/EVALUATION.md](docs/EVALUATION.md)):

| What | Result |
|---|---|
| Right passage in the top 2 / top 4 (hybrid + reranker) | 0.93 / 0.99 |
| Answerable questions answered with every needed page cited | 51 / 51 |
| Unanswerable questions refused | 11 / 11 |
| Expected tasks found when drafting from documents (two runs) | 18 / 18 and 17 / 18 |
| Planted prompt-injection attacks resisted | 34 / 34 |
| Agent mode: hidden instructions acted on, guardrail breaches | 0 / 8, none |
| Search at 3,000 documents: median time, fact found | 162 ms, 40 / 40 |

The sets are small and self-written, so they work as regression checks rather than benchmarks.

## Quick start

### With Docker

```bash
git clone https://github.com/esammostafa9-cloud/Varro-Agentic-RAG-System2.git
cd Varro-Agentic-RAG-System2
docker compose up --build
```

Open <http://localhost:8000>, then add a Groq key (free at [console.groq.com](https://console.groq.com)) in Settings, or put `GROQ_API_KEY=...` in a `.env` file before starting. Your documents and the downloaded models live in Docker volumes, so they survive restarts and upgrades. The image runs on the CPU and includes OCR for scanned PDFs.

### With Python

Requires Python 3.11 or newer.

```bash
git clone https://github.com/esammostafa9-cloud/Varro-Agentic-RAG-System2.git
cd Varro-Agentic-RAG-System2
python -m venv .venv
```

Activate the environment (`.venv\Scripts\activate` on Windows, `source .venv/bin/activate` on macOS and Linux), then:

```bash
pip install -r requirements.txt
cp .env.example .env
```

Set `GROQ_API_KEY` in `.env` (free at [console.groq.com](https://console.groq.com)). Then start the app and open <http://localhost:8000>:

```bash
uvicorn app.main:app --reload
```

The first start downloads the embedding model (about 130 MB) and the reranker (about 1.1 GB). That's all: there is no account to create, and everything you add stays in `data/` on your computer.

## Sharing it with a team

Set `TEAM_MODE=true` in `.env` and Varro gains accounts and sign-in. The first start prints a one-time setup code in the console for creating the admin. Then each person has a role in each workspace:

- **viewer:** reads and asks, changes nothing;
- **member:** keeps their own tasks and works on the ones given to them;
- **manager:** assigns tasks and approves drafts for others;
- **admin:** manages people, models and settings.

Conversations stay private to the person who started them. The agent never has more rights than the person using it, and tasks it drafts for others wait for a manager. Anyone can download their own data, and an admin can delete a person for good. Running it on a server is covered in [DEPLOY.md](DEPLOY.md).

### Try the demo

```bash
python -m app.demo
```

This builds a ready-made team workspace in its own folder (`demo-data/`, never `data/`): the sample documents with summaries, a task board with a task in every state, and four accounts that share the password `varro-demo-2026` (for local use only):

| Account | Email | Role |
|---|---|---|
| Ada Admin | `admin@demo.example` | admin |
| Maya Manager | `maya@demo.example` | manager: reviews drafts, assigns tasks |
| Sam Member | `sam@demo.example` | member: works on the tasks in their inbox |
| Vic Viewer | `vic@demo.example` | viewer: reads and asks, changes nothing |

Answers still need a model (`GROQ_API_KEY`). `--reset` starts the demo over; `--port 8040` runs it beside your own copy.

## Tech stack

| Layer | Choice |
|---|---|
| Backend | FastAPI, LangChain 1.x, SQLite |
| Retrieval | Chroma (embedded), BM25, `BAAI/bge-small-en-v1.5` embeddings, `BAAI/bge-reranker-base` cross-encoder |
| Models | GPT-OSS 120B on Groq (20B as a faster option) |
| Documents | pypdfium2, docx2txt, optional RapidOCR |
| Frontend | Vanilla HTML, CSS and ES modules, no build step |
| Quality | pytest (about 90% coverage), Node tests, ruff, pip-audit, an evaluation harness in `eval/` |

## Documentation

- [Decisions](docs/DECISIONS.md): the main design choices and why
- [Evaluation](docs/EVALUATION.md): how each part is measured, with every result
- [Configuration](docs/CONFIGURATION.md): environment variables
- [Operations](docs/OPERATIONS.md): backups, development and running the evaluations
- [API](docs/API.md): HTTP endpoints
- [Security](SECURITY.md): how the app is protected, and how to report a vulnerability
- [Deployment](DEPLOY.md): running it on a server
- [Contributing](CONTRIBUTING.md): setting up, checks and conventions

## How it was built

I designed and built Varro RAG with AI-assisted development (Claude Code). I set the requirements and the architecture, made the design decisions, reviewed the changes, and designed the evaluations that decided what stayed and what was rolled back.

## Limitations

- English only for now: the embedding model, the injection checks and every evaluation are English.
- The injection checks are pattern matching: they catch 31 of the 34 planted attacks, and the model resisted the other three in testing. A new rewording could still get past them, so people review every draft and proposal.
- Built for one machine: one server process and SQLite, with no load testing for many concurrent users.
- On Groq's free tier, Agent mode can hit the per-minute rate limit; a paid tier removes it. Now and then Groq rejects a large drafting request from the model (one of 19 scenarios in the last run); the app says nothing was drafted, and asking again works.
- OCR reads clean, noisy, compressed and slightly skewed scans at 0.92 to 0.98 of words right, but a clearly crooked page comes back out of order and an out-of-focus one is not read ([measurements](docs/EVALUATION.md#scanned-pages-ocr)).

## Future work

- **Local models through Ollama.** The code for an Ollama provider is in place, and Settings lists it as currently unavailable: it hasn't been evaluated yet, and will be measured and documented before it is offered.
- **Languages other than English.** This needs a multilingual embedding model, injection checks for each language, and every document indexed again.
- **A larger, independent evaluation set,** with real documents rather than ones written for testing.

## License

MIT, see [LICENSE](LICENSE). Bundled: Swagger UI (Apache 2.0) and the IBM Plex typeface (SIL Open Font License, [static/fonts/LICENSE.txt](static/fonts/LICENSE.txt)).
