import json
import logging
import os
import pickle
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from hydra._internal.hydra import Hydra
from hydra._internal.utils import create_automatic_config_search_path
from hydra.core.global_hydra import GlobalHydra

from domino.cli import _hydra_dry_run_task, _hydra_run_task, main
from domino.exceptions import DominoConfigError

REPO_ROOT = Path(__file__).resolve().parents[1]


def _cli_env(
    *,
    extra_pythonpath: Path | None = None,
    tmpdir: Path | None = None,
) -> dict[str, str]:
    pythonpath_entries = [str(REPO_ROOT / "src")]
    if extra_pythonpath is not None:
        pythonpath_entries.append(str(extra_pythonpath))
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(pythonpath_entries),
    }
    if tmpdir is not None:
        env["TMPDIR"] = str(tmpdir)
    return env


def _run_cli(
    cwd: Path,
    *extra_args: str,
    config_args: tuple[str, ...] = ("--config-path", "conf", "--config-name", "config"),
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "domino",
            *config_args,
            *extra_args,
        ],
        cwd=cwd,
        env=_cli_env() if env is None else env,
        text=True,
        capture_output=True,
        check=False,
    )


def _find_single_cli_log(base_dir: Path) -> Path:
    logs = sorted(base_dir.rglob("cli.log"))
    assert len(logs) == 1, f"Expected 1 cli.log under {base_dir}, found {logs}"
    return logs[0]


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

    completed = _run_cli(tmp_path)

    assert completed.returncode == 0, completed.stderr
    assert "Loaded config:" in completed.stdout
    assert "name: Ada" in completed.stdout
    assert "workflow:" in completed.stdout
    assert "hello Ada" in completed.stdout
    assert "Loaded config:" not in completed.stderr
    cli_log = _find_single_cli_log(tmp_path / "outputs")
    log_text = cli_log.read_text(encoding="utf-8")
    assert "Loaded config:" in log_text
    assert "Finished workflow" in log_text


@pytest.mark.parametrize(
    "config_args",
    [
        ("-cp", "conf", "-cn", "config"),
        ("--config-path", "conf", "--config-name", "config"),
        ("-cp=conf", "-cn=config"),
        ("--config-path=conf", "--config-name=config"),
        ("--config-p", "conf", "-cn", "config"),
        ("--config-p=conf", "-cn=config"),
        ("-cd", "conf", "-cn", "config"),
    ],
)
def test_python_m_domino_accepts_hydra_config_flag_variants(tmp_path, config_args):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    (tmp_path / "steps.py").write_text(
        "def hello(name, **kwargs):\n    print(f'hello {name}')\n",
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

    completed = _run_cli(tmp_path, config_args=config_args)

    assert completed.returncode == 0, completed.stderr
    assert "hello Ada" in completed.stdout


@pytest.mark.parametrize("flag", ["-cp", "--config-path", "--config-p"])
@pytest.mark.parametrize("dir_name", ["-1", "-", "-work conf", "--custom dir"])
def test_python_m_domino_accepts_leading_dash_relative_config_path(
    tmp_path, flag, dir_name
):
    conf_dir = tmp_path / dir_name
    conf_dir.mkdir()
    (conf_dir / "config.yaml").write_text("ctx: {}\nworkflow: {}\n", encoding="utf-8")

    completed = _run_cli(
        tmp_path,
        "--dry-run",
        config_args=(flag, dir_name, "-cn", "config"),
    )

    assert completed.returncode == 0, completed.stderr
    assert "Dry-run validation passed (0 steps)." in completed.stdout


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

    completed = _run_cli(tmp_path)

    assert completed.returncode == 0, completed.stderr
    assert "${ctx.name}" in completed.stdout
    assert "hello Ada" in completed.stdout
    assert "${ctx.name}" not in completed.stderr
    cli_log = _find_single_cli_log(tmp_path / "outputs")
    assert "${ctx.name}" in cli_log.read_text(encoding="utf-8")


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

    completed = _run_cli(tmp_path, "ctx.name=Grace")

    assert completed.returncode == 0, completed.stderr
    assert "name: Grace" in completed.stdout
    assert "name: Ada" not in completed.stdout
    assert "hello Grace" in completed.stdout
    assert "hello Ada" not in completed.stdout


def test_python_m_domino_runs_example_config(tmp_path):
    work_dir = tmp_path / "work"
    shutil.copytree(REPO_ROOT / "examples", work_dir / "examples")
    run_dir = tmp_path / "example_run"
    completed = _run_cli(
        work_dir,
        f"hydra.run.dir={run_dir}",
        config_args=("--config-path", "examples/conf", "--config-name", "config"),
    )

    assert completed.returncode == 0, completed.stderr
    assert "work_dir: /tmp/domino" in completed.stdout
    assert "workflow:" in completed.stdout
    assert (run_dir / "cli.log").exists()
    assert not (work_dir / "outputs").exists()
    assert not (work_dir / "multirun").exists()


def test_python_m_domino_multirun_isolates_outputs_with_chdir_false(tmp_path):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    (tmp_path / "steps.py").write_text(
        textwrap.dedent(
            """
            from pathlib import Path

            def write_tag(tag, out_dir, expected_cwd, **kwargs):
                assert Path.cwd() == Path(expected_cwd)
                target = Path(out_dir) / "result.txt"
                target.write_text(tag, encoding="utf-8")
            """
        ),
        encoding="utf-8",
    )
    (conf_dir / "config.yaml").write_text(
        textwrap.dedent(
            f"""
            ctx:
              tag: default
              out_dir: "${{hydra:runtime.output_dir}}"
              expected_cwd: {json.dumps(str(tmp_path))}
            workflow:
              emit:
                callable: "steps.py:write_tag"
                kwargs: {{}}
                return_key: null
            """
        ),
        encoding="utf-8",
    )

    completed = _run_cli(tmp_path, "-m", "ctx.tag=a,b")

    assert completed.returncode == 0, completed.stderr
    result_files = sorted((tmp_path / "multirun").rglob("result.txt"))
    assert len(result_files) == 2
    assert {path.read_text(encoding="utf-8") for path in result_files} == {"a", "b"}
    assert all((path.parent / "cli.log").exists() for path in result_files)


def test_python_m_domino_native_inspection_and_pkg_config_path(tmp_path):
    pkg_root = tmp_path / "pkg_root"
    pkg_conf = pkg_root / "domino_test_pkg" / "conf"
    pkg_conf.mkdir(parents=True)
    (pkg_root / "domino_test_pkg" / "__init__.py").write_text("", encoding="utf-8")
    (pkg_conf / "__init__.py").write_text("", encoding="utf-8")

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    marker = work_dir / "executed.marker"
    (work_dir / "steps.py").write_text(
        textwrap.dedent(
            """
            from pathlib import Path

            def mark(marker, **kwargs):
                Path(marker).write_text("ran", encoding="utf-8")
                print("pkg ran")
            """
        ),
        encoding="utf-8",
    )
    (pkg_conf / "config.yaml").write_text(
        textwrap.dedent(
            f"""
            ctx:
              marker: {json.dumps(str(marker))}
            workflow:
              mark:
                callable: "steps.py:mark"
                kwargs: {{}}
                return_key: null
            """
        ),
        encoding="utf-8",
    )
    env = _cli_env(extra_pythonpath=pkg_root)
    pkg_args = ("-cp", "pkg://domino_test_pkg.conf", "-cn", "config")

    cfg_out = _run_cli(work_dir, "--cfg", "job", config_args=pkg_args, env=env)
    assert cfg_out.returncode == 0, cfg_out.stderr
    assert "workflow:" in cfg_out.stdout
    assert not marker.exists()

    info_out = _run_cli(work_dir, "--info", "config", config_args=pkg_args, env=env)
    assert info_out.returncode == 0, info_out.stderr
    assert "domino_test_pkg.conf" in info_out.stdout
    assert not marker.exists()

    help_out = _run_cli(work_dir, "--help", config_args=pkg_args, env=env)
    assert help_out.returncode == 0, help_out.stderr
    assert "workflow" in help_out.stdout
    assert not marker.exists()

    hydra_help_out = _run_cli(work_dir, "--hydra-help", config_args=pkg_args, env=env)
    assert hydra_help_out.returncode == 0, hydra_help_out.stderr
    assert "Hydra" in hydra_help_out.stdout
    assert not marker.exists()

    run_out = _run_cli(work_dir, config_args=pkg_args, env=env)
    assert run_out.returncode == 0, run_out.stderr
    assert "pkg ran" in run_out.stdout
    assert marker.exists()


@pytest.mark.parametrize(
    ("objective_yaml", "expected_values"),
    [
        ('objective: "ctx.score"', [4, 9]),
        ('objective: ["ctx.score", "ctx.bonus"]', [(4, 12), (9, 13)]),
        ("", [None, None]),
    ],
)
def test_hydra_multirun_returns_resolved_objectives(
    tmp_path, monkeypatch, objective_yaml, expected_values
):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    (tmp_path / "steps.py").write_text(
        textwrap.dedent(
            """
            def compute(x, **kwargs):
                return x * x, x + 10
            """
        ),
        encoding="utf-8",
    )
    objective_line = f"{objective_yaml}\n" if objective_yaml else ""
    (conf_dir / "config.yaml").write_text(
        objective_line
        + textwrap.dedent(
            """
            ctx:
              x: 1
            workflow:
              compute:
                callable: "steps.py:compute"
                kwargs: {}
                return_key: ["score", "bonus"]
            """
        ).lstrip(),
        encoding="utf-8",
    )

    monkeypatch.chdir(tmp_path)
    root_logger = logging.getLogger()
    original_handlers = list(root_logger.handlers)
    original_level = root_logger.level
    GlobalHydra.instance().clear()
    search_path = create_automatic_config_search_path(None, None, str(conf_dir))
    hydra_app = Hydra.create_main_hydra2(
        task_name="test", config_search_path=search_path
    )
    try:
        results = hydra_app.multirun(
            config_name="config",
            task_function=_hydra_run_task,
            overrides=[
                "ctx.x=2,3",
                f"hydra.sweep.dir={tmp_path / 'sweep'}",
                "hydra.output_subdir=null",
                "hydra/job_logging=stdout",
                "hydra/hydra_logging=default",
            ],
        )
        return_values = [job.return_value for batch in results for job in batch]
        assert return_values == expected_values
    finally:
        GlobalHydra.instance().clear()
        for handler in list(root_logger.handlers):
            if handler not in original_handlers:
                handler.close()
        root_logger.handlers[:] = original_handlers
        root_logger.setLevel(original_level)


def test_hydra_task_functions_are_picklable():
    assert pickle.loads(pickle.dumps(_hydra_run_task)) is _hydra_run_task
    assert pickle.loads(pickle.dumps(_hydra_dry_run_task)) is _hydra_dry_run_task


def test_python_m_domino_dry_run_validates_without_executing_steps(tmp_path):
    work_dir = tmp_path / "work"
    conf_dir = work_dir / "conf"
    conf_dir.mkdir(parents=True)
    tmp_parent = tmp_path / "tmp_parent"
    tmp_parent.mkdir()
    marker_path = work_dir / "executed.marker"
    (work_dir / "steps.py").write_text(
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
            defaults:
              - _self_
              - override hydra/hydra_logging: hydra_debug
            ctx:
              marker_path: {json.dumps(str(marker_path))}
              out_dir: "${{hydra:runtime.output_dir}}"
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

    completed = _run_cli(work_dir, "--dry-run", env=_cli_env(tmpdir=tmp_parent))

    assert completed.returncode == 0, completed.stderr
    assert "Loaded config:" in completed.stdout
    assert (
        "Dry-run validation passed (3 steps): init_client, fetch, finalize"
        in completed.stdout
    )
    assert "Start running step" not in completed.stdout
    assert not marker_path.exists()
    assert not (work_dir / "outputs").exists()
    assert not (work_dir / "multirun").exists()
    assert list(work_dir.rglob(".hydra")) == []
    assert list(work_dir.rglob("multirun.yaml")) == []
    assert list(work_dir.rglob("*.log")) == []
    assert list(tmp_parent.iterdir()) == []


def test_python_m_domino_multirun_dry_run_suppresses_artifacts_and_cleans_tmp(
    tmp_path,
):
    work_dir = tmp_path / "work"
    conf_dir = work_dir / "conf"
    conf_dir.mkdir(parents=True)
    tmp_parent = tmp_path / "tmp_parent"
    tmp_parent.mkdir()
    marker_path = work_dir / "executed.marker"
    (work_dir / "steps.py").write_text(
        textwrap.dedent(
            """
            from pathlib import Path

            def noop(marker_path, **kwargs):
                Path(marker_path).write_text("ran", encoding="utf-8")
            """
        ),
        encoding="utf-8",
    )
    (conf_dir / "config.yaml").write_text(
        textwrap.dedent(
            f"""
            ctx:
              marker_path: {json.dumps(str(marker_path))}
              out_dir: "${{hydra:runtime.output_dir}}"
              tag: default
            workflow:
              step:
                callable: "steps.py:noop"
                kwargs: {{}}
            """
        ),
        encoding="utf-8",
    )

    completed = _run_cli(
        work_dir,
        "-m",
        "--dry-run",
        "ctx.tag=a,b",
        env=_cli_env(tmpdir=tmp_parent),
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.count("Dry-run validation passed (1 steps): step") == 2
    assert not marker_path.exists()
    assert not (work_dir / "outputs").exists()
    assert not (work_dir / "multirun").exists()
    assert list(work_dir.rglob(".hydra")) == []
    assert list(work_dir.rglob("multirun.yaml")) == []
    assert list(work_dir.rglob("*.log")) == []
    assert list(tmp_parent.iterdir()) == []


@pytest.mark.parametrize(
    ("extra_args", "broken"),
    [
        (("--dry-run",), False),
        (("-m", "--dry-run", "ctx.tag=a,b"), False),
        (("--dry-run",), True),
        (("-m", "--dry-run", "ctx.tag=a,b"), True),
    ],
)
def test_python_m_domino_dry_run_cleans_unusual_tmpdir(tmp_path, extra_args, broken):
    outer = tmp_path / "outer"
    weird_parent = outer / r"back\slash" / "${oc.env:DOMINO_TEST_UNSET}"
    weird_parent.mkdir(parents=True)
    work_dir = tmp_path / "work"
    conf_dir = work_dir / "conf"
    conf_dir.mkdir(parents=True)
    (work_dir / "steps.py").write_text("def noop(**kwargs):\n    pass\n", "utf-8")
    bad_field = "\n    extra_key: true" if broken else ""
    (conf_dir / "config.yaml").write_text(
        f"ctx:\n  tag: default\nworkflow:\n  step:\n"
        f'    callable: "steps.py:noop"\n    kwargs: {{}}{bad_field}\n',
        encoding="utf-8",
    )

    completed = _run_cli(work_dir, *extra_args, env=_cli_env(tmpdir=weird_parent))

    if broken:
        assert completed.returncode != 0
        assert "DominoConfigError" in completed.stderr
    else:
        assert completed.returncode == 0, completed.stderr
        assert "Dry-run validation passed (1 steps): step" in completed.stdout

    assert list(weird_parent.iterdir()) == []
    assert list(weird_parent.parent.iterdir()) == [weird_parent]
    assert list(outer.iterdir()) == [weird_parent.parent]
    assert not (work_dir / "outputs").exists()
    assert not (work_dir / "multirun").exists()


def test_python_m_domino_dry_run_cleans_custom_output_subdir_in_owned_tmp(tmp_path):
    work_dir = tmp_path / "work"
    conf_dir = work_dir / "conf"
    conf_dir.mkdir(parents=True)
    tmp_parent = tmp_path / "tmp_parent"
    tmp_parent.mkdir()
    (conf_dir / "config.yaml").write_text("ctx: {}\nworkflow: {}\n", encoding="utf-8")

    completed = _run_cli(
        work_dir,
        "--dry-run",
        "hydra.output_subdir=.metadata",
        env=_cli_env(tmpdir=tmp_parent),
    )

    assert completed.returncode == 0, completed.stderr
    assert "Dry-run validation passed (0 steps)." in completed.stdout
    assert list(work_dir.rglob(".metadata")) == []
    assert not (work_dir / "outputs").exists()
    assert list(tmp_parent.iterdir()) == []


def test_python_m_domino_dry_run_honors_explicit_cli_overrides(tmp_path):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    (conf_dir / "config.yaml").write_text(
        "ctx:\n  tag: default\nworkflow: {}\n",
        encoding="utf-8",
    )

    explicit_run = tmp_path / "explicit_run"
    run_override = _run_cli(tmp_path, "--dry-run", f"hydra.run.dir={explicit_run}")
    assert run_override.returncode == 0, run_override.stderr
    assert explicit_run.is_dir()
    assert not (tmp_path / "outputs").exists()

    explicit_log_run = tmp_path / "explicit_log_run"
    log_override = _run_cli(
        tmp_path,
        "--dry-run",
        "hydra/job_logging=default",
        f"hydra.run.dir={explicit_log_run}",
    )
    assert log_override.returncode == 0, log_override.stderr
    assert "Dry-run validation passed (0 steps)." in (
        explicit_log_run / "cli.log"
    ).read_text(encoding="utf-8")

    level_override = _run_cli(
        tmp_path, "--dry-run", "hydra.job_logging.root.level=DEBUG"
    )
    assert level_override.returncode == 0, level_override.stderr
    assert not (tmp_path / "outputs").exists()

    explicit_map_run = tmp_path / "explicit_map_run"
    map_run = _run_cli(tmp_path, "--dry-run", f"hydra.run={{dir:{explicit_map_run}}}")
    assert map_run.returncode == 0, map_run.stderr
    assert explicit_map_run.is_dir()

    explicit_map_sweep = tmp_path / "explicit_map_sweep"
    map_sweep = _run_cli(
        tmp_path,
        "-m",
        "--dry-run",
        f"hydra.sweep={{dir:{explicit_map_sweep}}}",
        "ctx.tag=a,b",
    )
    assert map_sweep.returncode == 0, map_sweep.stderr
    assert explicit_map_sweep.is_dir()

    p12_override = _run_cli(
        tmp_path,
        "--dry-run",
        "--",
        "hydra={job_logging:{handlers:{file:{filename:mine.log}}}}",
    )
    assert p12_override.returncode == 0, p12_override.stderr
    assert "Dry-run validation passed (0 steps)." in (tmp_path / "mine.log").read_text(
        encoding="utf-8"
    )
    assert not (tmp_path / "outputs").exists()

    hydra_log_map = _run_cli(
        tmp_path,
        "--dry-run",
        "hydra={hydra_logging:{root:{level:DEBUG}}}",
    )
    assert hydra_log_map.returncode == 0, hydra_log_map.stderr

    after_dd = tmp_path / "after_dd"
    trailing_dd = _run_cli(tmp_path, "--dry-run", "--", f"hydra.run.dir={after_dd}")
    assert trailing_dd.returncode == 0, trailing_dd.stderr
    assert after_dd.is_dir()


def test_python_m_domino_dry_run_empty_workflow(tmp_path):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    (conf_dir / "config.yaml").write_text("ctx: {}\nworkflow: {}\n", encoding="utf-8")

    completed = _run_cli(tmp_path, "--dry-run")

    assert completed.returncode == 0, completed.stderr
    assert "Loaded config:" in completed.stdout
    assert "Dry-run validation passed (0 steps)." in completed.stdout
    assert not (tmp_path / "outputs").exists()


def test_python_m_domino_dry_run_fails_on_bad_config_without_side_effects(tmp_path):
    work_dir = tmp_path / "work"
    conf_dir = work_dir / "conf"
    conf_dir.mkdir(parents=True)
    tmp_parent = tmp_path / "tmp_parent"
    tmp_parent.mkdir()
    marker_path = work_dir / "executed.marker"
    (work_dir / "steps.py").write_text(
        textwrap.dedent(
            """
            from pathlib import Path

            def touch_marker(marker_path, **kwargs):
                Path(marker_path).write_text("executed", encoding="utf-8")
                print("step_side_effect")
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

    completed = _run_cli(work_dir, "--dry-run", env=_cli_env(tmpdir=tmp_parent))

    assert completed.returncode != 0
    assert "DominoConfigError" in completed.stderr
    assert "broken" in completed.stderr
    assert "Dry-run validation passed" not in completed.stdout
    assert "step_side_effect" not in completed.stdout
    assert not marker_path.exists()
    assert not (work_dir / "outputs").exists()
    assert not (work_dir / "multirun").exists()
    assert list(tmp_parent.iterdir()) == []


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
    work_dir = tmp_path / "work"
    conf_dir = work_dir / "conf"
    conf_dir.mkdir(parents=True)
    tmp_parent = tmp_path / "tmp_parent"
    tmp_parent.mkdir()
    marker_path = work_dir / "executed.marker"
    (work_dir / "steps.py").write_text(
        textwrap.dedent(
            """
            from pathlib import Path

            def touch_marker(marker_path, **kwargs):
                Path(marker_path).write_text("executed", encoding="utf-8")
                print("step_side_effect")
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

    completed = _run_cli(work_dir, "--dry-run", env=_cli_env(tmpdir=tmp_parent))

    assert completed.returncode != 0
    assert "DominoLoadError" in completed.stderr
    assert "bad_step" in completed.stderr
    assert "Dry-run validation passed" not in completed.stdout
    assert "step_side_effect" not in completed.stdout
    assert not marker_path.exists()
    assert not (work_dir / "outputs").exists()
    assert not (work_dir / "multirun").exists()
    assert list(tmp_parent.iterdir()) == []


@pytest.mark.parametrize(
    "rerun_args",
    [
        ("--dry-run", "--experimental-rerun", "foo.pkl"),
        ("--dry-run", "--exp=foo.pkl"),
    ],
)
def test_dry_run_rejects_experimental_rerun(tmp_path, rerun_args):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    (conf_dir / "config.yaml").write_text("ctx: {}\nworkflow: {}\n", encoding="utf-8")

    with pytest.raises(DominoConfigError, match="experimental-rerun"):
        main(["-cp", str(conf_dir), "-cn", "config", *rerun_args])

    completed = _run_cli(tmp_path, *rerun_args)
    assert completed.returncode != 0
    assert "DominoConfigError" in completed.stderr
    assert "experimental-rerun" in completed.stderr


def test_hydra_error_passthrough_for_invalid_config_path(tmp_path):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    (conf_dir / "config.yaml").write_text("ctx: {}\nworkflow: {}\n", encoding="utf-8")

    missing_val = _run_cli(tmp_path, config_args=("-cp", "-cn", "config"))
    assert missing_val.returncode != 0
    assert "expected one argument" in missing_val.stderr

    file_as_dir = _run_cli(
        tmp_path, config_args=("-cp", "conf/config.yaml", "-cn", "config")
    )
    assert file_as_dir.returncode != 0


@pytest.mark.parametrize(
    "inspection_args",
    [
        ("--cfg", "all"),
        ("--cf", "all"),
        ("-call",),
    ],
)
def test_dry_run_inspection_cfg_does_not_inject_defaults(tmp_path, inspection_args):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    (conf_dir / "config.yaml").write_text(
        'work_dir: "${hydra:run.dir}"\nctx: {}\nworkflow: {}\n',
        encoding="utf-8",
    )

    completed = _run_cli(tmp_path, "--dry-run", *inspection_args)

    assert completed.returncode == 0, completed.stderr
    assert "_domino_dry_run_dir_" not in completed.stdout
    assert "domino-dry-run-" not in completed.stdout
    assert "output_subdir: .hydra" in completed.stdout
    assert "hydra/job_logging: default" in completed.stdout


@pytest.mark.parametrize("help_args", [("-mh",), ("--resolve", "-mh")])
def test_dry_run_bundled_short_help_does_not_inject_defaults(tmp_path, help_args):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    (conf_dir / "config.yaml").write_text(
        'work_dir: "${hydra:run.dir}"\nctx: {}\nworkflow: {}\n',
        encoding="utf-8",
    )

    completed = _run_cli(tmp_path, "--dry-run", *help_args)

    assert completed.returncode == 0, completed.stderr
    assert "_domino_dry_run_dir_" not in completed.stdout
    assert "domino-dry-run-" not in completed.stdout
    if "--resolve" in help_args:
        assert "outputs/" in completed.stdout


def test_main_restores_sys_argv(tmp_path, monkeypatch):
    conf_dir = tmp_path / "conf"
    conf_dir.mkdir()
    (conf_dir / "config.yaml").write_text("ctx: {}\nworkflow: {}\n", encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    root_logger = logging.getLogger()
    original_handlers = list(root_logger.handlers)
    original_level = root_logger.level
    original_argv = ["pytest-sentinel", "--original"]
    monkeypatch.setattr(sys, "argv", list(original_argv))
    try:
        main(
            [
                "-cp",
                "conf",
                "-cn",
                "config",
                f"hydra.run.dir={tmp_path / 'normal_run'}",
            ]
        )
        assert sys.argv == original_argv

        main(["-cp", "conf", "-cn", "config", "--dry-run"])
        assert sys.argv == original_argv

        with pytest.raises(DominoConfigError):
            main(
                [
                    "-cp",
                    "conf",
                    "-cn",
                    "config",
                    "--dry-run",
                    "--experimental-rerun",
                    "foo.pkl",
                ]
            )
        assert sys.argv == original_argv
    finally:
        for handler in list(root_logger.handlers):
            if handler not in original_handlers:
                handler.close()
        root_logger.handlers[:] = original_handlers
        root_logger.setLevel(original_level)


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

    dry_run = _run_cli(tmp_path, "--dry-run", "~workflow.second")

    assert dry_run.returncode == 0, dry_run.stderr
    assert "Dry-run validation passed (2 steps): first, third" in dry_run.stdout
    assert not log_path.exists()

    executed = _run_cli(tmp_path, "~workflow.second")

    assert executed.returncode == 0, executed.stderr
    assert log_path.read_text(encoding="utf-8").splitlines() == ["first", "third"]
    assert "Start running step second..." not in executed.stdout
