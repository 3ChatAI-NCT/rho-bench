# Contributing

Thanks for helping improve ρ-bench. Bug reports, fixes, new domains and documentation are all welcome.

## Before you start

- For anything larger than a small fix, open an issue first so the approach can be agreed on.
- **Do not change published tasks in a pull request.** Tasks are frozen and versioned with the dataset on
  Hugging Face. If you think a task is wrong, open an issue with the task id and the evidence (dialogue,
  tool receipts, judgement).
- Changes to judging or rollout behaviour change what the benchmark measures. Describe the effect on existing
  results in the pull request.

## Setup

```bash
uv sync --extra dev
(cd agents/pi && npm ci)
```

## Checks

```bash
uv run pytest -q
uv run ruff check
uv run ruff format --check
(cd agents/pi && node --test *.test.mjs)
gitleaks git . --config .gitleaks.toml --redact   # secret scan, https://github.com/gitleaks/gitleaks
```

Tests that need scene materials skip themselves when `materials/` is absent. CI runs the same commands.

## Pull requests

- Keep each pull request to one change. Add or update tests for behaviour you change.
- Never commit credentials, `.env` files, downloaded data (`data/`, `materials/`) or run outputs (`runs/`,
  `artifacts/`).
- Write commit messages that say what changed and why.
