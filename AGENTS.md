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
- `runner.py`: serial `run(cfg)`, non-executing `validate(cfg)`, and `resolve_objective(cfg, ctx)` using `context`, `loader.resolve_callable`, and run-scoped resolvers.
- `cli.py`: native `hydra.main` CLI entrypoint (`domino.cli:main`) with cwd-relative `-cp` normalization, picklable task functions, and `--dry-run`.
- `__init__.py`: public package exports (`run`, `validate`, `resolve_callable`, `resolve_objective`, exceptions).
- `__main__.py`: delegates `python -m domino` to `domino.cli:main`.
- `py.typed`: PEP 561 typing marker packaged with `domino`.

## Non-Mechanical Invariants

- **Scope boundaries**: Do not add parallel execution, DAG scheduling, retries,
  persistence, async execution, or plugin systems unless explicitly requested.
  Skip steps with Hydra native `~workflow.<step>`, not an `enabled` step key.
- **CLI contract (`src/domino/cli.py`)**: Use native `hydra.main(version_base=None, config_path=None, config_name=None)` (supporting `-m`, Sweepers/Launchers, `--cfg`, `--info`, `--help`, `-cp`/`-cd`/`-cn`). Normalize relative `-cp`/`--config-path` against `Path.cwd()` (leaving `pkg://`, `file://`, and absolute paths untouched). Keep top-level picklable `_hydra_run_task` (returns `resolve_objective(cfg, ctx)`) and `_hydra_dry_run_task` (validates via `validate(cfg)`).
- **`--dry-run` boundary**: Applies five managed CLI defaults (`hydra.output_subdir=null`, `hydra/job_logging=stdout`, `hydra/hydra_logging=default`, `hydra.run.dir`, `hydra.sweep.dir` routed to a temp dir), superseding YAML for those five settings to suppress `outputs/`, `multirun/`, `.hydra/`, `multirun.yaml`, and job/hydra `.log` files while keeping console `INFO` logs. Later explicit CLI overrides take precedence natively; remaining YAML/merged handler config retains native Hydra behavior. Cleanup is strictly confined to the Domino-owned temp dir (never deletes explicit external paths). `-m --dry-run` targets local `BasicSweeper`/`BasicLauncher` (for external Sweeper/Launcher configs, run single-job `--dry-run` or override `hydra/sweeper=basic hydra/launcher=basic`); combining `--dry-run` with `--experimental-rerun` raises `DominoConfigError`. Static validation still imports static `module:target` modules (no steps execute).
- **Logging & outputs**: Use Hydra's native `job_logging` (no manual handler or `propagate=False` on `'domino'`). Default `outputs/` and `multirun/` dirs with `hydra.job.chdir=False` keep relative `.py` paths cwd-relative while isolating `${hydra:runtime.output_dir}`.
- **Context & kwargs**: All explicit step `kwargs` are passed through unchanged (even undeclared keys); `ctx` only fills missing declared parameters (or the full `ctx` mapping if a parameter is named `ctx`). Resolve `${ctx.xxx}` and `${callable:...}` dynamically via run-scoped resolvers (no global resolver pollution; even-backslash escaping supported; `ctx:` rejected in initial `ctx`).
- **Callable dispatch & errors**: Route callable loading through `domino.loader.resolve_callable` (`module:target` or `ctx:object.method`). Raise `DominoLoadError` (including original spec) for load failures and `DominoConfigError` for invalid config or `return_key`. Include step name on execution/config errors; on `TypeError`, raise `DominoExecutionError` with bound kwargs keys and `auto_bind_ctx`.
- **Hygiene**: Never commit `docs/plans`, `outputs/`, `multirun/`, or generated artifacts (`__pycache__/`, `.pytest_cache/`, `*.egg-info/`, `build/`, `dist/`).
