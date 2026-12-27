from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from typing import Any

from domino.exceptions import DominoConfigError


def build_step_kwargs(
    func: Callable[..., Any],
    ctx: Mapping[str, Any],
    kwargs: Mapping[str, Any] | None = None,
    *,
    auto_bind_ctx: bool = True,
) -> dict[str, Any]:
    explicit_kwargs = dict(kwargs or {})
    if not auto_bind_ctx:
        return explicit_kwargs

    signature = inspect.signature(func)
    resolved: dict[str, Any] = dict(explicit_kwargs)

    for name, parameter in signature.parameters.items():
        if parameter.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            continue

        if name in resolved:
            continue
        elif name == "ctx":
            resolved[name] = ctx
        elif name in ctx:
            resolved[name] = ctx[name]

    return resolved


def validate_return_key(
    step_name: str,
    return_key: Any,
) -> str | tuple[str, ...] | None:
    if return_key is None:
        return None

    if isinstance(return_key, str):
        if not return_key:
            raise DominoConfigError(
                f"Step '{step_name}' return_key must be a non-empty string."
            )
        return return_key

    if isinstance(return_key, Sequence) and not isinstance(
        return_key, (bytes, bytearray)
    ):
        validated: list[str] = []
        for key in return_key:
            if not isinstance(key, str) or not key:
                raise DominoConfigError(
                    f"Step '{step_name}' return_key list items must be "
                    "non-empty strings."
                )
            validated.append(key)
        return tuple(validated)

    raise DominoConfigError(
        f"Step '{step_name}' return_key must be null, a string, or a list of strings."
    )


def _store_validated_result(
    ctx: MutableMapping[str, Any],
    step_name: str,
    result: Any,
    return_key: str | tuple[str, ...] | None,
) -> None:
    if result is None:
        return

    if return_key is None:
        ctx[step_name] = result
        return

    if isinstance(return_key, str):
        ctx[return_key] = result
        return

    if not isinstance(result, Sequence) or isinstance(result, (str, bytes, bytearray)):
        raise DominoConfigError(
            f"Step '{step_name}' must return a sequence (not str/bytes/bytearray) "
            "when return_key is a list."
        )
    if len(result) != len(return_key):
        raise DominoConfigError(
            f"Step '{step_name}' return_key length {len(return_key)} does not "
            f"match result length {len(result)}."
        )
    for key, value in zip(return_key, result, strict=True):
        ctx[key] = value


def store_result(
    ctx: MutableMapping[str, Any],
    step_name: str,
    result: Any,
    return_key: str | Sequence[str] | None,
) -> None:
    validated_key = validate_return_key(step_name, return_key)
    _store_validated_result(ctx, step_name, result, validated_key)
