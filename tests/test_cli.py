import io
import json
import logging
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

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


def test_python_m_domino_dry_run_validates_without_executing_steps(tmp_path):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    marker_path = tmp_path / "executed.marker"
    (tmp_path / "steps.py").write_text(
        textwrap.dedent(
            """
            from pathlib import Path

            def make_client(marker_path, **kwargs):
                Path(marker_path).write_text("make_client", encoding="utf-8")
                print("make_client executed")
                raise RuntimeError("make_client should not run")

            def policy(value, **kwargs):
                print("policy executed")
                raise RuntimeError("policy should not run")

            def finalize(value, marker_path, **kwargs):
                Path(marker_path).write_text("finalize", encoding="utf-8")
                print("finalize executed")
                raise RuntimeError("finalize should not run")
            """
        ),
        encoding="utf-8",
    )
    (conf_dir / "config.yaml").write_text(
        textwrap.dedent(
            f"""
            ctx:
              marker_path: {json.dumps(str(marker_path))}
              policy_fn: "${{callable:steps.py:policy}}"
            workflow:
              init_client:
                callable: "steps.py:make_client"
                kwargs: {{}}
                return_key: client
              fetch:
                callable: "ctx:client.fetch"
                kwargs:
                  token: "${{ctx.client.token}}"
                  fallback: "${{callable:ctx:client.fallback}}"
                return_key: payload
              finalize:
                callable: "steps.py:finalize"
                kwargs:
                  value: "${{ctx.payload}}"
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
            "--dry-run",
        ],
        cwd=tmp_path,
        env=_cli_env(),
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == ""
    assert "Loaded config:" in completed.stderr
    assert (
        "Dry-run validation passed (3 steps): init_client, fetch, finalize"
        in completed.stderr
    )
    assert "Start running step" not in completed.stderr
    assert not marker_path.exists()


def test_python_m_domino_dry_run_empty_workflow(tmp_path):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    (conf_dir / "config.yaml").write_text(
        textwrap.dedent(
            """
            ctx: {}
            workflow: {}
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
            "--dry-run",
        ],
        cwd=tmp_path,
        env=_cli_env(),
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == ""
    assert "Loaded config:" in completed.stderr
    assert "Dry-run validation passed (0 steps)." in completed.stderr


def test_python_m_domino_dry_run_fails_on_bad_config_without_side_effects(tmp_path):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    marker_path = tmp_path / "executed.marker"
    (tmp_path / "steps.py").write_text(
        textwrap.dedent(
            """
            from pathlib import Path

            def touch_marker(marker_path, **kwargs):
                Path(marker_path).write_text("executed", encoding="utf-8")
                print("executed")
            """
        ),
        encoding="utf-8",
    )
    (conf_dir / "config.yaml").write_text(
        textwrap.dedent(
            f"""
            ctx:
              marker_path: {json.dumps(str(marker_path))}
            workflow:
              first:
                callable: "steps.py:touch_marker"
                kwargs: {{}}
              broken:
                callable: "steps.py:touch_marker"
                extra_key: true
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
            "--dry-run",
        ],
        cwd=tmp_path,
        env=_cli_env(),
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode != 0
    assert completed.stdout == ""
    assert "DominoConfigError" in completed.stderr
    assert "broken" in completed.stderr
    assert "Dry-run validation passed" not in completed.stderr
    assert not marker_path.exists()


@pytest.mark.parametrize(
    "bad_step_yaml",
    [
        'callable: "steps.py:missing_fn"\nkwargs: {}',
        (
            'callable: "steps.py:touch_marker"\n'
            "kwargs:\n"
            '  fn: "${callable:no_such_module_domino:missing}"'
        ),
    ],
)
def test_python_m_domino_dry_run_fails_on_bad_callable_without_side_effects(
    tmp_path, bad_step_yaml
):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    marker_path = tmp_path / "executed.marker"
    (tmp_path / "steps.py").write_text(
        textwrap.dedent(
            """
            from pathlib import Path

            def touch_marker(marker_path, **kwargs):
                Path(marker_path).write_text("executed", encoding="utf-8")
                print("executed")
            """
        ),
        encoding="utf-8",
    )
    indented_bad_step = textwrap.indent(bad_step_yaml, "    ")
    (conf_dir / "config.yaml").write_text(
        (
            f"ctx:\n"
            f"  marker_path: {json.dumps(str(marker_path))}\n"
            f"workflow:\n"
            f"  first:\n"
            f'    callable: "steps.py:touch_marker"\n'
            f"    kwargs: {{}}\n"
            f"  bad_step:\n"
            f"{indented_bad_step}\n"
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
            "--dry-run",
        ],
        cwd=tmp_path,
        env=_cli_env(),
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode != 0
    assert completed.stdout == ""
    assert "DominoLoadError" in completed.stderr
    assert "bad_step" in completed.stderr
    assert "Dry-run validation passed" not in completed.stderr
    assert not marker_path.exists()


def test_python_m_domino_hydra_tilde_override_removes_step(tmp_path):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    log_path = tmp_path / "steps.log"
    (tmp_path / "steps.py").write_text(
        textwrap.dedent(
            """
            from pathlib import Path

            def _record(log_path, name):
                with Path(log_path).open("a", encoding="utf-8") as handle:
                    handle.write(f"{name}\\n")
                print(name)

            def step_one(log_path, **kwargs):
                _record(log_path, "first")

            def step_two(log_path, **kwargs):
                _record(log_path, "second")

            def step_three(log_path, **kwargs):
                _record(log_path, "third")
            """
        ),
        encoding="utf-8",
    )
    (conf_dir / "config.yaml").write_text(
        textwrap.dedent(
            f"""
            ctx:
              log_path: {json.dumps(str(log_path))}
            workflow:
              first:
                callable: "steps.py:step_one"
                kwargs: {{}}
              second:
                callable: "steps.py:step_two"
                kwargs: {{}}
              third:
                callable: "steps.py:step_three"
                kwargs: {{}}
            """
        ),
        encoding="utf-8",
    )

    dry_run = subprocess.run(
        [
            sys.executable,
            "-m",
            "domino",
            "--config-path",
            "conf",
            "--config-name",
            "config",
            "--dry-run",
            "~workflow.second",
        ],
        cwd=tmp_path,
        env=_cli_env(),
        text=True,
        capture_output=True,
        check=False,
    )

    assert dry_run.returncode == 0, dry_run.stderr
    assert dry_run.stdout == ""
    assert "Dry-run validation passed (2 steps): first, third" in dry_run.stderr
    assert not log_path.exists()

    executed = subprocess.run(
        [
            sys.executable,
            "-m",
            "domino",
            "--config-path",
            "conf",
            "--config-name",
            "config",
            "~workflow.second",
        ],
        cwd=tmp_path,
        env=_cli_env(),
        text=True,
        capture_output=True,
        check=False,
    )

    assert executed.returncode == 0, executed.stderr
    assert executed.stdout.splitlines() == ["first", "third"]
    assert log_path.read_text(encoding="utf-8").splitlines() == ["first", "third"]
    assert "Start running step second..." not in executed.stderr
