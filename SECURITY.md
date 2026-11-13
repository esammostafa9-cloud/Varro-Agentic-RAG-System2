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
- Every dependency is pinned, and CI runs `pip-audit` on every push and pull request. It reports four advisories, all in ChromaDB's HTTP server (its REST endpoints and authorization providers), with no fixed release yet; this app embeds Chroma inside its own process and never starts that server, so CI ignores exactly those four and fails on anything else.
- CI also scans the whole git history for secrets with gitleaks (a pinned release, checked against its published hash) on every push and pull request, and changes reach `main` only through pull requests that pass it.
- The two local models are pinned to the exact versions evaluated and stored as safetensors (numbers only, no code), so a change on the Hugging Face Hub can't alter a new install. The Docker image runs as a non-root user, sends no `server` header, and its base image is kept current by Dependabot.
- The latest security review, of the repository, a running copy and the Docker image, is summarised in [docs/ROADMAP.md](docs/ROADMAP.md#last-security-review).
