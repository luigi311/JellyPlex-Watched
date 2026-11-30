# Contributing to JellyPlex-Watched

Contributions are welcome. Here is how to get started.

## Prerequisites

- Python 3.12+
- [`uv`](https://docs.astral.sh/uv/)
- Plex, Jellyfin, or Emby servers for testing (test accounts are fine)

## Development Workflow

1. Fork this repository and clone your fork.
2. Create a feature branch from `main`:
   ```bash
   git checkout -b feature/your-feature
   ```
3. Install the project in editable mode:
   ```bash
   uv sync --all-groups
   ```
4. Make your changes.
5. Run the test suite:
   ```bash
   uv run pytest test -q
   ```
6. Run the linter and type checker:
   ```bash
   uv run ruff check .
   uv run ty check --exclude "test/"
   ```
7. Verify coverage stays at or above 75%:
   ```bash
   uv run pytest test -q --cov=src --cov-report=term
   ```
8. Commit and push to your fork, then open a pull request against `main`.

## Commit Style

Use conventional commit prefixes where helpful:
- `fix:` — bug fixes
- `feat:` — new features
- `docs:` — documentation changes
- `refactor:` — code restructure without behavior change
- `test:` — adding or updating tests

## Review

All pull requests are reviewed and merged by the maintainer. CI runs on every push and PR; all checks must pass before merge.
