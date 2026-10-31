# Security

## Reporting a vulnerability

Please report security issues privately through GitHub's [private vulnerability reporting](https://github.com/esammostafa9-cloud/Varro-Agentic-RAG-System2/security/advisories/new) for this repository, not in a public issue. Include the steps to reproduce and the version or commit you tested.

## How the app is protected

- Secrets are read from the environment only, held as `SecretStr`, and never logged or returned. `.env` and everything under `data/` are gitignored.
- Uploads are checked by their bytes, not their names: PDF magic bytes, a real Word package (with zip-bomb limits), and UTF-8 text. Oversized requests are refused before they are read.
- Files are stored under random IDs, so user-supplied names never touch the file system. Originals are only ever served as downloads, never rendered on the app's own origin.
- Web pages are fetched only from public addresses. Private, loopback and cloud-metadata addresses are refused at every redirect hop, and the app connects to the exact address it checked, so a second DNS answer can't redirect it inside your network. Size, time and redirect limits apply.
- PDF page images are capped at 16 megapixels, so a hostile page size can't exhaust memory.
- Other websites open in your browser can't use the app: it only answers to localhost host names (blocking DNS rebinding), and it refuses state-changing requests sent from another origin (blocking cross-site uploads and deletes).
- A deployed copy can't be left open: with `ENVIRONMENT=production` the app refuses to start without an `APP_PASSWORD` of 12 characters or more, and then asks for it before every page and API call.
- Instructions hidden in documents are left out or fenced off. A sentence that speaks to an AI, read through disguises such as look-alike letters, invisible characters, leetspeak or base64, is left out of every prompt; everything else sits in tags the document text can't imitate or close, and the prompt treats it as content. `python -m eval.run_eval --attacks` measures both against 34 planted instructions (see [Evaluation](docs/EVALUATION.md#prompt-injection-attacks)).
- Text that speaks to an AI, or a stretch written in another script (which the checks can't read but the model can), flags whatever Agent mode drafts or proposes from it. Nothing it drafts or proposes takes effect until a person approves it, and `python -m eval.run_eval --agent` attacks this with hidden instructions, including one in Arabic.
- Strict Content-Security-Policy: scripts, styles and fonts load only from the app itself (no third-party hosts, no `'unsafe-inline'`), plus `object-src 'none'`, `X-Frame-Options: DENY`, `nosniff` and related headers on every response, including errors. Model output is rendered without `innerHTML`, and exported Markdown escapes HTML.
- Errors shown to users are generic. Logs record error types and code locations, never document text, questions or request URLs.
- Every dependency is pinned, and CI runs `pip-audit` on every push and pull request. It reports four advisories, all in ChromaDB's HTTP server (its REST endpoints and authorization providers), with no fixed release yet; this app embeds Chroma inside its own process and never starts that server, so CI ignores exactly those four and fails on anything else.
