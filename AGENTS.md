# Agent Instructions

`domino` is a lightweight, Hydra-configured serial workflow orchestration library.
Keep it small and focused on context binding, return storage, dynamic callable
loading, serial execution, and CLI/module entrypoints.

For usage, config shape, and design philosophy, see [README.md](README.md) and
[SKILL.md](SKILL.md).

## Install & Verify

Cold-start dev install from the repository root:

```bash
python -m pip install -e '.[dev]'
```

Unified verification (runs `ruff check`, `ruff format --check`, `mypy src`,
`pytest -q`, and `python -m domino --config-path examples/conf --config-name config`):

```bash
make check
```

Targeted checks and CLI entrypoints:

```bash
pytest tests/test_context.py -q
pytest tests/test_loader.py -q
pytest tests/test_runner.py -q
pytest tests/test_cli.py -q
domino --config-path examples/conf --config-name config --dry-run
domino --config-path examples/conf --config-name config ~workflow.func2
python -m domino --config-path examples/conf --config-name config
```

## Module Dependency Map (`src/domino/`)

- `exceptions.py`: defines `DominoError`, `DominoConfigError`, `DominoLoadError`, and `DominoExecutionError`.
- `context.py`: `build_step_kwargs` and `store_result`; raises `DominoConfigError`.
- `loader.py`: `load_callable`, `load_context_callable`, and `resolve_callable`; raises `DominoLoadError`.
- `runner.py`: serial `run(cfg)` and non-executing `validate(cfg)` using `context`, `loader.resolve_callable`, and run-scoped resolvers.
- `cli.py`: single CLI entrypoint (`domino.cli:main`); configures logging, supports `--dry-run`, invokes `runner`.
- `__init__.py`: public package exports (`run`, `validate`, `resolve_callable`, exceptions).
- `__main__.py`: delegates `python -m domino` to `domino.cli:main`.
- `py.typed`: PEP 561 typing marker packaged with `domino`.

## Non-Mechanical Invariants

- **Scope boundaries**: Do not add parallel execution, DAG scheduling, retries,
  persistence, async execution, or plugin systems unless explicitly requested.
  Skip steps with Hydra native `~workflow.<step>`, not an `enabled` step key.
- **CLI contract (`src/domino/cli.py`)**: Never replace `cli.py` with
  `@hydra.main`. Keep `argparse` + `Path.cwd()`-relative `--config-path` +
  Hydra Compose so `domino --config-path conf --config-name config` resolves
  against `cwd`; pass trailing Hydra overrides through to `hydra.compose`.
  `--dry-run` validates via `validate(cfg)` and logs the step plan to `stderr`
  without executing steps.
- **Logging**: Configure stdlib logging on the `'domino'` logger writing to
  `stderr` (without duplicating handlers) so `stdout` stays clean for workflow
  step output. `run()` emits step/workflow elapsed timing via stdlib `INFO`
  logging (written to `stderr` under the CLI).
- **Context & kwargs**: All explicit step `kwargs` are passed through unchanged
  (even undeclared keys); `ctx` only fills missing declared parameters (or the
  full `ctx` mapping if a parameter is named `ctx`). Resolve `${ctx.xxx}` and
  `${callable:...}` dynamically via run-scoped resolvers (no global resolver
  pollution; even-backslash escaping supported; `ctx:` rejected in initial `ctx`).
- **Callable dispatch & errors**: Route callable loading through
  `domino.loader.resolve_callable` (`module:target` or `ctx:object.method`).
  Raise `DominoLoadError` (including the original spec) for load failures and
  `DominoConfigError` for invalid config or `return_key`. Include step name on
  execution/config errors; on `TypeError`, raise `DominoExecutionError` with
  bound kwargs keys and `auto_bind_ctx`.
- **Hygiene**: Never commit `docs/plans` or generated artifacts (`__pycache__/`,
  `.pytest_cache/`, `*.egg-info/`, `build/`, `dist/`).
