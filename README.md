# Sentinel RAG

A secure, production-grade Retrieval-Augmented Generation Q&A system for PDF documents. Built with FastAPI, LangChain, ChromaDB, and Groq's Llama 3.3 70B.

![Status](https://img.shields.io/badge/status-production-green)
![Python](https://img.shields.io/badge/python-3.11-blue)
![License](https://img.shields.io/badge/license-MIT-blue)

---

## Features

- **Multi-document knowledge base** — upload multiple PDFs, ask questions across all of them
- **Conversational memory** — follow-up questions retain context (last 5 turns)
- **Source attribution** — every answer cites the document and page it came from
- **Local embeddings** — `BAAI/bge-small-en-v1.5` runs on CPU; no embedding API needed
- **Groq LLM** — `llama-3.3-70b-versatile`, ~300 tokens/sec inference
- **Persistent vector store** — ChromaDB with disk persistence
- **Production-grade security** — rate limiting, file validation, sanitization, CSP, security headers
- **Custom UI** — distinctive editorial dark theme, mobile responsive

## Security

- All API keys in environment variables, never in code. `.env` is gitignored.
- Every request body validated by Pydantic. Length-bound queries, format-bound session IDs.
- File uploads: 20MB max, MIME type check, magic-byte verification, UUID-based storage names, auto-deleted after embedding.
- Rate limiting via `slowapi`: 30 req/min on chat, 10 req/min on uploads.
- Security headers: CSP, HSTS, X-Frame-Options DENY, X-Content-Type-Options nosniff, Referrer-Policy, Permissions-Policy.
- CORS locked to specific origins in production.
- Generic 500 messages to users; full tracebacks only in server logs. No content or queries logged.
- HTTPS enforced automatically by Render.

## Tech Stack

| Layer | Technology |
|---|---|
| LLM | Llama 3.3 70B Versatile via Groq |
| Embeddings | BAAI/bge-small-en-v1.5 (local) |
| Vector store | ChromaDB (persistent) |
| Backend | FastAPI + uvicorn |
| RAG framework | LangChain |
| Frontend | Vanilla HTML/CSS/JS, no build step |
| Hosting | Render.com (free tier) |

## Local development

```bash
git clone https://github.com/YOUR_USERNAME/sentinel-rag.git
cd sentinel-rag

python3.11 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

pip install -r requirements.txt

cp .env.example .env
# Edit .env and paste your Groq API key

uvicorn app.main:app --reload
# Visit http://localhost:8000
```

## Deployment

See `DEPLOY.md`.

## API endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | Health check |
| POST | `/api/upload` | Upload a PDF |
| GET | `/api/documents` | List indexed documents |
| DELETE | `/api/documents/{id}` | Remove a document |
| POST | `/api/chat` | Ask a question |
| POST | `/api/chat/reset` | Reset conversation memory |

Interactive docs at `/api/docs` (development only).

## License

MIT
