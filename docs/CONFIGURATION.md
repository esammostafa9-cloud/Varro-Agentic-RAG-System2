# Configuration

All settings are environment variables (or entries in `.env`). The search settings (mode, passages, reranking, planning, searching again, turns remembered, temperature and summaries) can also be changed in Settings while the app runs; those changes are stored in the database and win over `.env` until reset.

| Variable | Default | Purpose |
|---|---|---|
| `GROQ_API_KEY` | none | Key for Groq. Can be pasted in Settings instead. |
| `LLM_PROVIDER` | `groq` | The answering provider. `groq` is the one available; `ollama` is planned and currently answers with Groq. |
| `SECRET_KEY` | none | Encrypts API keys saved in Settings (32 characters or more). Without it a key file is created in `DATA_DIR`: keep `DATA_DIR` private, out of synced folders, and back the key up with it. |
| `ALLOWED_MODEL_HOSTS` | none | In production, host names on the server's own network that a model address typed in Settings may use (an Ollama on the same machine, say). Addresses set in `.env` are always allowed. |
| `LLM_MODEL` | `openai/gpt-oss-120b` | Groq model (`openai/gpt-oss-20b` is faster). Check [Groq's model list](https://console.groq.com/docs/models) if it changes. |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Where Ollama runs. Planned: not used yet. |
| `OLLAMA_MODEL` | `llama3.1:8b` | Ollama model. Planned: not used yet. |
| `EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | Local embedding model. |
| `DEVICE` | `auto` | Where the embedding and reranking models run: `auto` (an NVIDIA GPU when PyTorch was installed with CUDA, otherwise the CPU), `cuda` or `cpu`. |
| `DATA_DIR` | `./data` | Uploads, vector store and database. |
| `MAX_UPLOAD_SIZE_MB` | `20` | Largest accepted file. |
| `RETRIEVAL_K` | `4` | Passages retrieved per question. |
| `RETRIEVAL_MODE` | `hybrid` | `hybrid`, `dense` (semantic only) or `keyword` (BM25 only). |
| `QUERY_PLANNING` | `true` | Split multi-part questions into separate searches. |
| `RERANK` | `true` | Re-order candidates with the cross-encoder. |
| `RERANK_MODEL` | `BAAI/bge-reranker-base` | The cross-encoder (about 1.1 GB). `cross-encoder/ms-marco-MiniLM-L6-v2` (about 90 MB) is faster but ranked worse here. |
| `RESEARCH` | `true` | Search once more when an answer refuses or names a missing part. |
| `OCR_ENABLED` | `true` | Read scanned PDF pages with OCR, if `requirements-ocr.txt` is installed. |
| `MAX_OCR_PAGES` | `50` | Most scanned pages read per document. |
| `HISTORY_TURNS` | `5` | Earlier exchanges used for follow-ups. |
| `AUTO_SUMMARIES` | `true` | Summarize each new document (one model call each). |
| `CHUNK_SIZE` / `CHUNK_OVERLAP` | `1000` / `150` | Chunking, in characters. |
| `MAX_CHUNKS_PER_DOCUMENT` | `3000` | A document that would split into more passages than this is refused, with a suggestion to split it. |
| `LLM_TEMPERATURE` | `0.2` | Randomness of answers (0 to 1). Task drafting and other structured replies always use 0. |
| `LLM_MAX_TOKENS` | `1024` | Most tokens a reply may use. Plain answers, task drafting and Agent mode each get at least their own floor (2,048, 3,072 and 4,096), since GPT-OSS reasons before it answers. |
| `PEOPLE_CHOOSE_MODELS` | `true` | Let each person pick the provider that answers them. Off, everyone uses the admin's default. |
| `RATE_LIMIT_PER_MINUTE` | `30` | Questions per minute. |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1,[::1]` | Host names the server answers to. |
| `ALLOWED_ORIGINS` | `http://localhost:8000,...` | Extra web origins allowed to call the API. |
| `ENVIRONMENT` | `development` | `production` turns off the API docs and requires `APP_PASSWORD`. |
| `TEAM_MODE` | `false` | Accounts and sign-in for several people. Off, the app is used by one person (or everyone who knows `APP_PASSWORD`) as its admin. Turning it on later shows a setup screen that asks for a one-time code printed in the server's console; the first account becomes the admin and keeps the existing conversations. Passwords an admin sets (first passwords, resets) must be changed at the next sign-in. |
| `APP_PASSWORD` | none | Password for every page and API call (the browser asks for it). Required in production, 12 characters or more. |
