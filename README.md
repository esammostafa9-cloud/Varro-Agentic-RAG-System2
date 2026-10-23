# Sentinel RAG

Local-first question answering over your own documents. Add PDFs, Word files, notes or web pages, ask questions in plain language, and get answers where every claim cites the passage it came from. Click a citation and the original page opens with that passage highlighted.

Built with FastAPI, LangChain, ChromaDB and local BGE embeddings. Answers come from GPT-OSS 120B on Groq, or from any model running on your own machine through Ollama.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshot-dark.png">
  <img alt="Sentinel answering a question with citations from two documents. The cited passage is highlighted on the PDF page in the viewer on the right." src="docs/screenshot.png">
</picture>

## Features

- **Answers you can check.** The model must cite numbered passages (`[1]`, `[2]`). Citations are clickable and open a source viewer that renders the PDF page and highlights the exact passage.
- **Hybrid search.** Every question runs a keyword search (BM25) and a semantic search (BGE embeddings) and merges the two rankings, so exact names and figures are found as reliably as paraphrases. The gain is measured, not assumed: see [Evaluation](#evaluation).
- **Streaming responses.** Answers appear word by word over Server-Sent Events, with a Stop button and a Try again button if anything fails.
- **Many formats.** PDF, Word (`.docx`), plain text, Markdown, and web pages added by link.
- **Workspaces.** Keep separate document collections (for example "Thesis" and "Networks course"). Questions only search the current workspace, and you can untick documents to narrow the search further.
- **Saved conversations.** Every chat is stored in SQLite with its sources, survives restarts, and can be searched, renamed, deleted or exported to Markdown. Follow-up questions use the last five exchanges.
- **Summaries and suggested questions.** Each new document gets a short summary and three questions specific to it. Any document can be previewed without asking a question.
- **Answer ratings.** Mark answers as good or poor; ratings are saved with the conversation.
- **Keyboard shortcuts.** For the common actions; press `?` in the app to see them.
- **Cloud or fully offline.** Switch between Groq and Ollama from the header. With Ollama, nothing leaves your computer: embeddings, the model and even the fonts are local.

## How it works

```mermaid
flowchart LR
    subgraph Ingest["Adding a document"]
        A[File or link] --> B[Validate bytes<br/>and size]
        B --> C[Extract text<br/>per page]
        C --> D[1,000-char chunks<br/>with page + offset]
        D --> E[BGE-small<br/>embeddings]
        E --> F[(Chroma)]
    end
    subgraph Ask["Asking a question"]
        Q[Question] --> R{Follow-up?}
        R -- yes --> S[Rewrite as a<br/>standalone question]
        R -- no --> K
        S --> K[Keyword search<br/>BM25]
        S --> D[Semantic search<br/>BGE]
        R -- no --> D
        F --> D
        F -.-> K
        K --> T[Fuse the rankings,<br/>keep the top 4]
        D --> T
        T --> U[LLM answers using<br/>only those passages]
        U --> V[Streamed answer<br/>with citations]
    end
```

- Original files stay in `data/uploads`, so the viewer can render pages. Text offsets stored with each chunk map straight to highlight rectangles on the page (pypdfium2).
- Keyword and semantic results are combined with reciprocal rank fusion: each passage scores `1 / (60 + rank)` in each list, so a passage both searches like rises to the top. The BM25 index is built from the workspace's chunks on first use and rebuilt whenever its documents change.
- The answer prompt numbers each passage, tells the model to cite them, and treats document text as untrusted data, so instructions hidden inside a document are ignored.
- Workspaces, documents, conversations and settings live in SQLite (`data/sentinel.db`); vectors live in Chroma (`data/chroma_db`).

## Quick start

Requires Python 3.11 or newer.

```bash
git clone https://github.com/esammostafa9-cloud/Varro-Agentic-RAG-System2.git
cd sentinel-rag
python -m venv .venv
```

Activate the environment (`.venv\Scripts\activate` on Windows, `source .venv/bin/activate` on macOS and Linux), then:

```bash
pip install -r requirements.txt
cp .env.example .env
```

Open `.env` and set `GROQ_API_KEY` (free at [console.groq.com](https://console.groq.com)), or set up Ollama as described below. Then start the app:

```bash
uvicorn app.main:app --reload
```

Open <http://localhost:8000>. The first start downloads the embedding model (about 130 MB).

> **Using OneDrive, Dropbox or iCloud?** Set `DATA_DIR` in `.env` to a folder outside the synced directory, and keep `.venv` outside it too, so the sync client doesn't fight over database files.

### Running fully offline with Ollama

1. Install [Ollama](https://ollama.com) and pull a model: `ollama pull llama3.1:8b`
2. Make sure Ollama is running, then pick **Ollama (this computer)** from the model menu in the header, or set `LLM_PROVIDER=ollama` in `.env`.

Embeddings always run locally, so in this mode no document text leaves your machine.

## Configuration

All settings are environment variables (or entries in `.env`).

| Variable | Default | Purpose |
|---|---|---|
| `GROQ_API_KEY` | none | Key for Groq. Required only when using Groq. |
| `LLM_PROVIDER` | `groq` | Starting provider: `groq` or `ollama`. Can be switched in the UI. |
| `LLM_MODEL` | `openai/gpt-oss-120b` | Groq model (`openai/gpt-oss-20b` is faster). Check [Groq's model list](https://console.groq.com/docs/models) if it changes. |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Where Ollama is running. |
| `OLLAMA_MODEL` | `llama3.1:8b` | Ollama model. |
| `EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | Local embedding model. |
| `DATA_DIR` | `./data` | Uploads, vector store and database. |
| `MAX_UPLOAD_SIZE_MB` | `20` | Largest accepted file. |
| `RETRIEVAL_K` | `4` | Passages retrieved per question. |
| `RETRIEVAL_MODE` | `hybrid` | `hybrid`, `dense` (semantic only) or `keyword` (BM25 only). |
| `HISTORY_TURNS` | `5` | Earlier exchanges used for follow-ups. |
| `CHUNK_SIZE` / `CHUNK_OVERLAP` | `1000` / `150` | Chunking, in characters. |
| `RATE_LIMIT_PER_MINUTE` | `30` | Questions per minute. |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1,[::1]` | Host names the server answers to. |
| `ALLOWED_ORIGINS` | `http://localhost:8000,...` | Extra web origins allowed to call the API. |

## API

Interactive docs are at `/api/docs` when `ENVIRONMENT=development`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | Status and active model |
| GET, PUT | `/api/models`, `/api/models/active` | List providers, switch provider |
| GET, POST | `/api/workspaces` | List or create workspaces |
| PATCH, DELETE | `/api/workspaces/{id}` | Rename or delete a workspace |
| GET, POST | `/api/workspaces/{id}/documents` | List documents, upload a file |
| POST | `/api/workspaces/{id}/documents/url` | Add a web page |
| DELETE | `/api/documents/{id}` | Remove a document |
| GET | `/api/documents/{id}/file` | Download the original file |
| GET | `/api/documents/{id}/pages/{n}/image` | A rendered PDF page |
| GET | `/api/documents/{id}/chunks/{i}` | A passage and its highlight boxes |
| POST | `/api/documents/{id}/summary` | Regenerate a summary |
| GET, POST | `/api/workspaces/{id}/conversations` | List or start conversations |
| PATCH, DELETE | `/api/conversations/{id}` | Rename or delete |
| GET | `/api/conversations/{id}/messages` | Saved messages with sources |
| POST | `/api/conversations/{id}/messages` | Ask a question (Server-Sent Events) |
| GET | `/api/conversations/{id}/export` | Download as Markdown |
| PUT | `/api/messages/{id}/feedback` | Rate an answer: `{"rating": "up"}`, `"down"` or `null` |

The chat endpoint streams `sources`, then `token` events, then `done` (or `error`). Every error response has the shape `{"detail": "..."}`.

## Evaluation

`eval/` holds 21 questions about the two fictional sample documents in `samples/`: single facts, follow-ups that only make sense after the previous question, questions that need both documents, details buried mid-page, questions the documents can't answer, and one asked with the relevant document unticked.

```bash
python -m eval.run_eval              # retrieval only: runs locally, no API calls
python -m eval.run_eval --answers    # also asks the configured model every question
```

| Retrieval mode | Recall, top 2 | Recall, top 4 |
|---|---|---|
| Semantic (BGE embeddings) | 0.88 | 0.97 |
| Keyword (BM25) | 0.94 | 0.97 |
| **Hybrid (default)** | **0.97** | **1.00** |

With hybrid retrieval and GPT-OSS 120B, all 17 answerable questions got the right facts and cited every page they needed, and all 4 unanswerable questions were refused. The median time was 4.8 s per question. Facts are matched as whole words, so "16" doesn't match "2016", and a refusal only counts if it is the entire answer. Full tables are in [eval/results.md](eval/results.md).

How far to trust these numbers:

- There are only 8 passages, so the top 4 is half the corpus. This is a regression check, not a benchmark.
- The questions were written alongside the system. One fact check was widened after a run: "mandatory" now also accepts "must wear", "required" or "compulsory", because the model's wording was correct. The saved answers were re-scored, not regenerated.
- Running it found a real bug. GPT-OSS sometimes writes citations as `【1】`, which the app didn't recognise. The server and the browser both handle that form now.

## Keyboard shortcuts

| Keys | Action |
|---|---|
| `/` | Focus the question box |
| `Enter` / `Shift+Enter` | Send / new line |
| `Alt+N` | New conversation |
| `Ctrl+K` (`Cmd+K` on macOS) | Search conversations |
| `Esc` | Close the source viewer or a menu |
| `?` | Show all shortcuts |

## Security

- Secrets are read from the environment only, held as `SecretStr`, and never logged or returned. `.env` and everything under `data/` are gitignored.
- Uploads are checked by their bytes, not their names: PDF magic bytes, a real Word package (with zip-bomb limits), and UTF-8 text. Oversized requests are refused before they are read.
- Files are stored under random IDs, so user-supplied names never touch the file system. Originals are only ever served as downloads, never rendered on the app's own origin.
- Web pages are fetched only from public addresses. Private, loopback and cloud-metadata addresses are refused at every redirect hop, and the app connects to the exact address it checked, so a second DNS answer can't redirect it inside your network. Size, time and redirect limits apply.
- PDF page images are capped at 16 megapixels, so a hostile page size can't exhaust memory.
- Other websites open in your browser can't use the app: it only answers to localhost host names (blocking DNS rebinding), and it refuses state-changing requests sent from another origin (blocking cross-site uploads and deletes).
- Strict Content-Security-Policy: scripts, styles and fonts load only from the app itself (no third-party hosts, no `'unsafe-inline'`), plus `object-src 'none'`, `X-Frame-Options: DENY`, `nosniff` and related headers on every response, including errors. Model output is rendered without `innerHTML`, and exported Markdown escapes HTML.
- Errors shown to users are generic. Logs record error types and code locations, never document text, questions or request URLs.
- Every dependency is pinned. `pip-audit` reports four advisories, all in ChromaDB's HTTP server and access-control code, with no fixed release yet. This app embeds Chroma inside its own process and never starts that server.

## Development

```bash
pip install -r requirements-dev.txt
pytest --cov
ruff check . && ruff format --check .
node --test tests/js/markdown.test.mjs tests/js/background.test.mjs
```

Tests use a temporary data folder, fake embeddings and a scripted chat model, so they need no network access and no API key.

```
app/
  main.py           App factory, middleware, error handling
  config.py         Settings (environment variables)
  db.py             SQLite schema and connections
  security.py       Upload, URL and input validation
  rag/              Ingestion, PDF rendering, vector store, BM25 index, hybrid retrieval,
                    prompts, LLM providers, web fetching
  services/         Workspaces, documents, conversations, chat, summaries
  routes/           Thin HTTP layer
static/             Vanilla HTML, CSS and ES modules (no build step)
eval/               Evaluation dataset, metrics and runner
samples/            Fictional sample documents used by the evaluation
tests/              pytest suite; tests/js/ has the browser-module tests
```

## Limitations

- Scanned PDFs without a text layer are rejected; OCR is not supported yet.
- There is no reranker yet, and no relevance cut-off: deciding that the passages don't answer a question is left to the model, which has only been evaluated with GPT-OSS 120B.
- Built for a single user on their own machine. There are no accounts, so don't expose it to the internet as is.

## License

MIT. See [LICENSE](LICENSE).

The IBM Plex fonts in `static/fonts/` are by IBM, from the official `@ibm/plex-sans` and `@ibm/plex-mono` npm releases, and are licensed under the SIL Open Font License 1.1 ([static/fonts/LICENSE.txt](static/fonts/LICENSE.txt)).
