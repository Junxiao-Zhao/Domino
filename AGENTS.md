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
domino --config-path examples/conf --config-name config
python -m domino --config-path examples/conf --config-name config
```

## Module Dependency Map (`src/domino/`)

- `exceptions.py`: defines `DominoError`, `DominoConfigError`, `DominoLoadError`, and `DominoExecutionError`.
- `context.py`: `build_step_kwargs` and `store_result`; raises `DominoConfigError`.
- `loader.py`: `load_callable`, `load_context_callable`, and `resolve_callable`; raises `DominoLoadError`.
- `runner.py`: serial workflow execution using `context` and `loader.resolve_callable`.
- `cli.py`: single CLI entrypoint (`domino.cli:main`); configures logging and invokes `runner`.
- `__init__.py`: public package exports.
- `__main__.py`: delegates `python -m domino` to `domino.cli:main`.

## Non-Mechanical Invariants

- **Scope boundaries**: Do not add parallel execution, DAG scheduling, retries,
  persistence, async execution, or plugin systems unless explicitly requested.
- **CLI contract (`src/domino/cli.py`)**: Never replace `cli.py` with
  `@hydra.main`. Keep `argparse` + `Path.cwd()`-relative `--config-path` +
  Hydra Compose so `domino --config-path conf --config-name config` resolves
  against `cwd`; pass trailing Hydra overrides through to `hydra.compose`.
- **Logging**: Configure stdlib logging on the `'domino'` logger writing to
  `stderr` (without duplicating handlers) so `stdout` stays clean for workflow
  step output.
- **Context & kwargs**: All explicit step `kwargs` are passed through unchanged
  (even undeclared keys); `ctx` only fills missing declared parameters (or the
  full `ctx` mapping if a parameter is named `ctx`). Resolve `${ctx.xxx}` in
  step `kwargs` dynamically at the start of each step against runtime `ctx`.
- **Callable dispatch & errors**: Always route callable loading in the runner
  through `domino.loader.resolve_callable` (`module:target` or
  `ctx:object.method`). Raise `DominoLoadError` (including the original spec)
  for load failures and `DominoConfigError` for invalid config or `return_key`
  combinations; include the step name when reporting execution/config errors.
- **Hygiene**: Never commit `docs/plans` or generated artifacts (`__pycache__/`,
  `.pytest_cache/`, `*.egg-info/`, `build/`, `dist/`).
