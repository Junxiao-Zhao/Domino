# domino

`domino` is a lightweight Hydra-based serial workflow orchestration library.

## Install

```bash
pip install .
```

## Run

```bash
domino --config-path examples/conf --config-name config
python -m domino --config-path examples/conf --config-name config
domino --config-path examples/conf --config-name config --dry-run
domino --config-path examples/conf --config-name config ~workflow.func2
```

- `--dry-run` validates the composed config via `domino.validate(cfg)` and logs
  the validated step plan to `stderr` without running any step (Domino writes
  nothing to `stdout`; validating static `module:target` callables still imports
  those modules).
- Use Hydra's native `~workflow.<step>` override to skip an individual step;
  `domino` does not add an `enabled` step key.

## Config

```yaml
work_dir: ""

ctx:
  work_dir: ${work_dir}

workflow:
  func1:
    callable: "examples/steps.py:make_base"
    kwargs: {}
    return_key: null
  func2:
    callable: "examples/steps.py:split_base"
    kwargs: {}
    return_key: ["base", "length"]
```

Callable specs support two forms:

- `module:target`: load an importable module or `.py` file path with
  `load_callable`; the `target` side can be a callable attribute name or a
  dotted attribute path such as `app.client:api.fetch_records`.
- `ctx:object.method`: resolve `object` from the runtime `ctx`, then follow the
  dotted attribute path to a callable with `load_context_callable`.

Workflow execution should call `resolve_callable`, which dispatches to the
normal module/file loader or the runtime-ctx loader based on the spec.

Step function parameters are resolved from step `kwargs` first, then `ctx`
when top-level `auto_bind_ctx` is `true` (the default; must be a boolean or
`DominoConfigError` is raised).
All step `kwargs` are passed through to the function; `ctx` only fills missing
signature parameters.
Parameters missing from both step `kwargs` and `ctx` are omitted.
If a step declares a parameter named `ctx`, `domino` passes the whole context unless
the step explicitly sets `kwargs.ctx`.

When `auto_bind_ctx: false`, all implicit signature parameter binding from `ctx`
is disabled — including the `ctx` parameter itself. Step arguments come strictly
from explicit step `kwargs`.

Step `kwargs` values written as `${ctx.some_key}` are resolved at the start of
each step against the current runtime `ctx`, so later steps can reference values
stored by earlier steps. There is no bare `${ctx}` interpolation for the live
runtime context (OmegaConf resolves bare `${ctx}` statically against the
initial config node).

Callable objects can also be passed via `${callable:...}` interpolation:

- `${callable:module:target}` works in initial `ctx` and in step `kwargs`
  (including nested dicts/lists), resolved via `resolve_callable`.
- `${callable:ctx:object.method}` works in step `kwargs` at runtime against
  live `ctx` (rejected in initial `ctx` with `DominoLoadError`).
- Resolution is run-scoped (no global OmegaConf `callable` resolver pollution),
  supports backslash escaping (`\${callable:...}` keeps literal text while
  `\\${callable:...}` resolves after a literal backslash), and raises
  `DominoLoadError` with the original spec (and step name inside workflow steps)
  on load failures.

`domino.validate(cfg) -> list[str]` validates `auto_bind_ctx`, initial `ctx`
(including static `${callable:module:target}`), the workflow mapping, step keys
and `return_key`, loads static `module:target` step callables and static
`${callable:module:target}` in kwargs, checks non-`ctx` interpolations, and
syntax-checks `ctx:object.method` and `${ctx.*}` without executing any step.

During execution, `run()` emits step and workflow elapsed timing as `INFO` logs
(`Finish step <name> (0.01s).` and `Finished workflow (<n> steps, 0.02s).`); the
CLI routes these logs to `stderr`.
On `TypeError` during step invocation, `run()` raises `DominoExecutionError`
including the bound kwargs keys and `auto_bind_ctx` value.

When calling `domino.run(cfg)` from Python with a plain `dict`, initial `ctx`
resolution is shallow: direct top-level string interpolations (such as
`work_dir: "${root}/out"`) resolve against `cfg`, while nested Python containers
and objects keep their original identity. Pass an OmegaConf `DictConfig` at the
top level when recursive config interpolation or parent-linked OmegaConf subtrees
are needed.

Each workflow step mapping only accepts `callable`, `kwargs`, and `return_key`;
unknown keys (for example, a typo like `kwarg`) raise `DominoConfigError`.
A scalar `return_key` must be a non-empty string; a list `return_key` (such as
`["base", "length"]`) requires non-empty string keys and a matching-length
sequence result (`str`, `bytes`, and `bytearray` are rejected).

## Exports

The top-level `domino` package exports `run`, `validate`, `resolve_callable`,
`DominoError`, `DominoConfigError`, `DominoLoadError`, and
`DominoExecutionError`.

The package includes a PEP 561 `py.typed` marker for downstream type checkers.
