# Contributing

Thanks for your interest in Varro RAG. Bug reports, wrong-answer reports, ideas, documentation fixes and pull requests are all welcome. By taking part you agree to the [code of conduct](CODE_OF_CONDUCT.md).

## Ways to help

- **Report a bug** or **a wrong answer** with the [issue forms](https://github.com/esammostafa9-cloud/Varro-Agentic-RAG-System2/issues/new/choose). Wrong-answer reports become evaluation questions.
- **Ask or suggest** in [Discussions](https://github.com/esammostafa9-cloud/Varro-Agentic-RAG-System2/discussions): Q&A for questions, Ideas for anything you'd like to talk through.
- **Pick something up:** issues labelled `good first issue` are small and self-contained; `help wanted` marks bigger ones. [Future work](README.md#future-work) in the README lists what is planned.
- **Security issues** go through a private report, never an issue: see [SECURITY.md](SECURITY.md).

For a larger change, open an issue first to agree on the approach, so your time isn't wasted. [docs/DECISIONS.md](docs/DECISIONS.md) explains the reasoning behind the current design.

## Setting up

With Docker:

```bash
docker compose up --build         # then open http://localhost:8000
```

Or with Python 3.11:

```bash
python -m venv .venv
source .venv/bin/activate         # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env              # Windows: copy .env.example .env; then add GROQ_API_KEY
python -m app.demo                # a ready-made team workspace to try changes against
```

## Checks

CI runs these on every pull request, so please run them first:

```bash
ruff check . && ruff format --check .
pytest --cov
node --test tests/js/markdown.test.mjs tests/js/background.test.mjs tests/js/tasks.test.mjs tests/js/pages.test.mjs
```

The tests use a temporary data folder, fake embeddings and a scripted chat model, so they need no network and no API key. To measure retrieval or answer quality, see [docs/EVALUATION.md](docs/EVALUATION.md); a change to prompts, search or reranking should say which evaluation it ran.

## Conventions

- **No secrets in code.** Settings come from environment variables through `app/config.py`, and secrets are `SecretStr`.
- **Never log document text or questions.** Log error types and ids only.
- **Model output is untrusted.** Render it with DOM nodes (`static/js/markdown.js`), never `innerHTML`.
- **Keep the security middleware as it is** (`app/main.py`: headers, CSP, trusted hosts, same-origin writes). The CSP allows no third-party hosts, so vendor any asset into `static/`.
- **Pin every dependency** in `requirements.txt`. LangChain packages are upgraded together, as a set.
- **No emojis** in code, docs or the interface.
- **Match the code around you.** Small, focused pull requests with tests are the easiest to review.

## Pull requests

1. Fork the repository and create a branch from `main` named for the change, for example `fix/upload-size-message` or `feat/graph-search`.
2. Write commit messages that say what changed and why, in plain sentences.
3. Fill in the pull-request template: what and why, how you checked it, and the checklist.
4. Add a line under "Unreleased" in [CHANGELOG.md](CHANGELOG.md) for anything a user would notice.

`main` only changes through pull requests that pass CI, and they are merged with a merge commit. The maintainer is asked for a review automatically. Contributions are released under the project's [MIT licence](LICENSE).

## Releasing (maintainer)

A release is a pull request to `main` that passes CI and is merged with a merge commit, then an annotated tag `vX.Y.Z` on that merge and a GitHub release whose notes come from [CHANGELOG.md](CHANGELOG.md). Release tags can't be moved or deleted.

The embedding and reranking models are pinned to the exact versions evaluated (`MODEL_REVISIONS` in `app/rag/embeddings.py`), so changing either means running the evaluations again. Python packages are pinned by hand and upgraded as a tested set; Dependabot proposes updates for the GitHub Actions and the Docker base image monthly.

## Diagrams

`docs/architecture.png` is rendered from `docs/architecture.html`: open it in a browser at 1640×960 and capture it at 2× scale.
