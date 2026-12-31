---
name: domino-orchestrator
description: Use when a project should use the domino Python library as a lightweight Hydra-configured serial workflow orchestrator, including creating workflow YAML configs, writing Python step functions, wiring ctx data flow, loading callables with module:target specs, and running workflows with domino or python -m domino.
---

# Domino Orchestrator

Use `domino` when a project needs a simple serial workflow runner configured by
Hydra-compatible YAML. Prefer it for ordered data jobs, scripts, ETL-like
pipelines, research workflows, or project automation where a shared context
dictionary is enough.

Do not use `domino` for DAG scheduling, parallel execution, retries, async
execution, persistent state, or distributed orchestration unless those features
are added explicitly.

## Design Philosophy

Domino is a lightweight serial workflow orchestrator. Its job is to make workflow
structure explicit, readable, and configurable. A good Domino workflow shows the
ordered operational steps in YAML, while Python provides reusable unit behavior.

Core principle:

> Workflow structure belongs in config. Reusable unit behavior belongs in Python.

### Prefer Direct Callables

Use the real callable whenever Domino can load it.

Good:

```yaml
callable: "package.module:function"
callable: "package.client:api.method"
callable: "ctx:client.fetch"
```

Avoid wrapping a callable only to rename it, forward kwargs, adapt a dotted
method, or preserve an old import path.

A wrapper is justified only when it adds real behavior: validation,
transformation, error handling, persistence, or a reusable policy that cannot be
expressed cleanly through kwargs.

### Choose Step Granularity By Swappability, Not Line Count

A Domino step should mark a swappable component, configuration boundary, or
independently skippable stage — not an arbitrary line count.

- **1-line steps are encouraged** when they instantiate a swappable component
  (subclass, provider, client, model) or bind rich configuration into `ctx` for
  downstream `ctx:client.fetch` calls, or when they call a complete domain API
  directly. This eliminates parameter-forwarding wrappers and enables 1-line
  subclass swaps in YAML:

  ```yaml
  workflow:
    init_client:
      callable: "app.clients:HttpClient"
      kwargs:
        base_url: "https://api.example.com"
        timeout: 30
      return_key: client
    fetch_records:
      callable: "ctx:client.fetch"
      kwargs:
        resource: records
      return_key: records
  ```

- **Pack tightly-coupled glue lines into one cohesive Python step function**
  when they share the same responsibility via transient local variables that
  would never be swapped or skipped independently (for example, build path +
  `mkdir` + serialize + write file should be one `persist_dataset` step, not
  four micro-steps).

Avoid both extremes:

- **Anti-monolith**: do not hide fetch -> transform -> merge -> validate ->
  persist inside one function.
- **Anti-micro-fragmentation**: do not split tightly-coupled local glue into
  tiny single-line steps that cannot be meaningfully swapped or skipped.

### Use Kwargs For Variation

If two workflow steps differ only by parameters, keep the same callable and pass
different kwargs.

Common examples include date ranges, entity ids, field lists, provider options,
validation policies, output labels, and storage partitions.

Do not create separate wrapper functions or config files for differences that
are only arguments.

### Prefer One Config For One Workflow Shape

If two runnable jobs have the same ordered steps and differ only by runtime
values, they should usually share one config.

Use config overrides for runtime differences. Split configs only when workflow
shape, ownership boundary, or operational intent is genuinely different.

### Make Component Workflows Self-Contained

A runnable config should contain the complete `ctx` and complete ordered workflow
needed to run that component.

Avoid generic entrypoints that depend on many overrides or hidden composition
layers when the project has clear components. Generic entrypoints are acceptable
for small one-off projects, but they should not become an indirection layer over
real workflows.

### Keep Policies Reusable, Not Source-Specific

When a workflow needs a reusable policy, model the policy directly.

Good:

```yaml
callable: "policies:apply_rules"
kwargs:
  rule: "${callable:policies.rules:validate_record}"
```

Avoid separate policy functions for each data source unless the behavior is
genuinely different. Prefer passing policy inputs or provider callables through
kwargs.

### Be Explicit With Third-Party APIs

Some third-party callables expose generic signatures such as `**kwargs`, so
Domino cannot infer parameters from `ctx`.

In that case, pass required arguments explicitly in YAML. Do not wrap the
third-party API only to create a nicer signature.

### Avoid Compatibility Wrappers By Default

Compatibility wrappers preserve old boundaries and make future refactors harder.

Use them only when maintaining a stable public API is more important than
clarity. In internal or early-stage projects, update configs and imports
directly.

### Test Architecture, Not Only Behavior

If a project has repeatedly drifted toward hidden workflows or wrapper layers,
add regression tests that scan active configs and source files for forbidden
patterns.

Useful architecture tests may guard against:

- Generic workflow entrypoints returning after removal.
- Local callable loaders duplicating Domino.
- Wrapper callables replacing direct callables.
- Split configs that differ only by kwargs.
- Monolithic sync or run functions hiding workflows.

### Decision Checklist

Before adding a Domino step, function, or config, ask:

- Can Domino call the real function directly?
- Is this function hiding multiple swappable or skippable workflow stages?
- Are tightly-coupled local glue lines packed into one cohesive step rather than
  micro-fragmented?
- Would a 1-line component init step (`return_key: client`) + `ctx:client.fetch`
  make subclass/config swapping cleaner?
- Can policy callables be passed with `${callable:...}` instead of duplicating
  step functions?
- Is the difference only kwargs?
- Does this config have the same workflow shape as an existing config?
- Is this wrapper adding behavior, or only forwarding?
- Would a future reader understand the workflow from YAML alone?
- Should a regression test prevent this pattern from returning?

If the answers point to direct callable + kwargs + explicit YAML, prefer that
path.

## Setup In A Project

Install `domino` in the target project environment:

```bash
python -m pip install git+https://github.com/Junxiao-Zhao/Domino
```

If using a local checkout of this repository:

```bash
python -m pip install -e /path/to/domino
```

Use this project layout unless the target project already has conventions:

```text
conf/workflow/
  my_workflow.yaml
workflow_steps/
  steps.py
```

Run workflows from the target project root:

```bash
domino --config-path conf/workflow --config-name my_workflow
python -m domino --config-path conf/workflow --config-name my_workflow
```

`domino` uses Hydra's native CLI (`hydra.main(version_base=None, config_path=None, config_name=None)`), supporting `-m`/`--multirun`, Sweepers, Launchers, `--cfg`, `--info`, `--help`, `--hydra-help`, and `-cp`/`-cd`/`-cn`. Relative `-cp`/`--config-path` values are normalized against `Path.cwd()`, while `pkg://`, `file://`, and absolute paths are left untouched.

Hydra overrides can follow the flags:

```bash
domino --config-path conf/workflow --config-name my_workflow ++ctx.batch_id=20260524
domino --config-path conf/workflow --config-name my_workflow --dry-run
domino --config-path conf/workflow --config-name my_workflow ~workflow.save
domino -cp conf/workflow -cn my_workflow -m 'ctx.batch_id=1,2'
domino -cp conf/workflow -cn my_workflow --cfg job
domino -cp conf/workflow -cn my_workflow --info config
```

Under `version_base=None`, `hydra.job.chdir=False` is the default, keeping relative
`.py` callable paths resolved from the current working directory while isolating
each job or multirun trial in its own `${hydra:runtime.output_dir}` under Hydra's
default `outputs/` and `multirun/` directories. Logging uses Hydra's native
`job_logging` (console `stdout` and `<output_dir>/<job_name>.log`).

`--dry-run` validates the composed config via `domino.validate(cfg)` and logs the
validated step plan without executing any workflow step:

- Static validation still imports static `module:target` callable modules (no
  workflow steps execute).
- Managed defaults (`hydra.output_subdir=null`, `hydra/job_logging=stdout`,
  `hydra/hydra_logging=default`, `hydra.run.dir`, and `hydra.sweep.dir` routed to
  a temporary directory) are applied as CLI defaults (superseding YAML values for
  those five settings) to suppress Hydra's default `outputs/`, `multirun/`,
  `.hydra/`, `multirun.yaml`, and job/hydra `.log` files while keeping console
  `INFO` logs.
- Later explicit CLI overrides take precedence natively, and remaining YAML
  settings or merged handler configuration (e.g., absolute `hydra.sweep.subdir`
  or custom `hydra.job_logging.handlers`) retain native Hydra behavior.
- Cleanup is strictly confined to the Domino-owned temporary directory (artifacts
  inside it are removed on exit; explicit paths outside it are never deleted).
- `-m --dry-run` targets local `BasicSweeper`/`BasicLauncher` grid validation
  (for configs using external Sweepers/Launchers like Optuna or Submitit, run
  single-job `--dry-run` or override `hydra/sweeper=basic hydra/launcher=basic`);
  combining `--dry-run` with `--experimental-rerun` raises `DominoConfigError`.

Use Hydra's native `~workflow.<step>` override to skip an individual step
(Domino does not add an `enabled` step key).

## Config Pattern

Create a YAML config with `ctx` and ordered `workflow` sections:

```yaml
work_dir: /tmp/project-work

ctx:
  work_dir: ${work_dir}
  batch_id: 20260524

workflow:
  load_data:
    callable: "workflow_steps/steps.py:load_data"
    kwargs: {}
    return_key: data

  transform:
    callable: "workflow_steps/steps.py:transform"
    kwargs:
      mode: fast
    return_key: transformed

  save:
    callable: "workflow_steps/steps.py:save"
    kwargs: {}
    return_key: null
```

Workflow steps execute in YAML declaration order.

Each step supports strictly these keys (unknown keys such as a typo like `kwarg`
raise `DominoConfigError`):

- `callable`: required `module:target` or `ctx:object.method` string; normal
  `target` values may be dotted attribute paths.
- `kwargs`: optional explicit keyword arguments mapping.
- `return_key`: optional non-empty string, list of non-empty strings, or null.

Top-level `auto_bind_ctx` defaults to `true` (must be a boolean; non-boolean
values raise `DominoConfigError`). Setting `auto_bind_ctx: false` makes data
flow explicit in YAML by disabling all implicit signature parameter binding from
`ctx` — including the `ctx` parameter itself. Use `${ctx.some_key}` runtime
interpolations in step `kwargs` to wire values from `ctx` (there is no bare
`${ctx}` interpolation for the live runtime context; OmegaConf resolves bare
`${ctx}` statically against the initial config node).

For `module:target`, the `module` part can be an importable Python module or a
`.py` file path. Relative file paths are resolved from the current working
directory. The `target` part can be a single callable attribute or a dotted
attribute path. Domino loads this form with `load_callable`.

For `ctx:object.method`, Domino reads `object` from the current runtime `ctx`,
then resolves the remaining dotted path with attribute access until it reaches a
callable. Domino loads this form with `load_context_callable`. Workflow runners
should use `resolve_callable` so the loader can dispatch between normal
module/file callables and runtime-ctx callables.

## Step Function Pattern

Define step functions as plain Python functions. Domino builds call arguments
from explicit step `kwargs` first, then fills missing signature parameters from
`ctx`.

Recommended pattern:

```python
def load_data(work_dir, batch_id, **kwargs):
    return {"work_dir": work_dir, "batch_id": batch_id}


def transform(data, mode="default", **kwargs):
    return {"data": data, "mode": mode}


def save(transformed, ctx, **kwargs):
    print(ctx["work_dir"], transformed)
```

Always consider adding `**kwargs` to workflow step functions. Domino passes all
explicit step `kwargs` through unchanged, including keys not declared in the
function signature. A `**kwargs` fallback prevents unrelated config keys from
raising `TypeError` when configs are shared or evolve.

If an explicit step `kwargs` value is written as `${ctx.some_key}`, Domino
resolves it at the start of that step against the current runtime `ctx`. This is
runtime resolution, so a step can reference values stored into `ctx` by earlier
steps.

When `auto_bind_ctx: false`, Domino skips implicit signature binding entirely
(including the `ctx` parameter) and passes only explicit step `kwargs`. Prefer
explicit `${ctx.some_key}` wiring in step `kwargs` when you want data flow to
be fully visible in YAML. There is no bare `${ctx}` interpolation for the live
runtime context (OmegaConf resolves bare `${ctx}` statically against the
initial config node).

Use `${callable:...}` interpolation to inject callables directly in YAML:

- `${callable:module:target}` works in initial `ctx` and in step `kwargs`
  (including nested dicts/lists), resolved via `resolve_callable`.
- `${callable:ctx:object.method}` works in step `kwargs` at runtime against
  live `ctx` (rejected in initial `ctx` with `DominoLoadError`).
- Resolution is run-scoped (no global OmegaConf `callable` resolver pollution),
  supports backslash escaping (`\${callable:...}` keeps literal text while
  `\\${callable:...}` resolves after a literal backslash), and raises
  `DominoLoadError` with the original spec (and step name inside workflow steps)
  on load failures.

Argument resolution (when `auto_bind_ctx` is `true`, the default):

1. Start with all explicit step `kwargs`.
2. If a declared parameter is missing and named `ctx`, pass the whole context.
3. If a declared parameter is missing and exists in `ctx`, use `ctx[name]`.
4. Otherwise omit the parameter from the call.

Use Python default parameters for optional inputs.

## Return Values

Domino writes non-`None` return values back into `ctx`.

- `return_key: null`: store the result under the workflow step name.
- `return_key: some_key`: must be a non-empty string; store the result under
  `ctx["some_key"]`.
- `return_key: [a, b]`: each key must be a non-empty string, and the result must
  be a sequence of the same length (rejecting `str`, `bytes`, and `bytearray`);
  each item is stored under the matching key.
- Return `None` to store nothing.

For Hydra Sweepers (such as Optuna) under `-m`/`--multirun`, set top-level
`objective` to a scalar `"ctx.<path>"` string or a non-empty list of
`"ctx.<path>"` strings (returning a `tuple`). The CLI task returns
`domino.resolve_objective(cfg, ctx)` (or `None` if omitted) to Hydra, while
`domino.run(cfg)` continues to return the full `ctx` dict.

Example:

```yaml
workflow:
  split:
    callable: "workflow_steps/steps.py:split"
    kwargs: {}
    return_key: [left, right]
```

```python
def split(value, **kwargs):
    return [value[:1], value[1:]]
```

## Verification

Before handing off a target project workflow, run:

```bash
domino --config-path conf/workflow --config-name my_workflow --dry-run
domino --config-path conf/workflow --config-name my_workflow
```

`run()` emits step and workflow elapsed timing as `INFO` logs
(`Finish step <name> (0.01s).` and `Finished workflow (<n> steps, 0.02s).`),
which flow through Hydra's native `job_logging` (console `stdout` and
`<output_dir>/<job_name>.log`) under the CLI.

If the target project uses tests, add at least one smoke test that runs the
workflow or calls the step functions with representative `ctx` values.

Common failures:

- `DominoLoadError`: the `callable` module path, module name, target path is
  wrong, or the target is not callable.
- `DominoConfigError`: workflow config shape or `return_key` handling is invalid.
- `DominoExecutionError`: a step raised at runtime. On `TypeError`, the error
  message includes the underlying error, bound kwargs keys, and `auto_bind_ctx`
  value; for unexpected-keyword errors, add `**kwargs` or remove the extra
  config key, and otherwise inspect the underlying error.

Do not commit `docs/plans`. Treat plan files as coordination artifacts outside
the deliverable history.
