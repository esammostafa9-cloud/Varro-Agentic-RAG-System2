# Contributing

Thanks for your interest in Varro RAG. Bug reports, ideas and pull requests are welcome.

## Before you start

- **Security issues** go through a private report, not an issue: see [SECURITY.md](SECURITY.md).
- **Larger changes:** open an issue first to agree on the approach, so your time isn't wasted.
- Read [docs/DECISIONS.md](docs/DECISIONS.md) for the reasoning behind the current design.

## Setting up

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows; source .venv/bin/activate elsewhere
pip install -r requirements-dev.txt
cp .env.example .env              # add GROQ_API_KEY, or use Ollama
python -m app.demo                # a ready-made workspace to try changes against
```

## Checks

CI runs these on every pull request; please run them first:

```bash
ruff check . && ruff format --check .
pytest --cov
node --test tests/js/markdown.test.mjs tests/js/background.test.mjs tests/js/tasks.test.mjs tests/js/pages.test.mjs
```

Tests use a temporary data folder, fake embeddings and a scripted chat model, so they need no network and no API key. To measure retrieval or answer quality, see [docs/EVALUATION.md](docs/EVALUATION.md).

## Conventions

- **No secrets in code.** Settings come from environment variables through `app/config.py`, and secrets are `SecretStr`.
- **Never log document text or questions.** Log error types and ids only.
- **Model output is untrusted.** Render it with DOM nodes (`static/js/markdown.js`), never `innerHTML`.
- **Keep the security middleware as it is** (`app/main.py`: headers, CSP, trusted hosts, same-origin writes). The CSP allows no third-party hosts, so vendor any asset into `static/`.
- **Pin every dependency** in `requirements.txt`. LangChain packages are upgraded together, as a set.
- **Match the code around you.** Small, focused pull requests with tests are the easiest to review.

## Pull requests

Describe what changed and why, and how you checked it; the template lists the rest. Pull requests are merged with a merge commit once CI passes.

## Diagrams

`docs/architecture.png` is rendered from `docs/architecture.html`: open it in a browser at 1640×960 and capture it at 2× scale.
