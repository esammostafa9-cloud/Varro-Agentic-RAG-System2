# Running and maintaining Varro RAG

## Local models with Ollama (experimental)

Not yet evaluated, and listed as future work in the README: answers and Agent mode have only been measured with GPT-OSS 120B on Groq. To try it anyway:

1. Install [Ollama](https://ollama.com) and pull a model: `ollama pull llama3.1:8b`
2. Make sure Ollama is running, then pick **Ollama (this computer)** from the model menu in the header, or set `LLM_PROVIDER=ollama` in `.env`.

Embeddings always run locally, so in this mode no document text leaves your machine.


## Backups

```bash
python -m app.backup create --out D:/varro-backups --keep 14   # safe while the app runs
python -m app.backup verify D:/varro-backups/varro-backup-20261031-020000.zip
python -m app.backup restore D:/varro-backups/varro-backup-20261031-020000.zip --replace
```

- **A backup is one zip:** a consistent snapshot of the database (SQLite's online backup, taken while the app keeps writing), the original files it refers to, and a manifest with each file's SHA-256. `verify` checks every checksum and the database's integrity, and refuses a zip holding anything the app never writes.
- **The search index isn't in it.** It is built from the originals, so restore rebuilds it (on the GPU when there is one) without calling a model: summaries, conversations and tasks come back as they were. Backups stay small (12 sample PDFs: 0.1 MB) and survive vector-store upgrades.
- **Restore** needs the app stopped, and never deletes anything: `--replace` moves the current data folder aside. Everyone signs in again afterwards. Documents still being read when the backup was taken are read when the app next starts.
- **API keys pasted in Settings** are encrypted with `DATA_DIR/secret.key`, which is left out on purpose, so a stolen backup doesn't carry the key. Restoring with `--replace` on the same machine keeps it; on another machine set the same `SECRET_KEY` on both, or enter the keys again.
- **Keep backups off the machine**, as carefully as the data folder: they hold every document, conversation and account (with password hashes). Schedule one nightly, for example with Task Scheduler on Windows or `cron` (`0 2 * * * cd /app && python -m app.backup create --out /backups --keep 14`).
- **Measured:** three backups taken while 300 documents were being added and read all verified. Restoring the first, taken mid-reading, rebuilt the 271 read documents, and the 29 still unread were read at startup, so all 300 were searchable.


## Keyboard

`Enter` sends a question and `Shift+Enter` starts a new line; `Esc` closes the source viewer or a menu. `/` jumps to the question box, `Alt+N` starts a new conversation and `Ctrl+K` (`Cmd+K` on macOS) searches conversations.


## Development

```bash
pip install -r requirements-dev.txt
pytest --cov
ruff check . && ruff format --check .
node --test tests/js/markdown.test.mjs tests/js/background.test.mjs tests/js/tasks.test.mjs tests/js/pages.test.mjs
```

Tests use a temporary data folder, fake embeddings and a scripted chat model, so they need no network access and no API key.

```
app/
  main.py           App factory, middleware, error handling
  config.py         Settings (environment variables)
  db.py             SQLite schema and connections
  security.py       Upload, URL and input validation
  rag/              Ingestion, PDF rendering, OCR, vector store, BM25 index, hybrid retrieval,
                    reranking, prompts, LLM providers, web fetching
  services/         Workspaces, documents, conversations, chat, summaries, tasks
  routes/           Thin HTTP layer
static/             Vanilla HTML, CSS and ES modules (no build step)
eval/               Evaluation dataset, metrics, runner and reranker comparison
samples/            Fictional sample documents used by the evaluation, and their generator
tests/              pytest suite; tests/js/ has the browser-module tests
```
