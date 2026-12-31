from __future__ import annotations

import logging
import re
import sys
import tempfile
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import hydra
from hydra.core.override_parser.overrides_parser import OverridesParser
from hydra.errors import HydraException
from omegaconf import DictConfig, OmegaConf

from domino.exceptions import DominoConfigError
from domino.runner import resolve_objective, run, validate

logger = logging.getLogger(__name__)

_HYDRA_LONG_OPTIONS: frozenset[str] = frozenset(
    {
        "--help",
        "--hydra-help",
        "--version",
        "--cfg",
        "--resolve",
        "--package",
        "--run",
        "--multirun",
        "--shell-completion",
        "--config-path",
        "--config-name",
        "--config-dir",
        "--experimental-rerun",
        "--info",
    }
)
_VALUE_LONG_OPTIONS: frozenset[str] = frozenset(
    {
        "--cfg",
        "--package",
        "--config-path",
        "--config-name",
        "--config-dir",
        "--experimental-rerun",
    }
)
_VALUE_SHORT_OPTIONS: frozenset[str] = frozenset({"-cp", "-cn", "-cd", "-c", "-p"})
_MULTI_CHAR_SHORT_OPTIONS: frozenset[str] = frozenset({"-cp", "-cn", "-cd", "-sc"})
_SINGLE_CHAR_SHORT_OPTIONS: frozenset[str] = frozenset({"h", "c", "p", "r", "m", "i"})
_INSPECTION_LONG_OPTIONS: frozenset[str] = frozenset(
    {
        "--help",
        "--hydra-help",
        "--version",
        "--cfg",
        "--info",
        "--shell-completion",
    }
)
_NEGATIVE_NUMBER_RE = re.compile(r"^(?:-\d+|-\d*\.\d+)$")


def _hydra_run_task(cfg: DictConfig) -> Any:
    logger.info("Loaded config:\n%s", OmegaConf.to_yaml(cfg, resolve=False).rstrip())
    ctx = run(cfg)
    return resolve_objective(cfg, ctx)


def _hydra_dry_run_task(cfg: DictConfig) -> list[str]:
    logger.info("Loaded config:\n%s", OmegaConf.to_yaml(cfg, resolve=False).rstrip())
    steps = validate(cfg)
    if steps:
        logger.info(
            "Dry-run validation passed (%d steps): %s",
            len(steps),
            ", ".join(steps),
        )
    else:
        logger.info("Dry-run validation passed (0 steps).")
    return steps


_hydra_run_main: Callable[[], Any] = hydra.main(
    version_base=None, config_path=None, config_name=None
)(_hydra_run_task)
_hydra_dry_run_main: Callable[[], Any] = hydra.main(
    version_base=None, config_path=None, config_name=None
)(_hydra_dry_run_task)


def _match_hydra_long_option(flag: str) -> str | None:
    if not flag.startswith("--") or len(flag) <= 2:
        return None
    if flag in _HYDRA_LONG_OPTIONS:
        return flag
    matches = [opt for opt in _HYDRA_LONG_OPTIONS if opt.startswith(flag)]
    return matches[0] if len(matches) == 1 else None


def _is_hydra_option_token(token: str) -> bool:
    if (
        not token.startswith("-")
        or token == "-"
        or _NEGATIVE_NUMBER_RE.match(token) is not None
    ):
        return False
    if " " not in token:
        return True
    flag = token.partition("=")[0]
    if token.startswith("--"):
        return len(flag) > 2 and any(
            opt.startswith(flag) for opt in _HYDRA_LONG_OPTIONS
        )
    return flag in _MULTI_CHAR_SHORT_OPTIONS or token[1] in _SINGLE_CHAR_SHORT_OPTIONS


def _normalize_config_path(value: str) -> str:
    if (
        not value
        or value.startswith(("pkg://", "file://"))
        or Path(value).is_absolute()
    ):
        return value
    return str((Path.cwd() / Path(value)).resolve())


def _preprocess_argv(args: Sequence[str]) -> tuple[list[str], bool]:
    normalized: list[str] = []
    dry_run = False
    i = 0
    total = len(args)

    while i < total:
        token = args[i]
        if token == "--":
            normalized.extend(args[i:])
            break
        if token == "--dry-run":
            dry_run = True
            i += 1
            continue
        if token == "-cp":
            normalized.append("-cp")
            if i + 1 < total and not _is_hydra_option_token(args[i + 1]):
                normalized.append(_normalize_config_path(args[i + 1]))
                i += 2
            else:
                i += 1
            continue
        if token.startswith("-cp="):
            normalized.append(f"-cp={_normalize_config_path(token[4:])}")
            i += 1
            continue
        if token.startswith("--") and len(token) > 2:
            flag, sep, value = token.partition("=")
            if _match_hydra_long_option(flag) == "--config-path":
                if sep:
                    normalized.append(f"{flag}={_normalize_config_path(value)}")
                    i += 1
                elif i + 1 < total and not _is_hydra_option_token(args[i + 1]):
                    normalized.append(flag)
                    normalized.append(_normalize_config_path(args[i + 1]))
                    i += 2
                else:
                    normalized.append(flag)
                    i += 1
                continue
        normalized.append(token)
        i += 1

    return normalized, dry_run


def _has_experimental_rerun(args: Sequence[str]) -> bool:
    for token in args:
        if token == "--":
            break
        if token.startswith("--") and len(token) > 2:
            flag, _, _ = token.partition("=")
            if _match_hydra_long_option(flag) == "--experimental-rerun":
                return True
    return False


def _has_inspection_flag(args: Sequence[str]) -> bool:
    i = 0
    total = len(args)

    while i < total:
        token = args[i]
        if token == "--":
            break
        if token.startswith("--") and len(token) > 2:
            flag, sep, _ = token.partition("=")
            matched = _match_hydra_long_option(flag)
            if matched in _INSPECTION_LONG_OPTIONS:
                return True
            if (
                matched in _VALUE_LONG_OPTIONS
                and not sep
                and i + 1 < total
                and not _is_hydra_option_token(args[i + 1])
            ):
                i += 2
                continue
        elif token.startswith("-") and not token.startswith("--") and len(token) > 1:
            if token == "-sc" or token.startswith("-sc="):
                return True
            if token in {"-cp", "-cn", "-cd"}:
                if i + 1 < total and not _is_hydra_option_token(args[i + 1]):
                    i += 2
                else:
                    i += 1
                continue
            if token.startswith(("-cp=", "-cn=", "-cd=")):
                i += 1
                continue
            for idx, ch in enumerate(token[1:]):
                if ch in {"r", "m"}:
                    continue
                if ch in {"h", "c", "i"}:
                    return True
                if ch == "p":
                    if (
                        idx == len(token[1:]) - 1
                        and i + 1 < total
                        and not _is_hydra_option_token(args[i + 1])
                    ):
                        i += 1
                    break
                break
        i += 1

    return False


def _short_option_takes_separate_value(token: str) -> bool:
    if token in _VALUE_SHORT_OPTIONS:
        return True
    if token in {"-sc", "-h", "-r", "-m", "-i"} or token.startswith(
        ("-cp=", "-cn=", "-cd=", "-sc=")
    ):
        return False
    if not token.startswith("-") or token.startswith("--") or len(token) <= 1:
        return False
    for idx, ch in enumerate(token[1:]):
        if ch in {"r", "m", "h"}:
            continue
        if ch in {"c", "p"}:
            return idx == len(token[1:]) - 1
        return False
    return False


def _scan_hydra_args(args: Sequence[str]) -> tuple[int, list[str]]:
    first_override_idx: int | None = None
    overrides: list[str] = []
    i = 0
    total = len(args)

    while i < total:
        token = args[i]
        if token == "--":
            if first_override_idx is None:
                first_override_idx = i
            overrides.extend(args[i + 1 :])
            break
        if token.startswith("--") and len(token) > 2:
            flag, sep, _ = token.partition("=")
            if (
                _match_hydra_long_option(flag) in _VALUE_LONG_OPTIONS
                and not sep
                and i + 1 < total
                and not _is_hydra_option_token(args[i + 1])
            ):
                i += 2
            else:
                i += 1
            continue
        if _is_hydra_option_token(token):
            if (
                _short_option_takes_separate_value(token)
                and i + 1 < total
                and not _is_hydra_option_token(args[i + 1])
            ):
                i += 2
            else:
                i += 1
            continue
        if first_override_idx is None:
            first_override_idx = i
        overrides.append(token)
        i += 1

    return (total if first_override_idx is None else first_override_idx, overrides)


def _find_user_logging_overrides(overrides: Sequence[str]) -> tuple[bool, bool]:
    if not overrides:
        return False, False

    parser = OverridesParser.create()
    has_job_logging = False
    has_hydra_logging = False

    for raw_override in overrides:
        try:
            override = parser.parse_override(raw_override)
        except HydraException:
            continue

        key = override.key_or_group
        if key in {"hydra/job_logging", "hydra.job_logging"} or key.startswith(
            "hydra.job_logging."
        ):
            has_job_logging = True
        if key in {"hydra/hydra_logging", "hydra.hydra_logging"} or key.startswith(
            "hydra.hydra_logging."
        ):
            has_hydra_logging = True
        if key == "hydra":
            val = override.value()
            raw_list = getattr(val, "list", None)
            if isinstance(val, Mapping):
                mappings: list[Mapping[Any, Any]] = [val]
            elif isinstance(raw_list, Sequence) and not isinstance(
                raw_list, (str, bytes)
            ):
                mappings = [item for item in raw_list if isinstance(item, Mapping)]
            else:
                mappings = []
            for mapping in mappings:
                if "job_logging" in mapping:
                    has_job_logging = True
                if "hydra_logging" in mapping:
                    has_hydra_logging = True

    return has_job_logging, has_hydra_logging


def main(argv: Sequence[str] | None = None) -> None:
    raw_args = list(sys.argv[1:]) if argv is None else list(argv)
    prog = sys.argv[0] if sys.argv else "domino"
    normalized, dry_run = _preprocess_argv(raw_args)

    if dry_run and _has_experimental_rerun(normalized):
        raise DominoConfigError(
            "--dry-run cannot be combined with --experimental-rerun."
        )

    original_argv = list(sys.argv)
    try:
        if not dry_run:
            sys.argv[:] = [prog, *normalized]
            _hydra_run_main()
            return

        if _has_inspection_flag(normalized):
            sys.argv[:] = [prog, *normalized]
            _hydra_dry_run_main()
            return

        insert_idx, user_overrides = _scan_hydra_args(normalized)
        has_job_logging, has_hydra_logging = _find_user_logging_overrides(
            user_overrides
        )

        with tempfile.TemporaryDirectory(prefix="domino-dry-run-") as tmp_dir:
            resolver_name = f"_domino_dry_run_dir_{uuid.uuid4().hex}"

            def _resolve_dry_run_dir(kind: str) -> str:
                return str(Path(tmp_dir) / kind)

            OmegaConf.register_new_resolver(
                resolver_name,
                _resolve_dry_run_dir,
                replace=False,
                use_cache=False,
            )
            try:
                managed_defaults = ["hydra.output_subdir=null"]
                if not has_job_logging:
                    managed_defaults.append("hydra/job_logging=stdout")
                if not has_hydra_logging:
                    managed_defaults.append("hydra/hydra_logging=default")
                managed_defaults.extend(
                    [
                        f"hydra.run.dir=${{{resolver_name}:run}}",
                        f"hydra.sweep.dir=${{{resolver_name}:multirun}}",
                    ]
                )
                effective_args = [
                    *normalized[:insert_idx],
                    *managed_defaults,
                    *normalized[insert_idx:],
                ]
                sys.argv[:] = [prog, *effective_args]
                _hydra_dry_run_main()
            finally:
                OmegaConf.clear_resolver(resolver_name)
    finally:
        sys.argv[:] = original_argv
