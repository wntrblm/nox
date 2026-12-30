# AGENTS.md

Read [CONTRIBUTING.md](CONTRIBUTING.md) and [AI_POLICY.md](AI_POLICY.md)
before submitting a contribution.

## Development

Nox tests itself. Use `uv run` for development. `uv run nox` runs the
Nox in your checkout.

- Run focused tests with `uv run pytest tests/test_sessions.py -k normalize`.
- Run a test session with `uv run nox -s tests-3.12`.
- Pass pytest arguments to Nox sessions after `--`.
- Lint with `uvx prek -a --quiet`.
- Build docs with `uv run nox -s docs --non-interactive`.
- List sessions with `uv run nox -l`.

CI requires 100% combined branch coverage. The standard test sessions
exclude the `conda` and `rattler` markers. Use the `conda_tests`,
`mamba_tests`, `micromamba_tests`, and `rattler_tests` sessions for those
tests.

## Conventions

- Support Python 3.10 and later, including Windows.
- Modern, high level clean code is prioritized.
- Simple, non-technical text is used when possible.
- Issues that affect users are more important than edge cases.
- Include the Apache license header, `__all__`, and `__dir__` in new
  modules under `nox/`.
- Run the linter after changing imports. The `flake8-lazy` hook maintains
  `__lazy_modules__` automatically.
- When adding an option in `nox/_options.py`, select its `Forward` value
  for parallel execution and update the relevant documentation.
- Document user-visible changes. Maintainers update `CHANGELOG.md`
  at release time.
- Conventional commits are recommended.
