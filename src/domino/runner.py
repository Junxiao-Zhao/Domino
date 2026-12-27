from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from omegaconf import DictConfig, ListConfig, OmegaConf
from omegaconf.errors import OmegaConfBaseException

from domino.context import (
    _store_validated_result,
    build_step_kwargs,
    validate_return_key,
)
from domino.exceptions import DominoConfigError, DominoExecutionError
from domino.loader import resolve_callable

logger = logging.getLogger(__name__)

_CTX_INTERPOLATION_PATTERN = re.compile(r"(?<!\\)((?:\\\\)*)\$\{ctx\.([^}:]+)\}")
_ALLOWED_STEP_KEYS: frozenset[str] = frozenset({"callable", "kwargs", "return_key"})


@dataclass(frozen=True)
class _StepSpec:
    callable_spec: str
    kwargs: dict[str, Any]
    return_key: str | tuple[str, ...] | None


def run(cfg: DictConfig | Mapping[str, Any]) -> dict[str, Any]:
    config = _to_container(cfg)
    ctx, auto_bind_ctx = _parse_initial_config(cfg, config)

    step_state: dict[str, Any] = {"step_name": None}
    runtime_cfg, resolver_names = _runtime_config(config, ctx, step_state)
    try:
        workflow = _workflow(runtime_cfg)
        for step_name in workflow:
            logger.info("Start running step %s...", step_name)
            step_state["step_name"] = step_name
            step = _resolve_step(runtime_cfg, step_name)

            func = resolve_callable(step.callable_spec, ctx)
            call_kwargs = build_step_kwargs(
                func,
                ctx,
                step.kwargs,
                auto_bind_ctx=auto_bind_ctx,
            )

            try:
                result = func(**call_kwargs)
            except Exception as exc:
                raise DominoExecutionError(
                    f"Workflow step '{step_name}' failed while executing "
                    f"'{step.callable_spec}'."
                ) from exc

            _store_validated_result(ctx, str(step_name), result, step.return_key)
            logger.info("Finish step %s.", step_name)
    finally:
        for resolver_name in resolver_names:
            OmegaConf.clear_resolver(resolver_name)

    return ctx


def _is_omegaconf_string(value: Any) -> bool:
    return isinstance(value, str) and ("${" in value or value == "???")


def _resolve_oc_node(node: Any) -> Any:
    if OmegaConf.is_config(node):
        return OmegaConf.to_container(node, resolve=True, throw_on_missing=True)
    return node


def _resolve_plain_oc_node(node: Any) -> Any:
    if OmegaConf.is_config(node):
        return OmegaConf.to_container(node, resolve=False)
    return node


def _source_at_node_path(
    config: Mapping[str, Any],
    node: DictConfig,
) -> Mapping[str, Any] | None:
    parts: list[Any] = []
    cur: Any = node
    while cur is not None and cur._parent is not None:
        parts.append(cur._key())
        cur = cur._parent
    if not parts:
        return None

    parts.reverse()
    target: Any = config
    for part in parts:
        if isinstance(target, DictConfig):
            if part not in target.keys() or OmegaConf.is_interpolation(target, part):
                return None
            target = target[part]
        elif isinstance(target, Mapping):
            if part not in target:
                return None
            target = target[part]
        elif isinstance(target, (list, tuple, ListConfig)) and isinstance(part, int):
            if not (-len(target) <= part < len(target)):
                return None
            if isinstance(target, ListConfig) and OmegaConf.is_interpolation(
                target, part
            ):
                return None
            target = target[part]
        else:
            return None

    if isinstance(target, Mapping):
        return target
    return None


def _resolve_shallow_entries(
    source: Mapping[str, Any],
    get_oc_node: Callable[[], Any],
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in source.items():
        if _is_omegaconf_string(value):
            try:
                resolved_value = get_oc_node()[key]
            except OmegaConfBaseException as exc:
                raise DominoConfigError(f"Config ctx failed to resolve: {exc}") from exc
            result[key] = _resolve_plain_oc_node(resolved_value)
        else:
            result[key] = value
    return result


def _parse_initial_config(
    cfg: DictConfig | Mapping[str, Any],
    config: Mapping[str, Any],
) -> tuple[dict[str, Any], bool]:
    if isinstance(cfg, DictConfig):
        ctx: dict[str, Any] = {}
        if "ctx" in cfg.keys():
            try:
                raw_ctx = cfg["ctx"]
                resolved_ctx = (
                    _resolve_oc_node(raw_ctx) if raw_ctx is not None else None
                )
            except OmegaConfBaseException as exc:
                raise DominoConfigError(f"Config ctx failed to resolve: {exc}") from exc
            if resolved_ctx is not None:
                if not isinstance(resolved_ctx, Mapping):
                    raise DominoConfigError(
                        "Config ctx must be a mapping when provided."
                    )
                ctx = dict(resolved_ctx)

        auto_bind: Any = True
        if "auto_bind_ctx" in cfg.keys():
            try:
                auto_bind = cfg["auto_bind_ctx"]
            except OmegaConfBaseException as exc:
                raise DominoConfigError(
                    f"Config auto_bind_ctx failed to resolve: {exc}"
                ) from exc

        if not isinstance(auto_bind, bool):
            raise DominoConfigError("Config auto_bind_ctx must be a boolean.")

        return ctx, auto_bind

    oc: Any = None

    def _get_oc() -> Any:
        nonlocal oc
        if oc is None:
            oc_input = dict(config)
            raw_ctx_entry = oc_input.get("ctx")
            if isinstance(raw_ctx_entry, Mapping) and not isinstance(
                raw_ctx_entry, (dict, DictConfig)
            ):
                oc_input["ctx"] = dict(raw_ctx_entry)
            oc = OmegaConf.create(oc_input, flags={"allow_objects": True})
        return oc

    ctx = {}
    raw_ctx = config["ctx"] if "ctx" in config else None
    if raw_ctx is None:
        ctx = {}
    elif isinstance(raw_ctx, DictConfig):
        try:
            resolved_dc = _resolve_oc_node(raw_ctx)
        except OmegaConfBaseException as exc:
            raise DominoConfigError(f"Config ctx failed to resolve: {exc}") from exc
        if not isinstance(resolved_dc, Mapping):
            raise DominoConfigError("Config ctx must be a mapping when provided.")
        ctx = dict(resolved_dc)
    elif isinstance(raw_ctx, Mapping):
        ctx = _resolve_shallow_entries(raw_ctx, lambda: _get_oc()["ctx"])
    elif _is_omegaconf_string(raw_ctx):
        try:
            node = _get_oc()["ctx"]
        except OmegaConfBaseException as exc:
            raise DominoConfigError(f"Config ctx failed to resolve: {exc}") from exc
        if node is None:
            ctx = {}
        elif isinstance(node, DictConfig):
            source = _source_at_node_path(config, node)
            if isinstance(source, DictConfig):
                try:
                    resolved_source = _resolve_oc_node(source)
                except OmegaConfBaseException as exc:
                    raise DominoConfigError(
                        f"Config ctx failed to resolve: {exc}"
                    ) from exc
                if not isinstance(resolved_source, Mapping):
                    raise DominoConfigError(
                        "Config ctx must be a mapping when provided."
                    )
                ctx = dict(resolved_source)
            elif source is not None:
                ctx = _resolve_shallow_entries(source, lambda: node)
            else:
                try:
                    resolved_node = _resolve_oc_node(node)
                except OmegaConfBaseException as exc:
                    raise DominoConfigError(
                        f"Config ctx failed to resolve: {exc}"
                    ) from exc
                if not isinstance(resolved_node, Mapping):
                    raise DominoConfigError(
                        "Config ctx must be a mapping when provided."
                    )
                ctx = dict(resolved_node)
        elif isinstance(node, Mapping):
            ctx = dict(node)
        else:
            raise DominoConfigError("Config ctx must be a mapping when provided.")
    else:
        raise DominoConfigError("Config ctx must be a mapping when provided.")

    auto_bind = config["auto_bind_ctx"] if "auto_bind_ctx" in config else True
    if _is_omegaconf_string(auto_bind):
        try:
            auto_bind = _get_oc()["auto_bind_ctx"]
        except OmegaConfBaseException as exc:
            raise DominoConfigError(
                f"Config auto_bind_ctx failed to resolve: {exc}"
            ) from exc

    if not isinstance(auto_bind, bool):
        raise DominoConfigError("Config auto_bind_ctx must be a boolean.")

    return ctx, auto_bind


def _workflow(runtime_cfg: Any) -> Mapping[Any, Any]:
    if "workflow" not in runtime_cfg.keys():
        raise DominoConfigError("Config must define workflow as a mapping.")

    try:
        workflow = runtime_cfg["workflow"]
    except OmegaConfBaseException as exc:
        raise DominoConfigError("Config must define workflow as a mapping.") from exc

    if not isinstance(workflow, Mapping):
        raise DominoConfigError("Config must define workflow as a mapping.")

    return workflow


def _runtime_config(
    config: Mapping[str, Any],
    ctx: Mapping[str, Any],
    step_state: Mapping[str, Any],
) -> tuple[Any, tuple[str, ...]]:
    resolver_name = f"_domino_ctx_{id(ctx)}"
    embedded_resolver_name = f"_domino_embedded_{id(ctx)}"
    embedded_nodes: list[DictConfig | ListConfig] = []

    def resolve_ctx_reference(path: str) -> Any:
        step_name = step_state["step_name"]
        return _select_ctx_value(ctx, path, step_name)

    def resolve_embedded_config(index: str) -> Any:
        return _resolve_oc_node(embedded_nodes[int(index)])

    OmegaConf.register_new_resolver(
        resolver_name,
        resolve_ctx_reference,
        replace=True,
        use_cache=False,
    )
    registered_names: list[str] = [resolver_name]
    try:
        runtime_config = _rewrite_ctx_interpolations(
            config,
            resolver_name,
            embedded_resolver_name,
            embedded_nodes,
        )
        if embedded_nodes:
            OmegaConf.register_new_resolver(
                embedded_resolver_name,
                resolve_embedded_config,
                replace=True,
                use_cache=False,
            )
            registered_names.append(embedded_resolver_name)
        runtime_cfg = OmegaConf.create(runtime_config, flags={"allow_objects": True})
    except Exception:
        for name in registered_names:
            OmegaConf.clear_resolver(name)
        raise

    return runtime_cfg, tuple(registered_names)


def _resolve_step(runtime_cfg: Any, step_name: Any) -> _StepSpec:
    try:
        raw_step = runtime_cfg["workflow"][step_name]
    except OmegaConfBaseException as exc:
        raise DominoConfigError(
            f"Workflow step '{step_name}' failed to resolve configuration: {exc}"
        ) from exc

    if not isinstance(raw_step, Mapping):
        raise DominoConfigError(f"Workflow step '{step_name}' must be a mapping.")

    unknown_keys = sorted(
        str(key) for key in raw_step.keys() if key not in _ALLOWED_STEP_KEYS
    )
    if unknown_keys:
        allowed = ", ".join(sorted(_ALLOWED_STEP_KEYS))
        invalid = ", ".join(unknown_keys)
        raise DominoConfigError(
            f"Workflow step '{step_name}' has unknown key(s): {invalid}. "
            f"Allowed keys: {allowed}."
        )

    if isinstance(raw_step, DictConfig):
        try:
            resolved_obj = OmegaConf.to_container(
                raw_step,
                resolve=True,
                throw_on_missing=True,
            )
        except OmegaConfBaseException as exc:
            raise DominoConfigError(
                f"Workflow step '{step_name}' failed to resolve configuration: {exc}"
            ) from exc
        if not isinstance(resolved_obj, Mapping):
            raise DominoConfigError(f"Workflow step '{step_name}' must be a mapping.")
        resolved: Mapping[Any, Any] = resolved_obj
    else:
        resolved = dict(raw_step)

    callable_spec = resolved.get("callable")
    if not isinstance(callable_spec, str) or not callable_spec:
        raise DominoConfigError(f"Workflow step '{step_name}' must define callable.")

    raw_kwargs = resolved.get("kwargs")
    if raw_kwargs is None:
        resolved_kwargs: dict[str, Any] = {}
    elif isinstance(raw_kwargs, Mapping):
        resolved_kwargs = dict(raw_kwargs)
    else:
        raise DominoConfigError(
            f"Workflow step '{step_name}' kwargs must be a mapping."
        )

    return_key = validate_return_key(str(step_name), resolved.get("return_key"))

    return _StepSpec(
        callable_spec=callable_spec,
        kwargs=resolved_kwargs,
        return_key=return_key,
    )


def _contains_ctx_interpolation(value: Any) -> bool:
    if isinstance(value, str):
        return _CTX_INTERPOLATION_PATTERN.search(value) is not None
    if isinstance(value, Mapping):
        return any(_contains_ctx_interpolation(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_ctx_interpolation(item) for item in value)
    return False


def _rewrite_ctx_interpolations(
    value: Any,
    resolver_name: str,
    embedded_resolver_name: str,
    embedded_nodes: list[DictConfig | ListConfig],
) -> Any:
    if isinstance(value, str):
        return _CTX_INTERPOLATION_PATTERN.sub(
            lambda match: f"{match.group(1)}${{{resolver_name}:{match.group(2)}}}",
            value,
        )

    if isinstance(value, (DictConfig, ListConfig)):
        raw = OmegaConf.to_container(value, resolve=False)
        if _contains_ctx_interpolation(raw):
            return _rewrite_ctx_interpolations(
                raw,
                resolver_name,
                embedded_resolver_name,
                embedded_nodes,
            )
        if value._parent is not None:
            index = len(embedded_nodes)
            embedded_nodes.append(value)
            return f"${{{embedded_resolver_name}:{index}}}"
        return value

    if isinstance(value, Mapping):
        return {
            key: _rewrite_ctx_interpolations(
                item,
                resolver_name,
                embedded_resolver_name,
                embedded_nodes,
            )
            for key, item in value.items()
        }

    if isinstance(value, list):
        return [
            _rewrite_ctx_interpolations(
                item,
                resolver_name,
                embedded_resolver_name,
                embedded_nodes,
            )
            for item in value
        ]

    if isinstance(value, tuple):
        return tuple(
            _rewrite_ctx_interpolations(
                item,
                resolver_name,
                embedded_resolver_name,
                embedded_nodes,
            )
            for item in value
        )

    return value


def _select_ctx_value(
    ctx: Mapping[str, Any],
    path: str,
    step_name: Any,
) -> Any:
    parts = path.split(".")
    if any(not part for part in parts):
        raise DominoConfigError(
            f"Workflow step '{step_name}' references invalid context path 'ctx.{path}'."
        )

    root_name = parts[0]
    if root_name not in ctx:
        raise DominoConfigError(
            f"Workflow step '{step_name}' references missing context key "
            f"'ctx.{root_name}'."
        )

    value = ctx[root_name]
    resolved_path = [root_name]
    for part in parts[1:]:
        if isinstance(value, Mapping):
            if part not in value:
                missing_path = ".".join([*resolved_path, part])
                raise DominoConfigError(
                    f"Workflow step '{step_name}' references missing context key "
                    f"'ctx.{missing_path}'."
                )
            value = value[part]
        elif isinstance(value, (list, tuple)) and part.isdecimal():
            index = int(part)
            try:
                value = value[index]
            except IndexError as exc:
                missing_path = ".".join([*resolved_path, part])
                raise DominoConfigError(
                    f"Workflow step '{step_name}' references missing context index "
                    f"'ctx.{missing_path}'."
                ) from exc
        else:
            try:
                value = getattr(value, part)
            except AttributeError as exc:
                missing_path = ".".join([*resolved_path, part])
                raise DominoConfigError(
                    f"Workflow step '{step_name}' references missing context "
                    f"attribute 'ctx.{missing_path}'."
                ) from exc
        resolved_path.append(part)

    return value


def _to_container(cfg: DictConfig | Mapping[str, Any]) -> dict[str, Any]:
    container: Any
    if isinstance(cfg, DictConfig):
        container = OmegaConf.to_container(cfg, resolve=False)
    elif isinstance(cfg, Mapping):
        container = dict(cfg)
    else:
        raise DominoConfigError("Config must be a mapping.")

    if not isinstance(container, dict):
        raise DominoConfigError("Config must be a mapping.")
    return container
