## What and why

<!-- What this changes, and the problem it solves. Link an issue if there is one. -->

## How it was checked

<!-- Tests added or run, and anything checked by hand (for UI changes, a screenshot). -->

## Checklist

- [ ] `ruff check .` and `ruff format --check .` pass
- [ ] `pytest` passes, with tests for new behaviour
- [ ] The Node tests pass (`node --test tests/js/*.test.mjs`) if the frontend changed
- [ ] No secrets, keys or private document text in code, tests, logs or this description
- [ ] New dependencies are pinned in `requirements.txt`
- [ ] Docs updated if behaviour or configuration changed
