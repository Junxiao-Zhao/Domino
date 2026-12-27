from __future__ import annotations

import argparse
import contextlib
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from hydra import compose, initialize_config_dir
from omegaconf import OmegaConf

from domino.runner import run, validate

logger = logging.getLogger(__name__)


def _configure_logging() -> logging.Logger:
    package_logger = logging.getLogger("domino")
    if package_logger.level == logging.NOTSET:
        package_logger.setLevel(logging.INFO)
    if not package_logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        package_logger.addHandler(handler)
        package_logger.propagate = False
    return package_logger


def main(argv: Sequence[str] | None = None) -> None:
    args, overrides = _parse_args(argv)
    _configure_logging()
    config_dir = Path(args.config_path)
    if not config_dir.is_absolute():
        config_dir = Path.cwd() / config_dir

    with initialize_config_dir(config_dir=str(config_dir.resolve()), version_base=None):
        cfg = compose(config_name=args.config_name, overrides=list(overrides))

    logger.info("Loaded config:\n%s", OmegaConf.to_yaml(cfg, resolve=False).rstrip())
    if args.dry_run:
        with contextlib.redirect_stdout(sys.stderr):
            steps = validate(cfg)
        if steps:
            logger.info(
                "Dry-run validation passed (%d steps): %s",
                len(steps),
                ", ".join(steps),
            )
        else:
            logger.info("Dry-run validation passed (0 steps).")
        return
    run(cfg)


def _parse_args(
    argv: Sequence[str] | None = None,
) -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(
        prog="domino",
        description="Run a Hydra-configured domino workflow.",
    )
    parser.add_argument(
        "--config-path", required=True, help="Path to the config directory."
    )
    parser.add_argument(
        "--config-name", required=True, help="Config name without .yaml."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate config and callables without executing workflow steps.",
    )
    return parser.parse_known_args(argv)
