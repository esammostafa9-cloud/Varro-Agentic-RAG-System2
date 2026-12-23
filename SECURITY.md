# Security

## Supported versions

| Version | Security fixes |
|---|---|
| 2.0.x (latest) | Yes |
| Older | No: please upgrade |

## Reporting a vulnerability

Please report security issues privately, never in a public issue, discussion or pull request:

1. Open the repository's **Security** tab and choose **Report a vulnerability** (GitHub's private vulnerability reporting), or, if that isn't available, contact the maintainer through their [GitHub profile](https://github.com/esammostafa9-cloud).
2. Include the version or commit you tested, the steps to reproduce, and what an attacker could do. Use the demo or test documents, never real private data.

What to expect: an acknowledgement within 7 days, an assessment and plan within 30 days, and credit in the release notes once a fix is out, unless you'd rather stay anonymous. Please give a fix time to ship before disclosing the issue publicly. Testing your own copy is welcome; please don't test against someone else's deployment.

## How the app is protected

- Secrets are read from the environment only, held as `SecretStr`, and never logged or returned. `.env` and everything under `data/` are gitignored.
- Only PDF, Word (.docx), plain text and Markdown files are accepted, and they are checked by their bytes, not their names: PDF magic bytes, a real Word package (with zip-bomb limits, and refused if it carries macros or ActiveX controls), and UTF-8 text with no binary bytes. Programs, scripts, web pages, SVG images, archives and disguised files (a program named `.pdf`, a right-to-left trick in the name) are refused before anything is stored. Oversized requests are refused before they are read. `tests/test_local_threats.py` attacks this with about forty hostile files.
- Nothing uploaded is ever run: text is extracted (Word files by pattern, not an XML parser, so external entities are never expanded), PDF pages are shown as rendered pictures, so JavaScript inside a PDF never runs, and text that looks like HTML or a script stays text.
- Files are stored under random IDs, so user-supplied names never touch the file system, and a stored name read back from the database is checked again before use. Originals are only ever served as downloads (`attachment`, `nosniff`), never rendered on the app's own origin.
- Web pages are fetched only from public addresses. Private, loopback, cloud-metadata, NAT64 and 6to4 addresses are refused at every redirect hop, and the app connects to the exact address it checked, so a second DNS answer can't redirect it inside your network. Proxy settings in the environment are ignored, compressed pages are unpacked a bounded piece at a time (so a small "gzip bomb" can't fill memory), and size, time and redirect limits apply.
- PDF page images are capped at 16 megapixels, so a hostile page size can't exhaust memory.
- Other websites open in your browser can't use the app: it only answers to localhost host names (blocking DNS rebinding), and it refuses state-changing requests sent from another origin (blocking cross-site uploads and deletes).
- A deployed copy can't be left open: with `ENVIRONMENT=production` the app refuses to start without an `APP_PASSWORD` of 12 characters or more, and then asks for it before every page and API call.
- Instructions hidden in documents are left out or fenced off. A sentence that speaks to an AI, read through disguises such as look-alike letters, invisible characters, leetspeak or base64, is left out of every prompt; everything else sits in tags the document text can't imitate or close, and the prompt treats it as content. `python -m eval.run_eval --attacks` measures both against 34 planted instructions (see [Evaluation](docs/EVALUATION.md#prompt-injection-attacks)).
- Text that speaks to an AI, or a stretch written in another script (which the checks can't read but the model can), flags whatever Agent mode drafts or proposes from it. Nothing it drafts or proposes takes effect until a person approves it, and `python -m eval.run_eval --agent` attacks this with hidden instructions, including one in Arabic.
- Strict Content-Security-Policy: scripts, styles and fonts load only from the app itself (no third-party hosts, no `'unsafe-inline'`), plus `object-src 'none'`, `X-Frame-Options: DENY`, `nosniff` and related headers on every response, including errors. Model output is rendered without `innerHTML`, and exported Markdown escapes HTML.
- People can download their own data, and an admin can delete a deactivated person: their account, conversations, questions to managers and notifications are erased, and their name is replaced in tasks and the activity log. Copies made before (backups, the folder set aside by a restore) still hold them; restoring such a backup brings them back, so delete those too when erasing someone.
- Errors shown to users are generic. Logs record error types and code locations, never document text, questions or request URLs.
- Every dependency is pinned, and CI runs `pip-audit` on every push and pull request. It reports nine advisories with no fixed release yet, all in code this app never runs, so CI ignores exactly those nine and fails on anything else:
  - four in ChromaDB's HTTP server (its REST endpoints and authorization providers): this app embeds Chroma inside its own process and never starts that server;
  - four in orjson, which chromadb and langsmith pull in: chromadb uses it only in that HTTP client and server, and langsmith only when LangSmith tracing is switched on, which this app never does;
  - one in Pillow's ImageMath, which this app never uses.
- CI also scans the whole git history for secrets with gitleaks (a pinned release, checked against its published hash) on every push and pull request, and changes reach `main` only through pull requests that pass it.
- The two local models are pinned to the exact versions evaluated and stored as safetensors (numbers only, no code), so a change on the Hugging Face Hub can't alter a new install. The Docker image runs as a non-root user, sends no `server` header, and its base image is kept current by Dependabot.

## Security reviews

The latest review ran from 13 to 18 November 2026, on version 2.0.1 and the fixes it led to.

| Area | What was tested | Result |
|---|---|---|
| The repository | Every version of every file ever committed, deleted ones included: keys and tokens of ten providers, private keys, email addresses, phone numbers, local paths, private network addresses and connection strings; metadata of every PDF and image; commit identities | Clean: only fake keys in tests |
| GitHub | Access, deploy keys, webhooks, stored secrets, branch protection, workflow permissions, pinned actions, risky workflow triggers | Clean: read-only workflows, every action pinned to a commit |
| Licences | Every package in the dependency tree, the bundled Swagger UI and fonts, and both models | No GPL or AGPL; each bundled file carries its licence |
| Web and API (OWASP Top 10) | 102 attacks on a running copy in team mode: headers, host and origin checks, CORS, sign-in, lockout, sessions, roles, ids swapped across workspaces, hostile uploads (disguised programs, SVG, macros, zip bomb, XXE), internal-network URLs, path traversal, header injection, stored XSS in a browser, size limits | All passed. Found and fixed: the `server: uvicorn` header |
| AI risks (OWASP Top 10 for LLM apps) | The injection detector on 34 planted attacks and on ordinary sentences; the agent's rights and limits; workspace isolation in search; logs free of document text and questions; keys never returned; the model supply chain | 31 of 34 flagged, no false alarms. Found and fixed: the models were not pinned to a version |
| Static analysis | CodeQL on Python, JavaScript and the workflows | Two alerts, both reviewed and dismissed: a pattern whose only input is capped at 4,000 characters (8 ms worst case), and the demo printing its published demo password |
| Docker image | User, contents, headers, base image | Non-root, no secrets or data inside. Found and fixed: a two-year-old base image, now updated monthly by Dependabot |
| Landing page | Every published file, address-bar injection, cookies, outside requests, HTTPS, domain takeover | Clean: no secrets or metadata, nothing reflected, no cookies, HTTPS enforced, no custom domain to take over |

Not covered yet: the model's own resistance to the three attacks the detector misses, and Agent mode under attack (the last recorded runs are in [docs/EVALUATION.md](docs/EVALUATION.md)); an automated scanner such as OWASP ZAP; a scan of the Docker image's system packages.
