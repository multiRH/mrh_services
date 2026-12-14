# Contributing

## Set up

```bash
uv sync                     # Python 3.12+, all dependency groups (dev, docs)
uv run pre-commit install   # pre-commit and commit-msg hooks
```

The full stack needs a Linux VM with Docker ([VM set-up](https://multirh.github.io/mrh_services/vm-setup/)); the
tests and hooks do not need Docker or network access.

## Checks

```bash
uv run pre-commit run --all-files   # what CI runs: hygiene, REUSE, ruff, yamllint, shellcheck, compose, tests, docs
uv run python -m pytest             # tests with coverage
uv run mkdocs serve                 # preview the docs
```

CI also runs `smoke`: the whole stack plus `scripts/smoke-test.sh`, on every pull request.

## Pull requests

- Work on a branch (`feature/…`, `fix/…`, `docs/…`, `refactor/…`); `main` is protected and needs the checks
  `lint`, `test (ubuntu-latest)`, `test (windows-latest)` and `docs`.
- Commit messages follow [Conventional Commits](https://www.conventionalcommits.org) with an imperative subject:
  `feat: add the forecast API`, `fix(smoke): pass stdin to docker run`, `docs: explain the manifest`. Types: feat,
  fix, docs, refactor, test, ci, build, chore, perf, style, revert. The commit-msg hook checks this.
- Update in the same pull request: `CHANGELOG.md` (one section per PR), `README.md` and the docs when setup or
  behaviour changes, `CLAUDE.md` when architecture or conventions change, `.gitignore` for new local files.
- A new project needs no code change: see [Projects](https://multirh.github.io/mrh_services/projects/).
- Never commit `.env`, `secrets/`, certificates, backups, model files or station data.

## Licensing

Contributions are under the [MIT licence](LICENSE). Every file is covered by [REUSE.toml](REUSE.toml); a file under
another licence needs its own entry there (`reuse lint` checks it).
