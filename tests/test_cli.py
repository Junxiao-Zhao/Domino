import io
import logging
import os
import subprocess
import sys
import textwrap
from pathlib import Path

from domino.cli import _configure_logging, main

REPO_ROOT = Path(__file__).resolve().parents[1]


def _cli_env() -> dict[str, str]:
    return {
        **os.environ,
        "PYTHONPATH": str(REPO_ROOT / "src"),
    }


def test_python_m_domino_runs_hydra_config(tmp_path):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    (tmp_path / "steps.py").write_text(
        textwrap.dedent(
            """
            def hello(name, **kwargs):
                print(f"hello {name}")
                return name
            """
        ),
        encoding="utf-8",
    )
    (conf_dir / "config.yaml").write_text(
        textwrap.dedent(
            """
            ctx:
              name: Ada
            workflow:
              greet:
                callable: "steps.py:hello"
                kwargs: {}
                return_key: null
            """
        ),
        encoding="utf-8",
    )

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "domino",
            "--config-path",
            "conf",
            "--config-name",
            "config",
        ],
        cwd=tmp_path,
        env=_cli_env(),
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "ctx:" in completed.stderr
    assert "name: Ada" in completed.stderr
    assert "workflow:" in completed.stderr
    assert "ctx:" not in completed.stdout
    assert "workflow:" not in completed.stdout
    assert "hello Ada" in completed.stdout


def test_python_m_domino_prints_unresolved_runtime_ctx_references(tmp_path):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    (tmp_path / "steps.py").write_text(
        textwrap.dedent(
            """
            def make_name(**kwargs):
                return "Ada"

            def hello(value, **kwargs):
                print(f"hello {value}")
                return value
            """
        ),
        encoding="utf-8",
    )
    (conf_dir / "config.yaml").write_text(
        textwrap.dedent(
            """
            ctx: {}
            workflow:
              make_name:
                callable: "steps.py:make_name"
                kwargs: {}
                return_key: name
              greet:
                callable: "steps.py:hello"
                kwargs:
                  value: ${ctx.name}
                return_key: null
            """
        ),
        encoding="utf-8",
    )

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "domino",
            "--config-path",
            "conf",
            "--config-name",
            "config",
        ],
        cwd=tmp_path,
        env=_cli_env(),
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "${ctx.name}" in completed.stderr
    assert "${ctx.name}" not in completed.stdout
    assert "hello Ada" in completed.stdout


def test_python_m_domino_passes_hydra_overrides(tmp_path):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    (tmp_path / "steps.py").write_text(
        textwrap.dedent(
            """
            def hello(name, **kwargs):
                print(f"hello {name}")
                return name
            """
        ),
        encoding="utf-8",
    )
    (conf_dir / "config.yaml").write_text(
        textwrap.dedent(
            """
            ctx:
              name: Ada
            workflow:
              greet:
                callable: "steps.py:hello"
                kwargs: {}
                return_key: null
            """
        ),
        encoding="utf-8",
    )

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "domino",
            "--config-path",
            "conf",
            "--config-name",
            "config",
            "ctx.name=Grace",
        ],
        cwd=tmp_path,
        env=_cli_env(),
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "name: Grace" in completed.stderr
    assert "name: Ada" not in completed.stderr
    assert "ctx:" not in completed.stdout
    assert "workflow:" not in completed.stdout
    assert "hello Grace" in completed.stdout
    assert "hello Ada" not in completed.stdout


def test_python_m_domino_runs_example_config():
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "domino",
            "--config-path",
            "examples/conf",
            "--config-name",
            "config",
        ],
        cwd=REPO_ROOT,
        env=_cli_env(),
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "work_dir: /tmp/domino" in completed.stderr
    assert "workflow:" in completed.stderr
    assert "work_dir: /tmp/domino" not in completed.stdout
    assert "workflow:" not in completed.stdout


def test_configure_logging_is_idempotent_and_uses_stderr():
    package_logger = logging.getLogger("domino")
    original_handlers = list(package_logger.handlers)
    original_level = package_logger.level
    original_propagate = package_logger.propagate
    try:
        package_logger.handlers.clear()
        package_logger.setLevel(logging.NOTSET)
        package_logger.propagate = True

        first = _configure_logging()
        second = _configure_logging()

        assert first is package_logger
        assert second is package_logger
        assert package_logger.level == logging.INFO
        assert package_logger.propagate is False
        assert len(package_logger.handlers) == 1
        handler = package_logger.handlers[0]
        assert isinstance(handler, logging.StreamHandler)
        assert handler.stream is sys.stderr

        package_logger.setLevel(logging.WARNING)
        _configure_logging()
        assert package_logger.level == logging.WARNING
        assert len(package_logger.handlers) == 1
    finally:
        package_logger.handlers[:] = original_handlers
        package_logger.setLevel(original_level)
        package_logger.propagate = original_propagate


def test_main_does_not_duplicate_or_leak_config_with_root_stdout_handler(monkeypatch):
    package_logger = logging.getLogger("domino")
    root_logger = logging.getLogger()
    original_pkg_handlers = list(package_logger.handlers)
    original_pkg_level = package_logger.level
    original_pkg_propagate = package_logger.propagate
    original_root_handlers = list(root_logger.handlers)
    original_root_level = root_logger.level

    stdout_stream = io.StringIO()
    stderr_stream = io.StringIO()
    try:
        package_logger.handlers.clear()
        package_logger.setLevel(logging.NOTSET)
        package_logger.propagate = True
        root_logger.handlers[:] = [logging.StreamHandler(stdout_stream)]
        root_logger.setLevel(logging.INFO)

        monkeypatch.setattr(sys, "stdout", stdout_stream)
        monkeypatch.setattr(sys, "stderr", stderr_stream)
        monkeypatch.chdir(REPO_ROOT)

        argv = ["--config-path", "examples/conf", "--config-name", "config"]
        main(argv)
        main(argv)

        stderr_output = stderr_stream.getvalue()
        stdout_output = stdout_stream.getvalue()
        assert stderr_output.count("Loaded config:") == 2
        assert "Loaded config:" not in stdout_output
        assert "work_dir: /tmp/domino" not in stdout_output
        assert len(package_logger.handlers) == 1
    finally:
        package_logger.handlers[:] = original_pkg_handlers
        package_logger.setLevel(original_pkg_level)
        package_logger.propagate = original_pkg_propagate
        root_logger.handlers[:] = original_root_handlers
        root_logger.setLevel(original_root_level)
