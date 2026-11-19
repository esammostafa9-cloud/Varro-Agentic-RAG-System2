# Running Varro on a server

Varro RAG is built to run on your own computer (see the [README](README.md#quick-start)). If you run it on a server so colleagues can reach it, this page lists what must be in place. You are responsible for that server: its updates, its HTTPS certificate and who can reach it.

## Required settings

- **An outer password.** Set `ENVIRONMENT=production`. The app then refuses to start unless `APP_PASSWORD` is set (12 characters or more), and the browser asks for it before showing anything.
- **Personal accounts.** Set `TEAM_MODE=true` so everyone signs in as themselves, with a role in each workspace (viewer, member or manager) and private conversations. The first start prints a one-time setup code for the first admin. Without team mode, everyone who knows `APP_PASSWORD` is the admin and sees every document.
- **Your address.** Add the server's host name to `ALLOWED_HOSTS` and its full origin (for example `https://varro.example.com`) to `ALLOWED_ORIGINS`.
- **HTTPS.** Serve it only over HTTPS, through a reverse proxy such as nginx or Caddy.
- **A persistent disk** for `DATA_DIR` (with Docker, the `varro-data` volume), and a `SECRET_KEY` so saved API keys stay readable after a restore on another machine.

All settings are described in [docs/CONFIGURATION.md](docs/CONFIGURATION.md).

## Behind a reverse proxy

Start uvicorn with `--proxy-headers --forwarded-allow-ips <the proxy's address or network>`, so sign-in limits count each visitor instead of the proxy. Never use `*`: a visitor could then write any address into `X-Forwarded-For`.

## Memory

The default reranker (`BAAI/bge-reranker-base`) needs about 1.1 GB of memory on top of the app. On a small server, use `RERANK_MODEL=cross-encoder/ms-marco-MiniLM-L6-v2` (about 90 MB, ranks somewhat worse; see [docs/EVALUATION.md](docs/EVALUATION.md)) or `RERANK=false`.

## Tell your users

- **Privacy.** With Groq, the passages a question retrieves and the question itself are sent to Groq. Embeddings, search and storage stay on the server. Each person can download their own data from Settings; an admin can export a person's data and erase a deactivated account.
- **English only.** Documents mostly in another language are refused with a reason, and so are questions written mostly in another script.

## Back up

Schedule `python -m app.backup create --out <a folder off this disk> --keep 14` nightly. It is safe while the app runs; restoring is described in [docs/OPERATIONS.md](docs/OPERATIONS.md#backups).
