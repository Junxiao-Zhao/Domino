from __future__ import annotations

import copy
import logging
import re
import time
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from typing import Any, NoReturn

from omegaconf import DictConfig, ListConfig, OmegaConf, open_dict, read_write
from omegaconf.errors import (
    MissingMandatoryValue,
    OmegaConfBaseException,
    ValidationError,
)

from domino.context import (
    _store_validated_result,
    build_step_kwargs,
    validate_return_key,
)
from domino.exceptions import (
    DominoConfigError,
    DominoExecutionError,
    DominoLoadError,
)
from domino.loader import resolve_callable

logger = logging.getLogger(__name__)

_CTX_INTERPOLATION_PATTERN = re.compile(r"(?<!\\)((?:\\\\)*)\$\{ctx\.([^}:]*)\}")
_CALLABLE_INTERPOLATION_PATTERN = re.compile(r"(?<!\\)((?:\\\\)*)\$\{callable:")
_ALLOWED_STEP_KEYS: frozenset[str] = frozenset({"callable", "kwargs", "return_key"})
_OBJECTIVE_SUBJECT = "Config objective"
_DISALLOWED_OBJECTIVE_SEQUENCES = (str, bytes, bytearray, memoryview)
_OMEGACONF_KEY_TYPES = (str, bool, int, float, Enum, bytes)
_INTERP_TOKEN_SPLIT = re.compile(r"[.\[\]:,{}$'\"\\]+")


class _CtxPlaceholder(str):
    """Sentinel string for unresolved runtime ${ctx.*} values during validate()."""


def _noop_callable(*args: Any, **kwargs: Any) -> None:
    return None


@dataclass(frozen=True)
class _StepSpec:
    callable_spec: str
    kwargs: dict[str, Any]
    return_key: str | tuple[str, ...] | None


@dataclass(frozen=True)
class _ObjectiveSpec:
    is_sequence: bool
    paths: tuple[tuple[str, ...], ...]


def run(cfg: DictConfig | Mapping[str, Any]) -> dict[str, Any]:
    config = _to_container(cfg)
    ctx: dict[str, Any] = {}
    step_state: dict[str, Any] = {"step_name": None}

    with _scoped_resolvers(
        ctx=ctx,
        step_state=step_state,
        validate_only=False,
    ) as (ctx_resolver_name, callable_resolver_name, _, scoped_load_errors):
        initial_ctx, auto_bind_ctx = _parse_initial_config(
            cfg,
            config,
            callable_resolver_name=callable_resolver_name,
            isolate_dictconfig_cache=False,
            scoped_load_errors=scoped_load_errors,
        )
        ctx.update(initial_ctx)
        runtime_cfg = _build_runtime_config(
            config,
            ctx_resolver_name=ctx_resolver_name,
            callable_resolver_name=callable_resolver_name,
            scoped_load_errors=scoped_load_errors,
        )
        workflow = _workflow(runtime_cfg, scoped_load_errors=scoped_load_errors)
        workflow_start = time.perf_counter()

        for step_name in workflow:
            logger.info("Start running step %s...", step_name)
            step_start = time.perf_counter()
            step_state["step_name"] = step_name
            step = _resolve_step(
                runtime_cfg,
                step_name,
                validate_only=False,
                scoped_load_errors=scoped_load_errors,
            )

            try:
                func = resolve_callable(step.callable_spec, ctx)
            except DominoLoadError as exc:
                raise DominoLoadError(
                    f"Workflow step '{step_name}' failed to load callable "
                    f"'{step.callable_spec}': {exc}"
                ) from exc

            call_kwargs = build_step_kwargs(
                func,
                ctx,
                step.kwargs,
                auto_bind_ctx=auto_bind_ctx,
            )

            try:
                result = func(**call_kwargs)
            except TypeError as exc:
                bound_keys = sorted(
                    call_kwargs.keys(),
                    key=lambda key: (str(key), type(key).__qualname__),
                )
                raise DominoExecutionError(
                    f"Workflow step '{step_name}' failed while executing "
                    f"'{step.callable_spec}' with bound kwargs keys {bound_keys} "
                    f"(auto_bind_ctx={auto_bind_ctx}): {exc}"
                ) from exc
            except Exception as exc:
                raise DominoExecutionError(
                    f"Workflow step '{step_name}' failed while executing "
                    f"'{step.callable_spec}'."
                ) from exc

            _store_validated_result(ctx, str(step_name), result, step.return_key)
            logger.info(
                "Finish step %s (%.2fs).",
                step_name,
                time.perf_counter() - step_start,
            )

        logger.info(
            "Finished workflow (%d steps, %.2fs).",
            len(workflow),
            time.perf_counter() - workflow_start,
        )

    return ctx


def validate(cfg: DictConfig | Mapping[str, Any]) -> list[str]:
    config = _to_container(cfg)
    _parse_objective_spec(cfg, isolate_dictconfig_cache=True)
    ctx: dict[str, Any] = {}
    step_state: dict[str, Any] = {"step_name": None}

    with _scoped_resolvers(
        ctx=ctx,
        step_state=step_state,
        validate_only=True,
    ) as (
        ctx_resolver_name,
        callable_resolver_name,
        placeholder_marker,
        scoped_load_errors,
    ):
        _parse_initial_config(
            cfg,
            config,
            callable_resolver_name=callable_resolver_name,
            isolate_dictconfig_cache=True,
            scoped_load_errors=scoped_load_errors,
        )
        runtime_cfg = _build_runtime_config(
            config,
            ctx_resolver_name=ctx_resolver_name,
            callable_resolver_name=callable_resolver_name,
            scoped_load_errors=scoped_load_errors,
        )
        workflow = _workflow(runtime_cfg, scoped_load_errors=scoped_load_errors)
        validated_steps: list[str] = []

        for step_name in workflow:
            step_state["step_name"] = step_name
            step = _resolve_step(
                runtime_cfg,
                step_name,
                validate_only=True,
                placeholder_marker=placeholder_marker,
                scoped_load_errors=scoped_load_errors,
            )
            _validate_step_callable_spec(
                step.callable_spec,
                placeholder_marker=placeholder_marker,
                step_name=step_name,
            )
            validated_steps.append(str(step_name))

        return validated_steps


def resolve_objective(
    cfg: DictConfig | Mapping[str, Any],
    ctx: Mapping[str, Any],
) -> Any:
    _ensure_config_mapping(cfg)
    if not isinstance(ctx, Mapping) or (
        isinstance(ctx, DictConfig)
        and (ctx._is_none() or ctx._is_missing() or ctx._is_interpolation())
    ):
        raise DominoConfigError(
            "Config objective resolution requires ctx to be a mapping."
        )

    spec = _parse_objective_spec(cfg, isolate_dictconfig_cache=False)
    if spec is None:
        return None
    if not spec.is_sequence:
        return _select_objective_value(ctx, spec.paths[0])
    return tuple(_select_objective_value(ctx, parts) for parts in spec.paths)


def _extract_scoped_load_error(
    exc: BaseException,
    scoped_load_errors: Sequence[DominoLoadError],
) -> DominoLoadError | None:
    if not scoped_load_errors:
        return None
    scoped_ids = {id(err) for err in scoped_load_errors}
    stack: list[BaseException] = [exc]
    visited: set[int] = set()
    while stack:
        current = stack.pop()
        current_id = id(current)
        if current_id in visited:
            continue
        visited.add(current_id)
        if isinstance(current, DominoLoadError) and current_id in scoped_ids:
            return current
        if current.__context__ is not None:
            stack.append(current.__context__)
        if current.__cause__ is not None:
            stack.append(current.__cause__)
    return None


def _raise_omegaconf_error(
    exc: OmegaConfBaseException,
    message: str,
    *,
    scoped_load_errors: Sequence[DominoLoadError],
) -> NoReturn:
    load_error = _extract_scoped_load_error(exc, scoped_load_errors)
    if load_error is not None:
        raise load_error from load_error.__cause__
    raise DominoConfigError(message) from exc


def _validate_ctx_path_syntax(path: str, label: str) -> tuple[str, ...]:
    parts = tuple(path.split("."))
    if not path or any(not part for part in parts):
        raise DominoConfigError(
            f"{label} references invalid context path 'ctx.{path}'."
        )
    return parts


def _validate_ctx_callable_syntax(spec: str, step_name: Any) -> None:
    if ":" not in spec:
        raise DominoLoadError(
            f"Workflow step '{step_name}' has invalid callable spec '{spec}': "
            "must use 'ctx:object.method' format."
        )

    namespace, target_name = spec.split(":", 1)
    if namespace != "ctx" or not target_name:
        raise DominoLoadError(
            f"Workflow step '{step_name}' has invalid callable spec '{spec}': "
            "must use 'ctx:object.method' format."
        )

    if any(not part for part in target_name.split(".")):
        raise DominoLoadError(
            f"Workflow step '{step_name}' has invalid callable spec '{spec}': "
            "must use 'ctx:object.method' format."
        )


def _validate_step_callable_spec(
    spec: str,
    *,
    placeholder_marker: str,
    step_name: Any,
) -> Callable[..., Any] | None:
    if spec == placeholder_marker:
        return None

    if spec.startswith("ctx:"):
        _validate_ctx_callable_syntax(spec, step_name)
        return None

    if placeholder_marker in spec:
        if ":" in spec:
            module_part, target_part = spec.split(":", 1)
            if (
                not module_part
                or not target_part
                or any(not part for part in target_part.split("."))
            ):
                raise DominoLoadError(
                    f"Workflow step '{step_name}' has invalid callable spec '{spec}': "
                    "must use 'module:target' format."
                )
        return None

    try:
        return resolve_callable(spec, {})
    except DominoLoadError as exc:
        raise DominoLoadError(
            f"Workflow step '{step_name}' failed to load callable '{spec}': {exc}"
        ) from exc


@contextmanager
def _scoped_resolvers(
    *,
    ctx: Mapping[str, Any],
    step_state: Mapping[str, Any],
    validate_only: bool,
) -> Iterator[tuple[str, str, str, list[DominoLoadError]]]:
    scope_id = id(ctx)
    ctx_resolver_name = f"_domino_ctx_{scope_id}"
    callable_resolver_name = f"_domino_callable_{scope_id}"
    placeholder = _CtxPlaceholder(f"__domino_ctx_placeholder_{scope_id}__")
    scoped_load_errors: list[DominoLoadError] = []

    def resolve_ctx_reference(*args: Any) -> Any:
        step_name = step_state["step_name"]
        if not args:
            path = ""
        elif len(args) == 1 and isinstance(args[0], str):
            path = args[0]
        else:
            raw_path = ",".join(str(arg) for arg in args)
            raise DominoConfigError(
                f"Workflow step '{step_name}' references invalid context path "
                f"'ctx.{raw_path}'."
            )

        if validate_only:
            _validate_ctx_path_syntax(path, f"Workflow step '{step_name}'")
            return placeholder
        return _select_ctx_value(ctx, path, step_name)

    def resolve_callable_reference(*args: Any) -> Any:
        step_name = step_state["step_name"]
        try:
            if len(args) != 1 or not isinstance(args[0], str) or not args[0]:
                formatted = ", ".join(repr(arg) for arg in args)
                if step_name is not None:
                    raise DominoLoadError(
                        f"Workflow step '{step_name}' has invalid callable "
                        f"interpolation argument(s): ({formatted})."
                    )
                raise DominoLoadError(
                    f"Invalid callable interpolation argument(s): ({formatted})."
                )

            spec = args[0]
            if step_name is None:
                if spec.startswith("ctx:"):
                    raise DominoLoadError(
                        f"Callable spec '{spec}' cannot reference runtime ctx "
                        "in initial ctx."
                    )
                return resolve_callable(spec, {})

            if validate_only:
                resolved = _validate_step_callable_spec(
                    spec,
                    placeholder_marker=str(placeholder),
                    step_name=step_name,
                )
                return _noop_callable if resolved is None else resolved

            try:
                return resolve_callable(spec, ctx)
            except DominoLoadError as exc:
                raise DominoLoadError(
                    f"Workflow step '{step_name}' failed to load callable "
                    f"'{spec}': {exc}"
                ) from exc
        except DominoLoadError as exc:
            scoped_load_errors.append(exc)
            raise

    registered: list[str] = []
    try:
        OmegaConf.register_new_resolver(
            ctx_resolver_name,
            resolve_ctx_reference,
            replace=False,
            use_cache=False,
        )
        registered.append(ctx_resolver_name)
        OmegaConf.register_new_resolver(
            callable_resolver_name,
            resolve_callable_reference,
            replace=False,
            use_cache=False,
        )
        registered.append(callable_resolver_name)
        yield (
            ctx_resolver_name,
            callable_resolver_name,
            str(placeholder),
            scoped_load_errors,
        )
    finally:
        for name in registered:
            OmegaConf.clear_resolver(name)


def _is_omegaconf_string(value: Any) -> bool:
    return isinstance(value, str) and ("${" in value or value == "???")


def _rewritten_callable_pattern(callable_resolver_name: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\\)((?:\\\\)*)\$\{{{re.escape(callable_resolver_name)}:")


def _resolve_oc_node(node: Any) -> Any:
    if OmegaConf.is_config(node):
        return OmegaConf.to_container(node, resolve=True, throw_on_missing=True)
    return node


def _resolve_plain_oc_node_with_pattern(
    node: Any,
    rewritten_pattern: re.Pattern[str],
    scoped_load_errors: Sequence[DominoLoadError],
) -> Any:
    if not OmegaConf.is_config(node):
        return node
    if node._is_none():
        return None
    if node._is_missing():
        return "???"
    if node._is_interpolation():
        return node._value()

    if isinstance(node, DictConfig):
        resolved_dict: dict[Any, Any] = {}
        for key in node.keys():
            child = node._get_node(key, validate_access=False)
            if child is None or child._is_none():
                resolved_dict[key] = None
            elif child._is_missing():
                resolved_dict[key] = "???"
            elif child._is_interpolation():
                raw = child._value()
                if isinstance(raw, str) and rewritten_pattern.search(raw) is not None:
                    try:
                        resolved_child = node[key]
                    except OmegaConfBaseException as exc:
                        _raise_omegaconf_error(
                            exc,
                            f"Config ctx failed to resolve: {exc}",
                            scoped_load_errors=scoped_load_errors,
                        )
                    resolved_dict[key] = _resolve_plain_oc_node_with_pattern(
                        resolved_child,
                        rewritten_pattern,
                        scoped_load_errors,
                    )
                else:
                    resolved_dict[key] = raw
            elif isinstance(child, (DictConfig, ListConfig)):
                resolved_dict[key] = _resolve_plain_oc_node_with_pattern(
                    child,
                    rewritten_pattern,
                    scoped_load_errors,
                )
            else:
                resolved_dict[key] = child._value()
        return resolved_dict

    if isinstance(node, ListConfig):
        resolved_list: list[Any] = []
        for index in range(len(node)):
            child = node._get_node(index, validate_access=False)
            if child is None or child._is_none():
                resolved_list.append(None)
            elif child._is_missing():
                resolved_list.append("???")
            elif child._is_interpolation():
                raw = child._value()
                if isinstance(raw, str) and rewritten_pattern.search(raw) is not None:
                    try:
                        resolved_child = node[index]
                    except OmegaConfBaseException as exc:
                        _raise_omegaconf_error(
                            exc,
                            f"Config ctx failed to resolve: {exc}",
                            scoped_load_errors=scoped_load_errors,
                        )
                    resolved_list.append(
                        _resolve_plain_oc_node_with_pattern(
                            resolved_child,
                            rewritten_pattern,
                            scoped_load_errors,
                        )
                    )
                else:
                    resolved_list.append(raw)
            elif isinstance(child, (DictConfig, ListConfig)):
                resolved_list.append(
                    _resolve_plain_oc_node_with_pattern(
                        child,
                        rewritten_pattern,
                        scoped_load_errors,
                    )
                )
            else:
                resolved_list.append(child._value())
        return resolved_list

    return OmegaConf.to_container(node, resolve=False)


def _resolve_plain_oc_node(
    node: Any,
    callable_resolver_name: str,
    scoped_load_errors: Sequence[DominoLoadError],
) -> Any:
    if not OmegaConf.is_config(node):
        return node
    return _resolve_plain_oc_node_with_pattern(
        node,
        _rewritten_callable_pattern(callable_resolver_name),
        scoped_load_errors,
    )


def _find_oc_root_and_path(node: Any) -> tuple[Any, list[Any]]:
    parts: list[Any] = []
    cur: Any = node
    while cur._parent is not None:
        parts.append(cur._key())
        cur = cur._parent
    parts.reverse()
    return cur, parts


def _clone_oc_root(oc_root: Any) -> Any:
    cache = oc_root._metadata.resolver_cache
    cloned_cache: defaultdict[Any, dict[Any, Any]] = defaultdict(
        dict,
        {key: dict(entries) for key, entries in cache.items()},
    )
    memo: dict[int, Any] = {id(cache): cloned_cache}
    return copy.deepcopy(oc_root, memo)


def _walk_oc_path(oc_root: Any, path: list[Any]) -> Any:
    current = oc_root
    for part in path:
        current = current._get_node(part, validate_access=False)
    return current


def _source_plain_mapping_at_node_path(
    config: Mapping[str, Any],
    oc: Any,
    node: DictConfig,
) -> Mapping[str, Any] | None:
    parts: list[Any] = []
    cur: Any = node
    while cur is not None and cur._parent is not None:
        parts.append(cur._key())
        cur = cur._parent
    if not parts or cur is not oc:
        return None

    parts.reverse()
    target: Any = config
    for part in parts:
        if isinstance(target, (DictConfig, ListConfig)):
            return None
        if isinstance(target, Mapping):
            if part not in target:
                return None
            target = target[part]
        elif isinstance(target, (list, tuple)) and isinstance(part, int):
            if not (-len(target) <= part < len(target)):
                return None
            target = target[part]
        else:
            return None

    if isinstance(target, Mapping) and not isinstance(target, DictConfig):
        return target
    return None


def _child_getter(
    get_container: Callable[[], Any],
    key: Any,
) -> Callable[[], Any]:
    return lambda: get_container()[key]


def _resolve_nested_plain_callables(
    value: Any,
    get_node: Callable[[], Any],
    callable_resolver_name: str,
    scoped_load_errors: Sequence[DominoLoadError],
) -> Any:
    if isinstance(value, str):
        if _CALLABLE_INTERPOLATION_PATTERN.search(value) is not None:
            try:
                resolved = get_node()
            except OmegaConfBaseException as exc:
                _raise_omegaconf_error(
                    exc,
                    f"Config ctx failed to resolve: {exc}",
                    scoped_load_errors=scoped_load_errors,
                )
            return _resolve_plain_oc_node(
                resolved,
                callable_resolver_name,
                scoped_load_errors,
            )
        return value

    if isinstance(value, dict):
        changed = False
        resolved_dict: dict[Any, Any] = {}
        for key, item in value.items():
            resolved_item = _resolve_nested_plain_callables(
                item,
                _child_getter(get_node, key),
                callable_resolver_name,
                scoped_load_errors,
            )
            if resolved_item is not item:
                changed = True
            resolved_dict[key] = resolved_item
        return resolved_dict if changed else value

    if isinstance(value, list):
        changed = False
        resolved_list: list[Any] = []
        for index, item in enumerate(value):
            resolved_item = _resolve_nested_plain_callables(
                item,
                _child_getter(get_node, index),
                callable_resolver_name,
                scoped_load_errors,
            )
            if resolved_item is not item:
                changed = True
            resolved_list.append(resolved_item)
        return resolved_list if changed else value

    if isinstance(value, tuple):
        changed = False
        resolved_tuple: list[Any] = []
        for index, item in enumerate(value):
            resolved_item = _resolve_nested_plain_callables(
                item,
                _child_getter(get_node, index),
                callable_resolver_name,
                scoped_load_errors,
            )
            if resolved_item is not item:
                changed = True
            resolved_tuple.append(resolved_item)
        return tuple(resolved_tuple) if changed else value

    return value


def _resolve_shallow_entries(
    source: Mapping[str, Any],
    get_oc_node: Callable[[], Any],
    callable_resolver_name: str,
    scoped_load_errors: Sequence[DominoLoadError],
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in source.items():
        if _is_omegaconf_string(value):
            try:
                resolved_value = get_oc_node()[key]
            except OmegaConfBaseException as exc:
                _raise_omegaconf_error(
                    exc,
                    f"Config ctx failed to resolve: {exc}",
                    scoped_load_errors=scoped_load_errors,
                )
            result[key] = _resolve_plain_oc_node(
                resolved_value,
                callable_resolver_name,
                scoped_load_errors,
            )
        elif isinstance(value, (dict, list, tuple)):
            result[key] = _resolve_nested_plain_callables(
                value,
                _child_getter(get_oc_node, key),
                callable_resolver_name,
                scoped_load_errors,
            )
        else:
            result[key] = value
    return result


def _parse_initial_config(
    cfg: DictConfig | Mapping[str, Any],
    config: Mapping[str, Any],
    *,
    callable_resolver_name: str,
    isolate_dictconfig_cache: bool,
    scoped_load_errors: Sequence[DominoLoadError],
) -> tuple[dict[str, Any], bool]:
    if isinstance(cfg, DictConfig):
        oc_root, path = _find_oc_root_and_path(cfg)
        has_callable = _contains_oc_interpolation(
            oc_root,
            include_ctx=False,
            include_callable=True,
        )
        if has_callable or isolate_dictconfig_cache:
            copied_root = _clone_oc_root(oc_root)
            if has_callable:
                _rewrite_oc_interpolations_inplace(
                    copied_root,
                    ctx_resolver_name=None,
                    callable_resolver_name=callable_resolver_name,
                )
            working_cfg = _walk_oc_path(copied_root, path)
        else:
            working_cfg = cfg

        ctx: dict[str, Any] = {}
        if "ctx" in working_cfg.keys():
            try:
                raw_ctx = working_cfg["ctx"]
                resolved_ctx = (
                    _resolve_oc_node(raw_ctx) if raw_ctx is not None else None
                )
            except OmegaConfBaseException as exc:
                _raise_omegaconf_error(
                    exc,
                    f"Config ctx failed to resolve: {exc}",
                    scoped_load_errors=scoped_load_errors,
                )
            if resolved_ctx is not None:
                if not isinstance(resolved_ctx, Mapping):
                    raise DominoConfigError(
                        "Config ctx must be a mapping when provided."
                    )
                ctx = dict(resolved_ctx)

        auto_bind: Any = True
        if "auto_bind_ctx" in working_cfg.keys():
            try:
                auto_bind = working_cfg["auto_bind_ctx"]
            except OmegaConfBaseException as exc:
                _raise_omegaconf_error(
                    exc,
                    f"Config auto_bind_ctx failed to resolve: {exc}",
                    scoped_load_errors=scoped_load_errors,
                )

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
            rewritten_input = _rewrite_interpolations(
                oc_input,
                ctx_resolver_name=None,
                callable_resolver_name=callable_resolver_name,
                preserve_non_dict_mappings=True,
            )
            try:
                oc = OmegaConf.create(rewritten_input, flags={"allow_objects": True})
            except OmegaConfBaseException as exc:
                _raise_omegaconf_error(
                    exc,
                    f"Config failed to resolve: {exc}",
                    scoped_load_errors=scoped_load_errors,
                )
        return oc

    ctx = {}
    raw_ctx = config["ctx"] if "ctx" in config else None
    if raw_ctx is None:
        ctx = {}
    elif isinstance(raw_ctx, DictConfig):
        try:
            resolved_dc = _resolve_oc_node(_get_oc()["ctx"])
        except OmegaConfBaseException as exc:
            _raise_omegaconf_error(
                exc,
                f"Config ctx failed to resolve: {exc}",
                scoped_load_errors=scoped_load_errors,
            )
        if not isinstance(resolved_dc, Mapping):
            raise DominoConfigError("Config ctx must be a mapping when provided.")
        ctx = dict(resolved_dc)
    elif isinstance(raw_ctx, Mapping):
        ctx = _resolve_shallow_entries(
            raw_ctx,
            lambda: _get_oc()["ctx"],
            callable_resolver_name,
            scoped_load_errors,
        )
    elif _is_omegaconf_string(raw_ctx):
        try:
            node = _get_oc()["ctx"]
        except OmegaConfBaseException as exc:
            _raise_omegaconf_error(
                exc,
                f"Config ctx failed to resolve: {exc}",
                scoped_load_errors=scoped_load_errors,
            )
        if node is None:
            ctx = {}
        elif isinstance(node, DictConfig):
            source = _source_plain_mapping_at_node_path(config, _get_oc(), node)
            if source is not None:
                ctx = _resolve_shallow_entries(
                    source,
                    lambda: node,
                    callable_resolver_name,
                    scoped_load_errors,
                )
            else:
                try:
                    resolved_node = _resolve_oc_node(node)
                except OmegaConfBaseException as exc:
                    _raise_omegaconf_error(
                        exc,
                        f"Config ctx failed to resolve: {exc}",
                        scoped_load_errors=scoped_load_errors,
                    )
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
            _raise_omegaconf_error(
                exc,
                f"Config auto_bind_ctx failed to resolve: {exc}",
                scoped_load_errors=scoped_load_errors,
            )

    if not isinstance(auto_bind, bool):
        raise DominoConfigError("Config auto_bind_ctx must be a boolean.")

    return ctx, auto_bind


def _workflow(
    runtime_cfg: Any,
    *,
    scoped_load_errors: Sequence[DominoLoadError],
) -> Mapping[Any, Any]:
    if "workflow" not in runtime_cfg.keys():
        raise DominoConfigError("Config must define workflow as a mapping.")

    try:
        workflow = runtime_cfg["workflow"]
    except OmegaConfBaseException as exc:
        _raise_omegaconf_error(
            exc,
            "Config must define workflow as a mapping.",
            scoped_load_errors=scoped_load_errors,
        )

    if not isinstance(workflow, Mapping):
        raise DominoConfigError("Config must define workflow as a mapping.")

    return workflow


def _build_runtime_config(
    config: Mapping[str, Any],
    *,
    ctx_resolver_name: str,
    callable_resolver_name: str,
    scoped_load_errors: Sequence[DominoLoadError],
) -> Any:
    runtime_config = _rewrite_interpolations(
        config,
        ctx_resolver_name=ctx_resolver_name,
        callable_resolver_name=callable_resolver_name,
        preserve_non_dict_mappings=False,
    )
    try:
        return OmegaConf.create(runtime_config, flags={"allow_objects": True})
    except OmegaConfBaseException as exc:
        _raise_omegaconf_error(
            exc,
            f"Config failed to resolve: {exc}",
            scoped_load_errors=scoped_load_errors,
        )


def _resolve_validate_oc_node(node: Any, placeholder_marker: str) -> Any:
    if isinstance(node, DictConfig):
        resolved_dict: dict[Any, Any] = {}
        for key in node.keys():
            child = node._get_node(key, validate_access=False)
            try:
                val = node[key]
            except ValidationError as exc:
                if (
                    child is not None
                    and child._is_interpolation()
                    and placeholder_marker in str(exc)
                ):
                    resolved_dict[key] = _CtxPlaceholder(placeholder_marker)
                    continue
                raise
            resolved_dict[key] = (
                _resolve_validate_oc_node(val, placeholder_marker)
                if isinstance(val, (DictConfig, ListConfig))
                else val
            )
        return resolved_dict

    if isinstance(node, ListConfig):
        resolved_list: list[Any] = []
        for index in range(len(node)):
            child = node._get_node(index, validate_access=False)
            try:
                val = node[index]
            except ValidationError as exc:
                if (
                    child is not None
                    and child._is_interpolation()
                    and placeholder_marker in str(exc)
                ):
                    resolved_list.append(_CtxPlaceholder(placeholder_marker))
                    continue
                raise
            resolved_list.append(
                _resolve_validate_oc_node(val, placeholder_marker)
                if isinstance(val, (DictConfig, ListConfig))
                else val
            )
        return resolved_list

    return node


def _resolve_step(
    runtime_cfg: Any,
    step_name: Any,
    *,
    validate_only: bool = False,
    placeholder_marker: str | None = None,
    scoped_load_errors: Sequence[DominoLoadError],
) -> _StepSpec:
    try:
        raw_step = runtime_cfg["workflow"][step_name]
    except OmegaConfBaseException as exc:
        _raise_omegaconf_error(
            exc,
            f"Workflow step '{step_name}' failed to resolve configuration: {exc}",
            scoped_load_errors=scoped_load_errors,
        )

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
            if validate_only and placeholder_marker is not None:
                resolved_obj = _resolve_validate_oc_node(
                    raw_step,
                    placeholder_marker,
                )
            else:
                resolved_obj = OmegaConf.to_container(
                    raw_step,
                    resolve=True,
                    throw_on_missing=True,
                )
        except OmegaConfBaseException as exc:
            _raise_omegaconf_error(
                exc,
                f"Workflow step '{step_name}' failed to resolve configuration: {exc}",
                scoped_load_errors=scoped_load_errors,
            )
        if not isinstance(resolved_obj, Mapping):
            raise DominoConfigError(f"Workflow step '{step_name}' must be a mapping.")
        resolved: Mapping[Any, Any] = resolved_obj
    else:
        resolved = dict(raw_step)

    callable_spec = resolved.get("callable")
    if not isinstance(callable_spec, str) or not callable_spec:
        raise DominoConfigError(f"Workflow step '{step_name}' must define callable.")

    raw_kwargs = resolved.get("kwargs")
    if raw_kwargs is None or (
        validate_only and isinstance(raw_kwargs, _CtxPlaceholder)
    ):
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


def _matches_interpolation(
    value: Any,
    *,
    include_ctx: bool,
    include_callable: bool,
) -> bool:
    if not isinstance(value, str):
        return False
    if include_callable and _CALLABLE_INTERPOLATION_PATTERN.search(value) is not None:
        return True
    if include_ctx and _CTX_INTERPOLATION_PATTERN.search(value) is not None:
        return True
    return False


def _rewrite_string(
    value: str,
    *,
    ctx_resolver_name: str | None,
    callable_resolver_name: str | None,
) -> str:
    rewritten = value
    if callable_resolver_name is not None:
        rewritten = _CALLABLE_INTERPOLATION_PATTERN.sub(
            lambda match: f"{match.group(1)}${{{callable_resolver_name}:",
            rewritten,
        )
    if ctx_resolver_name is not None:
        rewritten = _CTX_INTERPOLATION_PATTERN.sub(
            lambda match: f"{match.group(1)}${{{ctx_resolver_name}:{match.group(2)}}}",
            rewritten,
        )
    return rewritten


def _contains_oc_interpolation(
    node: Any,
    *,
    include_ctx: bool,
    include_callable: bool,
) -> bool:
    if node is None or node._is_none() or node._is_missing():
        return False
    if node._is_interpolation():
        return _matches_interpolation(
            node._value(),
            include_ctx=include_ctx,
            include_callable=include_callable,
        )
    if isinstance(node, DictConfig):
        return any(
            _contains_oc_interpolation(
                node._get_node(key, validate_access=False),
                include_ctx=include_ctx,
                include_callable=include_callable,
            )
            for key in node.keys()
        )
    if isinstance(node, ListConfig):
        return any(
            _contains_oc_interpolation(
                node._get_node(index, validate_access=False),
                include_ctx=include_ctx,
                include_callable=include_callable,
            )
            for index in range(len(node))
        )
    return _matches_interpolation(
        node._value(),
        include_ctx=include_ctx,
        include_callable=include_callable,
    )


def _rewrite_oc_interpolations_inplace(
    node: Any,
    *,
    ctx_resolver_name: str | None,
    callable_resolver_name: str | None,
) -> None:
    if (
        node is None
        or node._is_none()
        or node._is_missing()
        or node._is_interpolation()
    ):
        return

    include_ctx = ctx_resolver_name is not None
    include_callable = callable_resolver_name is not None

    if isinstance(node, DictConfig):
        for key in list(node.keys()):
            child = node._get_node(key, validate_access=False)
            if child is None or child._is_none() or child._is_missing():
                continue
            if not child._is_interpolation() and isinstance(
                child, (DictConfig, ListConfig)
            ):
                _rewrite_oc_interpolations_inplace(
                    child,
                    ctx_resolver_name=ctx_resolver_name,
                    callable_resolver_name=callable_resolver_name,
                )
                continue
            raw = child._value()
            if _matches_interpolation(
                raw,
                include_ctx=include_ctx,
                include_callable=include_callable,
            ):
                rewritten = _rewrite_string(
                    raw,
                    ctx_resolver_name=ctx_resolver_name,
                    callable_resolver_name=callable_resolver_name,
                )
                with read_write(node), open_dict(node), read_write(child):
                    node[key] = rewritten
        return

    if isinstance(node, ListConfig):
        for index in range(len(node)):
            child = node._get_node(index, validate_access=False)
            if child is None or child._is_none() or child._is_missing():
                continue
            if not child._is_interpolation() and isinstance(
                child, (DictConfig, ListConfig)
            ):
                _rewrite_oc_interpolations_inplace(
                    child,
                    ctx_resolver_name=ctx_resolver_name,
                    callable_resolver_name=callable_resolver_name,
                )
                continue
            raw = child._value()
            if _matches_interpolation(
                raw,
                include_ctx=include_ctx,
                include_callable=include_callable,
            ):
                rewritten = _rewrite_string(
                    raw,
                    ctx_resolver_name=ctx_resolver_name,
                    callable_resolver_name=callable_resolver_name,
                )
                with read_write(node), read_write(child):
                    node[index] = rewritten


def _contains_ctx_interpolation(value: Any) -> bool:
    if isinstance(value, str):
        return _CTX_INTERPOLATION_PATTERN.search(value) is not None
    if isinstance(value, Mapping):
        return any(_contains_ctx_interpolation(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_ctx_interpolation(item) for item in value)
    return False


def _rewrite_interpolations(
    value: Any,
    *,
    ctx_resolver_name: str | None,
    callable_resolver_name: str | None,
    preserve_non_dict_mappings: bool,
) -> Any:
    if isinstance(value, str):
        return _rewrite_string(
            value,
            ctx_resolver_name=ctx_resolver_name,
            callable_resolver_name=callable_resolver_name,
        )

    if isinstance(value, (DictConfig, ListConfig)):
        include_ctx = ctx_resolver_name is not None
        include_callable = callable_resolver_name is not None
        if value._is_interpolation():
            raw = value._value()
            if _matches_interpolation(
                raw,
                include_ctx=include_ctx,
                include_callable=include_callable,
            ):
                return _rewrite_string(
                    raw,
                    ctx_resolver_name=ctx_resolver_name,
                    callable_resolver_name=callable_resolver_name,
                )
            return value
        if include_ctx:
            raw = OmegaConf.to_container(value, resolve=False)
            if _contains_ctx_interpolation(raw):
                return _rewrite_interpolations(
                    raw,
                    ctx_resolver_name=ctx_resolver_name,
                    callable_resolver_name=callable_resolver_name,
                    preserve_non_dict_mappings=preserve_non_dict_mappings,
                )
        if include_callable and _contains_oc_interpolation(
            value,
            include_ctx=False,
            include_callable=True,
        ):
            oc_root, path = _find_oc_root_and_path(value)
            copied_root = _clone_oc_root(oc_root)
            copied_node = _walk_oc_path(copied_root, path)
            _rewrite_oc_interpolations_inplace(
                copied_node,
                ctx_resolver_name=ctx_resolver_name,
                callable_resolver_name=callable_resolver_name,
            )
            return copied_node
        return value

    if (
        isinstance(value, dict)
        if preserve_non_dict_mappings
        else isinstance(value, Mapping)
    ):
        return {
            key: _rewrite_interpolations(
                item,
                ctx_resolver_name=ctx_resolver_name,
                callable_resolver_name=callable_resolver_name,
                preserve_non_dict_mappings=preserve_non_dict_mappings,
            )
            for key, item in value.items()
        }

    if isinstance(value, list):
        return [
            _rewrite_interpolations(
                item,
                ctx_resolver_name=ctx_resolver_name,
                callable_resolver_name=callable_resolver_name,
                preserve_non_dict_mappings=preserve_non_dict_mappings,
            )
            for item in value
        ]

    if isinstance(value, tuple):
        return tuple(
            _rewrite_interpolations(
                item,
                ctx_resolver_name=ctx_resolver_name,
                callable_resolver_name=callable_resolver_name,
                preserve_non_dict_mappings=preserve_non_dict_mappings,
            )
            for item in value
        )

    return value


def _select_ctx_value(
    ctx: Mapping[str, Any],
    path: str,
    step_name: Any,
) -> Any:
    parts = _validate_ctx_path_syntax(path, f"Workflow step '{step_name}'")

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


def _select_objective_value(
    ctx: Mapping[str, Any],
    parts: tuple[str, ...],
) -> Any:
    def _missing(kind: str, path: str) -> DominoConfigError:
        return DominoConfigError(
            f"{_OBJECTIVE_SUBJECT} references missing context {kind} 'ctx.{path}'."
        )

    current: Any = ctx
    resolved_path: list[str] = []
    for part in parts:
        candidate = ".".join([*resolved_path, part])
        if isinstance(current, DictConfig):
            if part not in current.keys():
                raise _missing("key", candidate)
            try:
                current = current[part]
            except MissingMandatoryValue as exc:
                raise _missing("key", candidate) from exc
            except OmegaConfBaseException as exc:
                raise DominoConfigError(
                    f"{_OBJECTIVE_SUBJECT} failed to resolve context key "
                    f"'ctx.{candidate}': {exc}"
                ) from exc
        elif isinstance(current, Mapping):
            try:
                current = current[part]
            except KeyError as exc:
                raise _missing("key", candidate) from exc
        elif isinstance(current, ListConfig):
            try:
                current = (
                    current[int(part)] if part.isdecimal() else getattr(current, part)
                )
            except (IndexError, MissingMandatoryValue) as exc:
                raise _missing("index", candidate) from exc
            except AttributeError as exc:
                raise _missing("attribute", candidate) from exc
            except OmegaConfBaseException as exc:
                raise DominoConfigError(
                    f"{_OBJECTIVE_SUBJECT} failed to resolve context index "
                    f"'ctx.{candidate}': {exc}"
                ) from exc
        elif isinstance(current, (list, tuple)) and part.isdecimal():
            try:
                current = current[int(part)]
            except IndexError as exc:
                raise _missing("index", candidate) from exc
        else:
            try:
                current = getattr(current, part)
            except AttributeError as exc:
                raise _missing("attribute", candidate) from exc
        resolved_path.append(part)
    return current


def _ensure_config_mapping(cfg: DictConfig | Mapping[str, Any]) -> None:
    if isinstance(cfg, DictConfig):
        if cfg._is_none() or cfg._is_missing() or cfg._is_interpolation():
            raise DominoConfigError("Config must be a mapping.")
    elif not isinstance(cfg, Mapping):
        raise DominoConfigError("Config must be a mapping.")


@contextmanager
def _scoped_objective_reject_resolvers() -> Iterator[
    tuple[str, str, list[DominoConfigError]]
]:
    reject_errors: list[DominoConfigError] = []
    scope_id = id(reject_errors)
    ctx_name = f"_domino_ctx_obj_{scope_id}"
    callable_name = f"_domino_callable_obj_{scope_id}"

    def _make_rejector(prefix: str) -> Callable[..., NoReturn]:
        def _reject(*args: Any) -> NoReturn:
            raw = ",".join(str(arg) for arg in args)
            err = DominoConfigError(
                f"{_OBJECTIVE_SUBJECT} cannot use runtime interpolation "
                f"'${{{prefix}{raw}}}'."
            )
            reject_errors.append(err)
            raise err

        return _reject

    registered: list[str] = []
    try:
        for name, prefix in ((ctx_name, "ctx."), (callable_name, "callable:")):
            OmegaConf.register_new_resolver(
                name, _make_rejector(prefix), replace=False, use_cache=False
            )
            registered.append(name)
        yield (ctx_name, callable_name, reject_errors)
    finally:
        for name in registered:
            OmegaConf.clear_resolver(name)


def _raise_objective_oc_error(
    exc: OmegaConfBaseException,
    reject_errors: Sequence[DominoConfigError],
) -> NoReturn:
    if reject_errors:
        raise reject_errors[0] from exc
    raise DominoConfigError(f"{_OBJECTIVE_SUBJECT} failed to resolve: {exc}") from exc


def _is_objective_sequence(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(
        value, _DISALLOWED_OBJECTIVE_SEQUENCES
    )


def _sequence_needs_oc(seq: Sequence[Any]) -> bool:
    if isinstance(seq, ListConfig):
        return any(
            child is not None and (child._is_interpolation() or child._is_missing())
            for child in (
                seq._get_node(index, validate_access=False) for index in range(len(seq))
            )
        )
    return any(
        _is_omegaconf_string(item)
        or (
            OmegaConf.is_config(item)
            and (item._is_interpolation() or item._is_missing())
        )
        for item in seq
    )


def _extract_interpolation_tokens(text: str) -> Iterator[str]:
    idx, length = 0, len(text)
    while (start := text.find("${", idx)) != -1:
        pos = start - 1
        while pos >= 0 and text[pos] == "\\":
            pos -= 1
        if (start - 1 - pos) % 2 == 1:
            idx = start + 2
            continue
        depth, cursor = 1, start + 2
        while cursor < length and depth > 0:
            ch = text[cursor]
            if ch == "\\" and cursor + 1 < length:
                cursor += 2
                continue
            depth += (ch == "{") - (ch == "}")
            cursor += 1
        if depth != 0:
            idx = start + 2
            continue
        for chunk in _INTERP_TOKEN_SPLIT.split(text[start + 2 : cursor - 1]):
            if token := chunk.strip():
                yield token
                for sub in token.split():
                    if sub != token:
                        yield sub
        idx = cursor


def _collect_referenced_tokens(value: Any, tokens: set[str]) -> None:
    if isinstance(value, str):
        if "${" in value:
            tokens.update(_extract_interpolation_tokens(value))
    elif isinstance(value, (DictConfig, ListConfig)):
        if value._is_none() or value._is_missing():
            return
        if value._is_interpolation():
            _collect_referenced_tokens(value._value(), tokens)
            return
        keys: Any = value.keys() if isinstance(value, DictConfig) else range(len(value))
        for key in keys:
            child = value._get_node(key, validate_access=False)
            if child is not None and not child._is_none() and not child._is_missing():
                _collect_referenced_tokens(
                    child
                    if isinstance(child, (DictConfig, ListConfig))
                    else child._value(),
                    tokens,
                )
    elif isinstance(value, Mapping):
        for item in value.values():
            _collect_referenced_tokens(item, tokens)
    elif _is_objective_sequence(value):
        for item in value:
            _collect_referenced_tokens(item, tokens)


def _normalize_plain_objective_value(
    value: Any,
    ctx_resolver_name: str,
    callable_resolver_name: str,
) -> Any:
    if isinstance(value, str):
        return _rewrite_string(
            value,
            ctx_resolver_name=ctx_resolver_name,
            callable_resolver_name=callable_resolver_name,
        )
    if isinstance(value, (DictConfig, ListConfig)):
        return _rewrite_interpolations(
            value,
            ctx_resolver_name=ctx_resolver_name,
            callable_resolver_name=callable_resolver_name,
            preserve_non_dict_mappings=False,
        )
    if isinstance(value, Mapping):
        if not isinstance(value, dict) and any(
            not isinstance(key, _OMEGACONF_KEY_TYPES) for key in value.keys()
        ):
            return value
        return {
            key: _normalize_plain_objective_value(
                item, ctx_resolver_name, callable_resolver_name
            )
            for key, item in value.items()
        }
    if _is_objective_sequence(value):
        return [
            _normalize_plain_objective_value(
                item, ctx_resolver_name, callable_resolver_name
            )
            for item in value
        ]
    return value


def _resolve_plain_mapping_objective(cfg: Mapping[str, Any]) -> Any:
    if "objective" not in cfg:
        return None
    raw = cfg["objective"]
    if raw is None:
        return None
    if isinstance(raw, str):
        if raw == "???":
            raise DominoConfigError("Config objective cannot be missing ('???').")
        if not _is_omegaconf_string(raw):
            return raw
    elif isinstance(raw, (DictConfig, ListConfig)):
        if raw._is_none():
            return None
        if raw._is_missing():
            raise DominoConfigError("Config objective cannot be missing ('???').")
        if not raw._is_interpolation():
            if isinstance(raw, DictConfig):
                return raw
            if not _sequence_needs_oc(raw):
                return OmegaConf.to_container(raw, resolve=False)
    elif _is_objective_sequence(raw):
        if not _sequence_needs_oc(raw):
            return list(raw)
    else:
        return raw

    with _scoped_objective_reject_resolvers() as (
        ctx_name,
        callable_name,
        reject_errors,
    ):
        norm_obj = _normalize_plain_objective_value(raw, ctx_name, callable_name)
        oc_input: dict[Any, Any] = {"objective": norm_obj}
        frontier: list[Any] = [norm_obj]
        while frontier:
            tokens: set[str] = set()
            for item in frontier:
                _collect_referenced_tokens(item, tokens)
            frontier = []
            for token in tokens:
                if token not in oc_input and token in cfg:
                    norm_dep = _normalize_plain_objective_value(
                        cfg[token], ctx_name, callable_name
                    )
                    oc_input[token] = norm_dep
                    frontier.append(norm_dep)

        try:
            oc = OmegaConf.create(oc_input, flags={"allow_objects": True})
            resolved = oc["objective"]
            if isinstance(resolved, ListConfig):
                resolved = OmegaConf.to_container(
                    resolved, resolve=True, throw_on_missing=True
                )
        except OmegaConfBaseException as exc:
            _raise_objective_oc_error(exc, reject_errors)
        if reject_errors:
            raise reject_errors[0]
        return resolved


def _resolve_dictconfig_sequence_in_scope(
    *,
    working_root: Any,
    cfg_path: list[Any],
    target_node: Any,
    raw_seq: Sequence[Any],
    already_cloned: bool,
    ctx_resolver_name: str,
    callable_resolver_name: str,
) -> Any:
    target_path = [*cfg_path, "objective"]
    if isinstance(target_node._parent, (DictConfig, ListConfig)):
        deref_root, deref_path = _find_oc_root_and_path(target_node)
        if deref_root is working_root and deref_path:
            target_path = deref_path

    if not already_cloned:
        working_root = _clone_oc_root(working_root)

    rewritten_items = [
        _rewrite_interpolations(
            item,
            ctx_resolver_name=ctx_resolver_name,
            callable_resolver_name=callable_resolver_name,
            preserve_non_dict_mappings=False,
        )
        for item in raw_seq
    ]
    target_parent = _walk_oc_path(working_root, target_path[:-1])
    target_key = target_path[-1]
    node_to_replace = target_parent._get_node(target_key, validate_access=False)
    with (
        read_write(target_parent),
        open_dict(target_parent),
        read_write(node_to_replace),
    ):
        target_parent[target_key] = rewritten_items
    return OmegaConf.to_container(
        target_parent[target_key], resolve=True, throw_on_missing=True
    )


def _resolve_dictconfig_objective(
    cfg: DictConfig,
    *,
    isolate_dictconfig_cache: bool,
) -> Any:
    if "objective" not in cfg.keys():
        return None
    raw_node = cfg._get_node("objective", validate_access=False)
    if raw_node is None or raw_node._is_none():
        return None
    if raw_node._is_missing():
        raise DominoConfigError("Config objective cannot be missing ('???').")
    if not raw_node._is_interpolation():
        if isinstance(raw_node, DictConfig):
            return raw_node
        if isinstance(raw_node, ListConfig):
            if not _sequence_needs_oc(raw_node):
                return OmegaConf.to_container(raw_node, resolve=False)
        else:
            raw_val = raw_node._value()
            if not (_is_objective_sequence(raw_val) and _sequence_needs_oc(raw_val)):
                return raw_val

    oc_root, cfg_path = _find_oc_root_and_path(cfg)
    has_reserved = _contains_oc_interpolation(
        oc_root, include_ctx=True, include_callable=True
    )
    with _scoped_objective_reject_resolvers() as (
        ctx_name,
        callable_name,
        reject_errors,
    ):
        cloned = isolate_dictconfig_cache or has_reserved
        if cloned:
            working_root = _clone_oc_root(oc_root)
            if has_reserved:
                _rewrite_oc_interpolations_inplace(
                    working_root,
                    ctx_resolver_name=ctx_name,
                    callable_resolver_name=callable_name,
                )
            working_cfg = _walk_oc_path(working_root, cfg_path)
        else:
            working_root, working_cfg = oc_root, cfg

        working_node = working_cfg._get_node("objective", validate_access=False)
        target_node = working_node
        try:
            if working_node._is_interpolation():
                deref = working_node._dereference_node()
                if deref is None or deref._is_none():
                    resolved: Any = None
                elif isinstance(deref, ListConfig):
                    resolved = OmegaConf.to_container(
                        deref, resolve=True, throw_on_missing=True
                    )
                elif isinstance(deref, DictConfig):
                    resolved = deref
                else:
                    target_node, resolved = deref, deref._value()
            elif isinstance(working_node, ListConfig):
                resolved = OmegaConf.to_container(
                    working_node, resolve=True, throw_on_missing=True
                )
            else:
                resolved = working_node._value()

            if (
                not isinstance(resolved, ListConfig)
                and _is_objective_sequence(resolved)
                and _sequence_needs_oc(resolved)
            ):
                resolved = _resolve_dictconfig_sequence_in_scope(
                    working_root=working_root,
                    cfg_path=cfg_path,
                    target_node=target_node,
                    raw_seq=resolved,
                    already_cloned=cloned,
                    ctx_resolver_name=ctx_name,
                    callable_resolver_name=callable_name,
                )
        except OmegaConfBaseException as exc:
            _raise_objective_oc_error(exc, reject_errors)
        if reject_errors:
            raise reject_errors[0]
        return resolved


def _parse_objective_path(raw_spec: str) -> tuple[str, ...]:
    if not raw_spec.startswith("ctx."):
        raise DominoConfigError(
            f"Config objective reference '{raw_spec}' must start with 'ctx.'."
        )
    path = raw_spec[len("ctx.") :]
    return _validate_ctx_path_syntax(path, _OBJECTIVE_SUBJECT)


def _parse_objective_value(value: Any) -> _ObjectiveSpec | None:
    if value is None:
        return None
    if isinstance(value, str):
        return _ObjectiveSpec(is_sequence=False, paths=(_parse_objective_path(value),))
    if _is_objective_sequence(value):
        if len(value) == 0:
            raise DominoConfigError("Config objective sequence must be non-empty.")
        paths: list[tuple[str, ...]] = []
        for index, item in enumerate(value):
            if not isinstance(item, str):
                raise DominoConfigError(
                    f"Config objective item at index {index} must be a "
                    "'ctx.<path>' string."
                )
            paths.append(_parse_objective_path(item))
        return _ObjectiveSpec(is_sequence=True, paths=tuple(paths))
    raise DominoConfigError(
        "Config objective must be a 'ctx.<path>' string or a non-empty sequence "
        "of 'ctx.<path>' strings, or None."
    )


def _parse_objective_spec(
    cfg: DictConfig | Mapping[str, Any],
    *,
    isolate_dictconfig_cache: bool,
) -> _ObjectiveSpec | None:
    if isinstance(cfg, DictConfig):
        resolved = _resolve_dictconfig_objective(
            cfg,
            isolate_dictconfig_cache=isolate_dictconfig_cache,
        )
    else:
        resolved = _resolve_plain_mapping_objective(cfg)
    return _parse_objective_value(resolved)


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
