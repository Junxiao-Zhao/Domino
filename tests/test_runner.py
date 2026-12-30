import logging
import re
import textwrap
import threading
from collections import UserDict, UserList
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any

import pytest
from omegaconf import II, MISSING, DictConfig, OmegaConf
from omegaconf.basecontainer import BaseContainer

from domino import runner as runner_module
from domino.exceptions import DominoConfigError, DominoExecutionError, DominoLoadError
from domino.runner import resolve_objective, run, validate


def write_steps(tmp_path):
    steps = tmp_path / "steps.py"
    steps.write_text(
        textwrap.dedent(
            """
            def make_base(work_dir, **kwargs):
                return f"{work_dir}/base"

            def split_value(func1, **kwargs):
                return func1, len(func1)

            def consume(value, size, missing=None, **kwargs):
                return {"value": value, "size": size, "missing": missing}

            class Client:
                def fetch(self, value, **kwargs):
                    return f"client:{value}"

            def make_client(**kwargs):
                return Client()

            def make_name(**kwargs):
                return "Ada"

            def make_other_name(**kwargs):
                return "Bob"

            def make_literal(**kwargs):
                return "${literal}"

            def make_mandatory_literal(**kwargs):
                return "???"

            def make_pair(**kwargs):
                return ("left", "right")

            def echo(value, **kwargs):
                return value

            def accept_optional(work_dir="default", ctx="no-ctx", **kwargs):
                return {"work_dir": work_dir, "ctx": ctx, "kwargs": kwargs}

            def append_shared(items, value, **kwargs):
                items.append(value)
                return items

            def fail():
                raise RuntimeError("boom")
            """
        ),
        encoding="utf-8",
    )
    return steps


def test_run_executes_workflow_in_order_and_returns_final_ctx(
    tmp_path, monkeypatch, capsys, caplog
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "work_dir": "/tmp/work",
            "ctx": {"work_dir": "/tmp/work"},
            "workflow": {
                "func1": {
                    "callable": f"{steps.name}:make_base",
                    "kwargs": {},
                    "return_key": None,
                },
                "func2": {
                    "callable": f"{steps.name}:split_value",
                    "kwargs": {},
                    "return_key": ["value", "size"],
                },
                "func3": {
                    "callable": f"{steps.name}:consume",
                    "kwargs": {"size": 999},
                    "return_key": "result",
                },
            },
        }
    )

    with caplog.at_level(logging.INFO, logger="domino.runner"):
        ctx = run(cfg)

    assert ctx["work_dir"] == "/tmp/work"
    assert ctx["func1"] == "/tmp/work/base"
    assert ctx["value"] == "/tmp/work/base"
    assert ctx["size"] == len("/tmp/work/base")
    assert ctx["result"] == {
        "value": "/tmp/work/base",
        "size": 999,
        "missing": None,
    }
    assert capsys.readouterr().out == ""
    messages = [record.getMessage() for record in caplog.records]
    assert len(messages) == 7
    assert messages[0] == "Start running step func1..."
    assert re.fullmatch(r"Finish step func1 \(\d+\.\d{2}s\)\.", messages[1])
    assert messages[2] == "Start running step func2..."
    assert re.fullmatch(r"Finish step func2 \(\d+\.\d{2}s\)\.", messages[3])
    assert messages[4] == "Start running step func3..."
    assert re.fullmatch(r"Finish step func3 \(\d+\.\d{2}s\)\.", messages[5])
    assert re.fullmatch(r"Finished workflow \(3 steps, \d+\.\d{2}s\)\.", messages[6])


def test_run_requires_workflow_mapping():
    with pytest.raises(DominoConfigError, match="workflow"):
        run(OmegaConf.create({"ctx": {}}))


def test_run_rejects_non_mapping_config():
    with pytest.raises(DominoConfigError, match="mapping"):
        run(["not", "a", "mapping"])  # type: ignore[arg-type]


def test_run_resolves_workflow_mapping_interpolation(tmp_path, monkeypatch):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "workflow_template": {
                "make_name": {
                    "callable": f"{steps.name}:make_name",
                    "kwargs": {},
                    "return_key": "name",
                },
                "consume": {
                    "callable": f"{steps.name}:consume",
                    "kwargs": {"value": "${ctx.name}", "size": 3},
                    "return_key": "result",
                },
            },
            "workflow": "${workflow_template}",
        }
    )

    ctx = run(cfg)

    assert ctx["result"]["value"] == "Ada"


def test_run_resolves_step_mapping_interpolation(tmp_path, monkeypatch):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "make_name_step": {
                "callable": f"{steps.name}:make_name",
                "kwargs": {},
                "return_key": "name",
            },
            "workflow": {
                "make_name": "${make_name_step}",
                "consume": {
                    "callable": f"{steps.name}:consume",
                    "kwargs": {"value": "${ctx.name}", "size": 3},
                    "return_key": "result",
                },
            },
        }
    )

    ctx = run(cfg)

    assert ctx["result"]["value"] == "Ada"


def test_run_resolves_step_kwargs_with_runtime_ctx(tmp_path, monkeypatch):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "workflow": {
                "make_name": {
                    "callable": f"{steps.name}:make_name",
                    "kwargs": {},
                    "return_key": "name",
                },
                "consume": {
                    "callable": f"{steps.name}:consume",
                    "kwargs": {"value": "${ctx.name}", "size": 3},
                    "return_key": "result",
                },
            },
        }
    )

    ctx = run(cfg)

    assert ctx["result"]["value"] == "Ada"
    assert ctx["result"]["size"] == 3


def test_run_resolves_indirect_step_kwargs_with_runtime_ctx(tmp_path, monkeypatch):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "name_ref": "${ctx.name}",
            "workflow": {
                "make_name": {
                    "callable": f"{steps.name}:make_name",
                    "kwargs": {},
                    "return_key": "name",
                },
                "consume": {
                    "callable": f"{steps.name}:consume",
                    "kwargs": {"value": "${name_ref}", "size": 3},
                    "return_key": "result",
                },
            },
        }
    )

    ctx = run(cfg)

    assert ctx["result"]["value"] == "Ada"
    assert ctx["result"]["size"] == 3


def test_run_reuses_indirect_ctx_reference_with_latest_runtime_ctx(
    tmp_path, monkeypatch
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "name_ref": "${ctx.name}",
            "workflow": {
                "make_name": {
                    "callable": f"{steps.name}:make_name",
                    "kwargs": {},
                    "return_key": "name",
                },
                "first": {
                    "callable": f"{steps.name}:consume",
                    "kwargs": {"value": "${name_ref}", "size": 3},
                    "return_key": "first_result",
                },
                "make_other_name": {
                    "callable": f"{steps.name}:make_other_name",
                    "kwargs": {},
                    "return_key": "name",
                },
                "second": {
                    "callable": f"{steps.name}:consume",
                    "kwargs": {"value": "${name_ref}", "size": 3},
                    "return_key": "second_result",
                },
            },
        }
    )

    ctx = run(cfg)

    assert ctx["first_result"]["value"] == "Ada"
    assert ctx["second_result"]["value"] == "Bob"


def test_run_calls_method_from_runtime_ctx(tmp_path, monkeypatch):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "workflow": {
                "client": {
                    "callable": f"{steps.name}:make_client",
                    "kwargs": {},
                    "return_key": "client",
                },
                "name": {
                    "callable": f"{steps.name}:make_name",
                    "kwargs": {},
                    "return_key": "name",
                },
                "fetch": {
                    "callable": "ctx:client.fetch",
                    "kwargs": {"value": "${ctx.name}"},
                    "return_key": "fetched",
                },
            },
        }
    )

    ctx = run(cfg)

    assert ctx["fetched"] == "client:Ada"


def test_run_keeps_runtime_ctx_string_values_opaque(tmp_path, monkeypatch):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "workflow": {
                "make_literal": {
                    "callable": f"{steps.name}:make_literal",
                    "kwargs": {},
                    "return_key": "token",
                },
                "echo": {
                    "callable": f"{steps.name}:echo",
                    "kwargs": {"value": "${ctx.token}"},
                    "return_key": "echoed",
                },
            },
        }
    )

    ctx = run(cfg)

    assert ctx["token"] == "${literal}"
    assert ctx["echoed"] == "${literal}"


def test_run_keeps_runtime_ctx_mandatory_placeholder_string_intact(
    tmp_path, monkeypatch
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "workflow": {
                "make_q": {
                    "callable": f"{steps.name}:make_mandatory_literal",
                    "return_key": "token",
                },
                "echo": {
                    "callable": f"{steps.name}:echo",
                    "kwargs": {"value": "${ctx.token}"},
                    "return_key": "echoed",
                },
            },
        }
    )

    ctx = run(cfg)

    assert ctx["token"] == "???"
    assert ctx["echoed"] == "???"


def test_run_keeps_runtime_ctx_tuple_values_opaque(tmp_path, monkeypatch):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "workflow": {
                "make_pair": {
                    "callable": f"{steps.name}:make_pair",
                    "kwargs": {},
                    "return_key": "pair",
                },
                "echo": {
                    "callable": f"{steps.name}:echo",
                    "kwargs": {"value": "${ctx.pair}"},
                    "return_key": "echoed",
                },
            },
        }
    )

    ctx = run(cfg)

    assert ctx["pair"] == ("left", "right")
    assert ctx["echoed"] == ("left", "right")
    assert isinstance(ctx["echoed"], tuple)


@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [
        (r"\${ctx.name}", "${ctx.name}"),
        (r"\\${ctx.name}", r"\Ada"),
        (r"\\\${ctx.name}", r"\${ctx.name}"),
        (r"\\\\${ctx.name}", r"\\Ada"),
    ],
)
def test_run_handles_backslash_escaped_ctx_interpolations(
    tmp_path, monkeypatch, raw_value, expected
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {"name": "Ada"},
            "workflow": {
                "echo": {
                    "callable": f"{steps.name}:echo",
                    "kwargs": {"value": raw_value},
                    "return_key": "echoed",
                },
            },
        }
    )

    ctx = run(cfg)

    assert ctx["echoed"] == expected


def test_run_preserves_escaped_indirect_ctx_interpolation_literals(
    tmp_path, monkeypatch
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "name_ref": r"\${ctx.name}",
            "workflow": {
                "echo": {
                    "callable": f"{steps.name}:echo",
                    "kwargs": {"value": "${name_ref}"},
                    "return_key": "echoed",
                },
            },
        }
    )

    ctx = run(cfg)

    assert ctx["echoed"] == "${ctx.name}"


def test_run_passes_runtime_ctx_object_values_through_kwargs(tmp_path, monkeypatch):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "workflow": {
                "client": {
                    "callable": f"{steps.name}:make_client",
                    "kwargs": {},
                    "return_key": "client",
                },
                "echo": {
                    "callable": f"{steps.name}:echo",
                    "kwargs": {"value": "${ctx.client}"},
                    "return_key": "echoed",
                },
            },
        }
    )

    ctx = run(cfg)

    assert ctx["echoed"] is ctx["client"]


def test_run_reports_missing_runtime_ctx_reference_as_domino_config_error(
    tmp_path, monkeypatch
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "workflow": {
                "echo": {
                    "callable": f"{steps.name}:echo",
                    "kwargs": {"value": "${ctx.missing}"},
                    "return_key": "echoed",
                },
            },
        }
    )

    with pytest.raises(DominoConfigError, match="echo.*ctx.missing"):
        run(cfg)


def test_run_wraps_step_execution_errors(tmp_path, monkeypatch):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "workflow": {
                "bad": {
                    "callable": f"{steps.name}:fail",
                    "kwargs": {},
                    "return_key": None,
                }
            },
        }
    )

    with pytest.raises(DominoExecutionError, match="bad") as exc_info:
        run(cfg)

    assert isinstance(exc_info.value.__cause__, RuntimeError)


@pytest.mark.parametrize("use_dict_config", [False, True])
def test_run_initial_ctx_direct_static_and_path_interpolations_parity(
    tmp_path, monkeypatch, use_dict_config
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    raw_cfg = {
        "work_dir": "/tmp/domino",
        "root": Path("/tmp/domino"),
        "ctx": {
            "work_dir": "${work_dir}",
            "output_dir": "${root}/output",
        },
        "workflow": {
            "base": {
                "callable": f"{steps.name}:make_base",
                "return_key": "base",
            },
        },
    }
    cfg = (
        OmegaConf.create(raw_cfg, flags={"allow_objects": True})
        if use_dict_config
        else raw_cfg
    )

    ctx = run(cfg)

    assert ctx["work_dir"] == "/tmp/domino"
    assert ctx["output_dir"] == "/tmp/domino/output"
    assert ctx["base"] == "/tmp/domino/base"


@pytest.mark.parametrize("use_dict_config", [False, True])
def test_run_initial_ctx_none_or_omitted_defaults_to_empty(
    tmp_path, monkeypatch, use_dict_config
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    for extra in ({}, {"ctx": None}):
        raw_cfg = {
            **extra,
            "workflow": {
                "make_name": {
                    "callable": f"{steps.name}:make_name",
                    "return_key": "name",
                }
            },
        }
        cfg = OmegaConf.create(raw_cfg) if use_dict_config else raw_cfg
        ctx = run(cfg)
        assert ctx == {"name": "Ada"}


@pytest.mark.parametrize("use_dict_config", [False, True])
@pytest.mark.parametrize(
    "bad_ctx",
    [[], "", 0, False, "???", {"a": "???"}, {"a": "${missing}"}],
)
def test_run_initial_ctx_rejects_invalid_and_missing_values(
    tmp_path, monkeypatch, use_dict_config, bad_ctx
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    raw_cfg = {
        "ctx": bad_ctx,
        "workflow": {
            "make_name": {"callable": f"{steps.name}:make_name"},
        },
    }
    cfg = OmegaConf.create(raw_cfg) if use_dict_config else raw_cfg

    with pytest.raises(DominoConfigError, match="ctx"):
        run(cfg)


@dataclass
class DataclassClient:
    prefix: str

    def fetch(self, value, **kwargs):
        return f"{self.prefix}:{value}"


def test_run_plain_mapping_initial_ctx_preserves_caller_containers_and_identity(
    tmp_path, monkeypatch
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)

    client = DataclassClient(prefix="dc")
    pair = ("left", "right")
    shared = ["${root}/output", "${missing}"]
    nested_ud = UserDict({"k": "${missing}"})
    opaque = object()

    cfg = {
        "root": "/tmp/domino",
        "ctx": {
            "work_dir": "${root}/work",
            "client": client,
            "pair": pair,
            "items": shared,
            "items_alias": shared,
            "items_ref": "${ctx.items}",
            "nested_ud": nested_ud,
            "opaque": opaque,
        },
        "workflow": {
            "mutate": {
                "callable": f"{steps.name}:append_shared",
                "kwargs": {"value": "added"},
                "return_key": "mutated",
            },
            "call_client": {
                "callable": "ctx:client.fetch",
                "kwargs": {"value": "${ctx.work_dir}"},
                "return_key": "fetched",
            },
        },
    }

    ctx = run(cfg)

    assert ctx["work_dir"] == "/tmp/domino/work"
    assert ctx["client"] is client
    assert ctx["pair"] is pair
    assert ctx["nested_ud"] is nested_ud
    assert ctx["nested_ud"]["k"] == "${missing}"
    assert ctx["opaque"] is opaque
    assert ctx["items"] is shared
    assert ctx["items_alias"] is shared
    assert ctx["mutated"] is shared
    assert shared == ["${root}/output", "${missing}", "added"]
    assert ctx["items_ref"] == ["${root}/output", "${missing}"]
    assert ctx["fetched"] == "dc:/tmp/domino/work"


def test_run_plain_mapping_whole_ctx_template_is_shallow(tmp_path, monkeypatch):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    shared = ["${missing}", "${root}/nested"]
    client = DataclassClient(prefix="tpl")
    cfg = {
        "root": "/tmp/domino",
        "base_ctx": {
            "work_dir": "${root}/out",
            "items": shared,
            "items_alias": shared,
            "client": client,
            "nested": {"x": "${missing}"},
            "items_copy": "${base_ctx.items}",
        },
        "ctx": "${base_ctx}",
        "workflow": {
            "base": {
                "callable": f"{steps.name}:make_base",
                "return_key": "base",
            },
            "call_client": {
                "callable": "ctx:client.fetch",
                "kwargs": {"value": "${ctx.work_dir}"},
                "return_key": "fetched",
            },
        },
    }

    ctx = run(cfg)

    assert ctx["work_dir"] == "/tmp/domino/out"
    assert ctx["items"] is shared
    assert ctx["items_alias"] is shared
    assert ctx["client"] is client
    assert ctx["items"] == ["${missing}", "${root}/nested"]
    assert ctx["nested"] == {"x": "${missing}"}
    assert ctx["items_copy"] == ["${missing}", "${root}/nested"]
    assert ctx["base"] == "/tmp/domino/out/base"
    assert ctx["fetched"] == "tpl:/tmp/domino/out"


def test_run_plain_mapping_whole_ctx_userdict_template_preserves_opaque_entries():
    shared = ["${missing}"]
    cfg = {
        "root": "/tmp/domino",
        "base_ctx": UserDict(
            {
                "work_dir": "${root}/out",
                "items": shared,
                "items_alias": shared,
            }
        ),
        "ctx": "${base_ctx}",
        "workflow": {},
    }

    ctx = run(cfg)

    assert ctx["work_dir"] == "${root}/out"
    assert ctx["items"] is shared
    assert ctx["items_alias"] is shared


@pytest.mark.parametrize("resolved_literal", ["???", "${root}"])
def test_run_plain_mapping_with_dictconfig_ctx_does_not_reparse_resolver_result(
    tmp_path, monkeypatch, resolved_literal
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    calls = 0

    def literal_resolver():
        nonlocal calls
        calls += 1
        return resolved_literal

    resolver_name = "test_domino_plain_dc_literal"
    OmegaConf.register_new_resolver(
        resolver_name,
        literal_resolver,
        replace=True,
        use_cache=False,
    )
    try:
        cfg = {
            "root": "/tmp/expanded",
            "ctx": OmegaConf.create({"token": f"${{{resolver_name}:}}"}),
            "workflow": {
                "echo": {
                    "callable": f"{steps.name}:echo",
                    "kwargs": {"value": "${ctx.token}"},
                    "return_key": "out",
                }
            },
        }

        ctx = run(cfg)

        assert ctx["token"] == resolved_literal
        assert ctx["out"] == resolved_literal
        assert calls == 1
    finally:
        OmegaConf.clear_resolver(resolver_name)


def test_run_plain_mapping_bracket_template_preserves_identity_and_ignores_literal_key():
    shared = ["${unused}"]
    client = DataclassClient(prefix="brk")
    cfg = {
        "root": "/tmp/domino",
        "base[template]": {"wrong": True},
        "base": {
            "template": {
                "work_dir": "${root}/out",
                "one": shared,
                "two": shared,
                "client": client,
            }
        },
        "ctx": "${base[template]}",
        "workflow": {},
    }

    ctx = run(cfg)

    assert ctx["work_dir"] == "/tmp/domino/out"
    assert ctx["one"] is shared
    assert ctx["two"] is shared
    assert ctx["client"] is client
    assert "wrong" not in ctx


def test_run_plain_mapping_nested_template_preserves_relative_parent():
    shared = ["${unused}"]
    cfg = {
        "owner": "root",
        "base": {
            "owner": "group",
            "template": {"token": "${..owner}", "items": shared},
        },
        "ctx": "${base.template}",
        "workflow": {},
    }

    ctx = run(cfg)

    assert ctx["token"] == "group"
    assert ctx["items"] is shared


def test_run_plain_mapping_embedded_dictconfig_supports_child_selection_and_schema_order():
    calls = 0

    def oneshot():
        nonlocal calls
        calls += 1
        return f"call-{calls}"

    resolver_name = "test_domino_embedded_wf_oneshot"
    OmegaConf.register_new_resolver(
        resolver_name,
        oneshot,
        replace=True,
        use_cache=False,
    )
    try:
        base = OmegaConf.create({"token": "value"})
        workflow = OmegaConf.create(
            {
                "first": {
                    "callable": "pprint:pformat",
                    "kwargs": {"object": "${base.token}"},
                },
                "second": {
                    "callable": "pprint:pformat",
                    "kwargs": {"object": f"${{{resolver_name}:}}"},
                },
            }
        )
        ctx = run({"base": base, "workflow": workflow})

        assert ctx["first"] == "'value'"
        assert ctx["second"] == "'call-1'"
        assert calls == 1

        bad_step = OmegaConf.create(
            {"callable": "pprint:pformat", "kwarg": "${missing}"}
        )
        with pytest.raises(DominoConfigError, match=r"unknown key\(s\): kwarg"):
            run({"workflow": {"bad": bad_step}})
    finally:
        OmegaConf.clear_resolver(resolver_name)


def test_run_plain_mapping_embedded_dictconfig_template_uses_first_resolver_result():
    calls = 0

    def make():
        nonlocal calls
        calls += 1
        return {"value": calls}

    resolver_name = "test_domino_embedded_make"
    OmegaConf.register_new_resolver(
        resolver_name,
        make,
        replace=True,
        use_cache=False,
    )
    try:
        ctx = run(
            {
                "base": OmegaConf.create({"target": f"${{{resolver_name}:}}"}),
                "ctx": "${base.target}",
                "workflow": {},
            }
        )

        assert ctx == {"value": 1}
        assert calls == 1
    finally:
        OmegaConf.clear_resolver(resolver_name)


def test_run_plain_mapping_list_indexed_template_preserves_identity_and_literals():
    shared = ["${unused}"]
    client = DataclassClient(prefix="lst")
    cfg = {
        "root": "/tmp/domino",
        "templates": [
            {
                "work_dir": "${root}/out",
                "a": shared,
                "b": shared,
                "client": client,
            }
        ],
        "ctx": "${templates[0]}",
        "workflow": {},
    }

    ctx = run(cfg)

    assert ctx["work_dir"] == "/tmp/domino/out"
    assert ctx["a"] is shared
    assert ctx["b"] is shared
    assert ctx["client"] is client
    assert ctx["a"] == ["${unused}"]


def test_run_plain_mapping_resolver_returning_external_dictconfig_ignores_caller_key():
    external = OmegaConf.create({"slot": {"token": "native"}})
    resolver_name = "test_domino_make_external_slot"
    OmegaConf.register_new_resolver(
        resolver_name,
        lambda: external.slot,
        replace=True,
        use_cache=False,
    )
    try:
        ctx = run(
            {
                "slot": {"token": "unrelated"},
                "ctx": f"${{{resolver_name}:}}",
                "workflow": {},
            }
        )

        assert ctx == {"token": "native"}
    finally:
        OmegaConf.clear_resolver(resolver_name)


@pytest.mark.parametrize("resolved_literal", ["???", "${outside}"])
def test_run_plain_mapping_embedded_dictconfig_kwargs_resolver_not_reparsed(
    resolved_literal,
):
    resolver_name = "test_domino_embedded_kw_literal"
    OmegaConf.register_new_resolver(
        resolver_name,
        lambda: resolved_literal,
        replace=True,
        use_cache=False,
    )
    try:
        kwargs = OmegaConf.create({"object": f"${{{resolver_name}:}}"})
        ctx = run(
            {
                "outside": "expanded",
                "workflow": {
                    "result": {
                        "callable": "pprint:pformat",
                        "kwargs": kwargs,
                    }
                },
            }
        )

        assert ctx["result"] == repr(resolved_literal)
    finally:
        OmegaConf.clear_resolver(resolver_name)


@pytest.mark.parametrize("resolved_literal", ["???", "${outside}"])
def test_run_plain_mapping_whole_ctx_resolver_returning_userdict_not_reparsed(
    resolved_literal,
):
    resolver_name = "test_domino_make_userdict"
    OmegaConf.register_new_resolver(
        resolver_name,
        lambda: UserDict({"token": resolved_literal}),
        replace=True,
        use_cache=False,
    )
    try:
        ctx = run(
            {
                "outside": "root",
                "ctx": f"${{{resolver_name}:}}",
                "workflow": {},
            }
        )

        assert ctx == {"token": resolved_literal}
    finally:
        OmegaConf.clear_resolver(resolver_name)


def test_run_plain_mapping_direct_dictconfig_ctx_uses_caller_root_consistently():
    parent = OmegaConf.create({"outside": "parent", "ctx": {"token": "${outside}"}})

    ctx = run(
        {
            "outside": "caller",
            "ctx": parent.ctx,
            "workflow": {
                "live": {
                    "callable": "pprint:pformat",
                    "kwargs": {"object": "${ctx.token}"},
                },
                "static": {
                    "callable": "pprint:pformat",
                    "kwargs": {"object": "${ctx}"},
                },
            },
        }
    )

    assert ctx["token"] == "caller"
    assert ctx["live"] == "'caller'"
    assert ctx["static"] == "{'token': 'caller'}"


def test_run_plain_mapping_direct_dictconfig_ctx_oneshot_resolver_called_once():
    remaining = ["only"]
    resolver_name = "test_domino_consume_oneshot"
    OmegaConf.register_new_resolver(
        resolver_name,
        lambda: remaining.pop(),
        replace=True,
        use_cache=False,
    )
    try:
        ctx = run(
            {
                "ctx": OmegaConf.create({"token": f"${{{resolver_name}:}}"}),
                "workflow": {},
            }
        )

        assert ctx == {"token": "only"}
        assert remaining == []
    finally:
        OmegaConf.clear_resolver(resolver_name)


def test_run_dict_config_whole_ctx_template_resolves_recursively(tmp_path, monkeypatch):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "root": "/tmp/domino",
            "base_ctx": {
                "work_dir": "${root}/out",
                "nested": {"x": "${root}/nested"},
            },
            "ctx": "${base_ctx}",
            "workflow": {
                "base": {
                    "callable": f"{steps.name}:make_base",
                    "return_key": "base",
                }
            },
        }
    )

    ctx = run(cfg)

    assert ctx["work_dir"] == "/tmp/domino/out"
    assert ctx["nested"] == {"x": "/tmp/domino/nested"}
    assert ctx["base"] == "/tmp/domino/out/base"


def test_run_plain_mapping_non_dict_top_level_ctx_resolves_direct_interpolation(
    tmp_path, monkeypatch
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = {
        "root": "/tmp/domino",
        "ctx": UserDict({"work_dir": "${root}/out"}),
        "workflow": {
            "base": {
                "callable": f"{steps.name}:make_base",
                "return_key": "base",
            }
        },
    }

    ctx = run(cfg)

    assert ctx["work_dir"] == "/tmp/domino/out"
    assert ctx["base"] == "/tmp/domino/out/base"


def test_run_dict_config_recursive_interpolation_and_child_parent_links(
    tmp_path, monkeypatch
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    calls = 0

    def uncached_flag():
        nonlocal calls
        calls += 1
        return False

    resolver_name = "test_domino_child_flag"
    OmegaConf.register_new_resolver(
        resolver_name,
        uncached_flag,
        replace=True,
        use_cache=False,
    )
    try:
        root = OmegaConf.create(
            {
                "work_dir": "/tmp/parent",
                "flag": f"${{{resolver_name}:}}",
                "job": {
                    "auto_bind_ctx": "${flag}",
                    "ctx": {
                        "work_dir": "${work_dir}",
                        "nested": {"path": "${work_dir}/nested"},
                    },
                    "workflow": {
                        "check": {
                            "callable": f"{steps.name}:accept_optional",
                            "kwargs": {"explicit": "${ctx.nested.path}"},
                            "return_key": "out",
                        }
                    },
                },
            }
        )

        ctx = run(root.job)
    finally:
        OmegaConf.clear_resolver(resolver_name)

    assert calls == 1
    assert ctx["work_dir"] == "/tmp/parent"
    assert ctx["nested"] == {"path": "/tmp/parent/nested"}
    assert ctx["out"] == {
        "work_dir": "default",
        "ctx": "no-ctx",
        "kwargs": {"explicit": "/tmp/parent/nested"},
    }


def test_run_auto_bind_ctx_false_disables_implicit_keeps_explicit_and_ctx_callables(
    tmp_path, monkeypatch
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = {
        "auto_bind_ctx": False,
        "ctx": {"work_dir": "/tmp/domino"},
        "workflow": {
            "client": {
                "callable": f"{steps.name}:make_client",
                "return_key": "client",
            },
            "check": {
                "callable": f"{steps.name}:accept_optional",
                "kwargs": {"passed": "${ctx.work_dir}"},
                "return_key": "checked",
            },
            "fetch": {
                "callable": "ctx:client.fetch",
                "kwargs": {"value": "${ctx.work_dir}"},
                "return_key": "fetched",
            },
        },
    }

    ctx = run(cfg)

    assert ctx["checked"] == {
        "work_dir": "default",
        "ctx": "no-ctx",
        "kwargs": {"passed": "/tmp/domino"},
    }
    assert ctx["fetched"] == "client:/tmp/domino"


def test_run_plain_mapping_interpolated_auto_bind_ctx_reuses_lazy_oc_once(
    tmp_path, monkeypatch
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    calls = 0

    def uncached_flag():
        nonlocal calls
        calls += 1
        return False

    resolver_name = "test_domino_plain_flag"
    OmegaConf.register_new_resolver(
        resolver_name,
        uncached_flag,
        replace=True,
        use_cache=False,
    )
    try:
        cfg = {
            "root": "/tmp/domino",
            "flag": f"${{{resolver_name}:}}",
            "auto_bind_ctx": "${flag}",
            "ctx": {"work_dir": "${root}/out"},
            "workflow": {
                "check": {
                    "callable": f"{steps.name}:accept_optional",
                    "return_key": "checked",
                }
            },
        }
        ctx = run(cfg)
    finally:
        OmegaConf.clear_resolver(resolver_name)

    assert calls == 1
    assert ctx["work_dir"] == "/tmp/domino/out"
    assert ctx["checked"] == {"work_dir": "default", "ctx": "no-ctx", "kwargs": {}}


@pytest.mark.parametrize("use_dict_config", [False, True])
@pytest.mark.parametrize("bad_toggle", ["false", 1, 0, None, [], "???"])
def test_run_rejects_non_boolean_or_missing_auto_bind_ctx(
    tmp_path, monkeypatch, use_dict_config, bad_toggle
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    raw_cfg = {
        "auto_bind_ctx": bad_toggle,
        "ctx": {},
        "workflow": {
            "make_name": {"callable": f"{steps.name}:make_name"},
        },
    }
    cfg = OmegaConf.create(raw_cfg) if use_dict_config else raw_cfg

    with pytest.raises(DominoConfigError, match="auto_bind_ctx"):
        run(cfg)


def test_run_rejects_unknown_step_keys_direct_template_and_broken_interpolation(
    tmp_path, monkeypatch
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)

    direct_cfg = {
        "ctx": {},
        "workflow": {
            "step_direct": {
                "callable": f"{steps.name}:make_name",
                "zeta": 1,
                "kwarg": "${missing}",
            }
        },
    }
    with pytest.raises(
        DominoConfigError,
        match=r"step_direct.*kwarg, zeta.*callable, kwargs, return_key",
    ):
        run(direct_cfg)

    tpl_cfg = OmegaConf.create(
        {
            "ctx": {},
            "bad_tpl": {
                "callable": f"{steps.name}:make_name",
                "kwarg": "${missing}",
            },
            "workflow": {
                "step_tpl": "${bad_tpl}",
            },
        }
    )
    with pytest.raises(
        DominoConfigError,
        match=r"step_tpl.*kwarg.*callable, kwargs, return_key",
    ):
        run(tpl_cfg)


@pytest.mark.parametrize(
    "step_cfg",
    [
        {"callable": "???"},
        {"callable": "steps.py:echo", "kwargs": {"value": "???"}},
        {"callable": "steps.py:echo", "return_key": "???"},
    ],
)
def test_run_rejects_mandatory_placeholder_in_step_fields(
    tmp_path, monkeypatch, step_cfg
):
    write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create({"ctx": {}, "workflow": {"bad_step": step_cfg}})

    with pytest.raises(DominoConfigError, match="bad_step"):
        run(cfg)


@pytest.mark.parametrize("bad_kwargs", [[], "", 0, False])
def test_run_rejects_falsy_non_mapping_step_kwargs(tmp_path, monkeypatch, bad_kwargs):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = {
        "ctx": {},
        "workflow": {
            "bad_kwargs_step": {
                "callable": f"{steps.name}:make_name",
                "kwargs": bad_kwargs,
            }
        },
    }

    with pytest.raises(DominoConfigError, match="bad_kwargs_step.*kwargs"):
        run(cfg)


@pytest.mark.parametrize(
    "workflow",
    [
        {"broken_step": "${missing_tpl}"},
        {
            "broken_step": {
                "callable": "steps.py:echo",
                "kwargs": {"value": "${missing_var}"},
            }
        },
    ],
)
def test_run_wraps_missing_step_interpolations_with_step_name(
    tmp_path, monkeypatch, workflow
):
    write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create({"ctx": {}, "workflow": workflow})

    with pytest.raises(DominoConfigError, match="broken_step"):
        run(cfg)


def test_run_validates_malformed_return_key_before_executing_callable(
    tmp_path, monkeypatch
):
    marker = tmp_path / "called.txt"
    steps = tmp_path / "side_effect_steps.py"
    steps.write_text(
        textwrap.dedent(
            f"""
            from pathlib import Path

            def side_effect(**kwargs):
                Path({str(marker)!r}).write_text("called", encoding="utf-8")
                return "ok"
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    cfg = {
        "ctx": {},
        "workflow": {
            "bad_return_key_step": {
                "callable": f"{steps.name}:side_effect",
                "return_key": ["ok", ""],
            }
        },
    }

    with pytest.raises(DominoConfigError, match="bad_return_key_step"):
        run(cfg)

    assert not marker.exists()


def _domino_resolver_names() -> list[str]:
    return [
        name
        for name in BaseContainer._resolvers
        if name.startswith(("_domino_ctx_", "_domino_callable_"))
    ]


@pytest.mark.parametrize("use_dict_config", [False, True])
def test_run_resolves_callable_interpolation_in_initial_ctx(use_dict_config):
    raw_cfg = {
        "ctx": {
            "length_fn": "${callable:builtins:len}",
        },
        "workflow": {
            "measure": {
                "callable": "pprint:pformat",
                "kwargs": {"object": "${ctx.length_fn}"},
            }
        },
    }
    cfg = OmegaConf.create(raw_cfg) if use_dict_config else raw_cfg

    ctx = run(cfg)

    assert ctx["length_fn"] is len
    assert ctx["measure"] == repr(len)
    assert not _domino_resolver_names()


def test_run_plain_mapping_initial_ctx_nested_callable_preserves_opaque_siblings():
    untouched = ["${missing}"]
    opaque = object()
    inner_bundle = ["${callable:builtins:len}", "${missing}"]
    cfg = {
        "bundle_ref": {
            "fn": "${callable:builtins:sum}",
            "opaque_ref": "${missing}",
        },
        "ctx": {
            "nested": {
                "bundle": inner_bundle,
                "untouched": untouched,
                "opaque": opaque,
            },
            "alias_bundle": "${bundle_ref}",
        },
        "workflow": {},
    }

    ctx = run(cfg)

    assert ctx["nested"]["bundle"] == [len, "${missing}"]
    assert ctx["nested"]["untouched"] is untouched
    assert ctx["nested"]["opaque"] is opaque
    assert ctx["alias_bundle"] == {"fn": sum, "opaque_ref": "${missing}"}
    assert inner_bundle == ["${callable:builtins:len}", "${missing}"]
    assert "_domino_callable_" not in repr(ctx)
    assert not _domino_resolver_names()


def test_run_dict_config_warm_cache_preserves_opaque_object_and_lock(
    tmp_path, monkeypatch
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    opaque = object()
    lock = threading.Lock()
    obj_calls = 0
    lock_calls = 0

    def get_obj():
        nonlocal obj_calls
        obj_calls += 1
        return opaque

    def get_lock():
        nonlocal lock_calls
        lock_calls += 1
        return lock

    obj_resolver = "test_domino_warm_obj"
    lock_resolver = "test_domino_warm_lock"
    OmegaConf.register_new_resolver(obj_resolver, get_obj, replace=True, use_cache=True)
    OmegaConf.register_new_resolver(
        lock_resolver, get_lock, replace=True, use_cache=True
    )
    try:
        root = OmegaConf.create(
            {
                "cached_obj": f"${{{obj_resolver}:}}",
                "cached_lock": f"${{{lock_resolver}:}}",
                "unrelated_callable": "${callable:builtins:len}",
                "job": {
                    "ctx": {
                        "obj": "${cached_obj}",
                        "lock": "${cached_lock}",
                    },
                    "workflow": {
                        "echo": {
                            "callable": f"{steps.name}:echo",
                            "kwargs": {"value": "${ctx.obj}"},
                            "return_key": "echoed",
                        }
                    },
                },
            }
        )
        assert root["cached_obj"] is opaque
        assert root["cached_lock"] is lock

        ctx = run(root.job)

        assert obj_calls == 1
        assert lock_calls == 1
        assert ctx["obj"] is opaque
        assert ctx["lock"] is lock
        assert ctx["echoed"] is opaque
        assert (
            root._get_node("unrelated_callable")._value() == "${callable:builtins:len}"
        )
        assert not _domino_resolver_names()
    finally:
        OmegaConf.clear_resolver(obj_resolver)
        OmegaConf.clear_resolver(lock_resolver)


def test_run_structured_dict_config_interpolated_ctx_uses_scoped_callable_resolver():
    @dataclass
    class StructuredCfg:
        ctx: dict[str, Any] = field(default_factory=dict)
        workflow: dict[str, Any] = field(default_factory=dict)

    OmegaConf.register_new_resolver(
        "callable",
        lambda *args: sum,
        replace=True,
        use_cache=False,
    )
    try:
        cfg = OmegaConf.structured(StructuredCfg)
        cfg["ctx"] = "${oc.select:missing,{fn:${callable:builtins:len}}}"

        ctx = run(cfg)

        assert ctx == {"fn": len}
        assert OmegaConf.has_resolver("callable")
        probe = OmegaConf.create({"x": "${callable:builtins:len}"})
        assert probe["x"] is sum
        assert not _domino_resolver_names()
    finally:
        OmegaConf.clear_resolver("callable")


def test_run_resolves_callable_interpolation_in_step_kwargs_direct_nested_indirect(
    tmp_path, monkeypatch
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "fn_ref": "${callable:builtins:len}",
            "workflow": {
                "direct": {
                    "callable": f"{steps.name}:echo",
                    "kwargs": {"value": "${callable:builtins:len}"},
                    "return_key": "direct",
                },
                "nested": {
                    "callable": f"{steps.name}:echo",
                    "kwargs": {
                        "value": {
                            "items": ["${callable:builtins:sum}", "${fn_ref}"],
                        }
                    },
                    "return_key": "nested",
                },
                "indirect": {
                    "callable": f"{steps.name}:echo",
                    "kwargs": {"value": "${fn_ref}"},
                    "return_key": "indirect",
                },
            },
        }
    )

    ctx = run(cfg)

    assert ctx["direct"] is len
    assert ctx["nested"] == {"items": [sum, len]}
    assert ctx["indirect"] is len


def test_run_resolves_ctx_callable_interpolation_dynamically_across_steps(
    tmp_path, monkeypatch
):
    steps = tmp_path / "dyn_steps.py"
    steps.write_text(
        textwrap.dedent(
            """
            class Greeter:
                def __init__(self, prefix):
                    self.prefix = prefix

                def greet(self, name):
                    return f"{self.prefix}:{name}"

            def make_greeter(prefix, **kwargs):
                return Greeter(prefix)

            def apply_fn(fn, value, **kwargs):
                return fn(value)

            def apply_nested(payload, value, **kwargs):
                return payload["fns"][0](value)
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "greeter_fn": "${callable:ctx:greeter.greet}",
            "workflow": {
                "g1": {
                    "callable": f"{steps.name}:make_greeter",
                    "kwargs": {"prefix": "hi"},
                    "return_key": "greeter",
                },
                "call1": {
                    "callable": f"{steps.name}:apply_fn",
                    "kwargs": {"fn": "${callable:ctx:greeter.greet}", "value": "Ada"},
                    "return_key": "r1",
                },
                "g2": {
                    "callable": f"{steps.name}:make_greeter",
                    "kwargs": {"prefix": "yo"},
                    "return_key": "greeter",
                },
                "call2": {
                    "callable": f"{steps.name}:apply_fn",
                    "kwargs": {"fn": "${greeter_fn}", "value": "Bob"},
                    "return_key": "r2",
                },
                "call3": {
                    "callable": f"{steps.name}:apply_nested",
                    "kwargs": {
                        "payload": {"fns": ["${greeter_fn}"]},
                        "value": "Eve",
                    },
                    "return_key": "r3",
                },
            },
        }
    )

    ctx = run(cfg)

    assert ctx["r1"] == "hi:Ada"
    assert ctx["r2"] == "yo:Bob"
    assert ctx["r3"] == "yo:Eve"


@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [
        (r"\${callable:builtins:len}", "${callable:builtins:len}"),
        (r"\\${callable:builtins:len}", rf"\{len}"),
        (r"\\\${callable:builtins:len}", r"\${callable:builtins:len}"),
        (r"\\\\${callable:builtins:len}", rf"\\{len}"),
        (r"\${callable:bad:missing}", "${callable:bad:missing}"),
        (r"\${callable:\${mod}:fn}", "${callable:${mod}:fn}"),
        (r"\${callable:${mod}:fn}", "${callable:builtins:fn}"),
    ],
)
def test_run_handles_backslash_escaped_callable_interpolations(
    tmp_path, monkeypatch, raw_value, expected
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "mod": "builtins",
            "ctx": {},
            "workflow": {
                "echo": {
                    "callable": f"{steps.name}:echo",
                    "kwargs": {"value": raw_value},
                    "return_key": "echoed",
                },
            },
        }
    )

    ctx = run(cfg)

    assert ctx["echoed"] == expected


@pytest.mark.parametrize("pre_register", [False, True])
def test_global_callable_resolver_is_never_polluted_and_scoped_resolvers_cleared(
    tmp_path, monkeypatch, pre_register
):
    sentinel = object()
    steps = tmp_path / "inspect_resolver.py"
    steps.write_text(
        textwrap.dedent(
            """
            from omegaconf import OmegaConf

            def check(**kwargs):
                return OmegaConf.has_resolver("callable")
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    if pre_register:
        OmegaConf.register_new_resolver(
            "callable",
            lambda *args: sentinel,
            replace=True,
            use_cache=False,
        )
    try:
        cfg = OmegaConf.create(
            {
                "ctx": {"fn": "${callable:builtins:len}"},
                "workflow": {
                    "check": {
                        "callable": f"{steps.name}:check",
                        "return_key": "had_global",
                    }
                },
            }
        )

        assert validate(cfg) == ["check"]
        assert OmegaConf.has_resolver("callable") is pre_register
        assert not _domino_resolver_names()

        ctx = run(cfg)
        assert ctx["fn"] is len
        assert ctx["had_global"] is pre_register
        assert OmegaConf.has_resolver("callable") is pre_register
        assert not _domino_resolver_names()

        if pre_register:
            assert OmegaConf.create({"x": "${callable:ignored}"})["x"] is sentinel

        failing_cfg = OmegaConf.create(
            {
                "ctx": {},
                "workflow": {
                    "boom": {
                        "callable": "no_such_module_domino:missing",
                    }
                },
            }
        )
        with pytest.raises(DominoLoadError, match="boom"):
            run(failing_cfg)
        with pytest.raises(DominoLoadError, match="boom"):
            validate(failing_cfg)
        assert OmegaConf.has_resolver("callable") is pre_register
        assert not _domino_resolver_names()
    finally:
        if pre_register:
            OmegaConf.clear_resolver("callable")


@pytest.mark.parametrize("use_dict_config", [False, True])
def test_run_rejects_ctx_callable_in_initial_ctx_with_load_error(use_dict_config):
    raw_cfg = {
        "ctx": {"fn": "${callable:ctx:obj.method}"},
        "workflow": {},
    }
    cfg = OmegaConf.create(raw_cfg) if use_dict_config else raw_cfg

    with pytest.raises(DominoLoadError, match=r"ctx:obj\.method"):
        run(cfg)
    assert not _domino_resolver_names()


@pytest.mark.parametrize("use_dict_config", [False, True])
def test_run_rejects_invalid_callable_spec_in_initial_ctx_with_load_error(
    use_dict_config,
):
    raw_cfg = {
        "ctx": {"fn": "${callable:no_such_module_domino:missing}"},
        "workflow": {},
    }
    cfg = OmegaConf.create(raw_cfg) if use_dict_config else raw_cfg

    with pytest.raises(DominoLoadError, match="no_such_module_domino:missing"):
        run(cfg)
    assert not _domino_resolver_names()


def test_run_rejects_invalid_callable_spec_in_step_kwargs_with_step_name():
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "workflow": {
                "load_step": {
                    "callable": "pprint:pformat",
                    "kwargs": {"object": "${callable:no_such_module_domino:missing}"},
                }
            },
        }
    )

    with pytest.raises(
        DominoLoadError, match=r"load_step.*no_such_module_domino:missing"
    ):
        run(cfg)
    assert not _domino_resolver_names()


def test_run_rejects_missing_runtime_ctx_callable_with_step_name():
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "workflow": {
                "dyn_step": {
                    "callable": "pprint:pformat",
                    "kwargs": {"object": "${callable:ctx:missing.fn}"},
                }
            },
        }
    )

    with pytest.raises(DominoLoadError, match=r"dyn_step.*ctx:missing\.fn"):
        run(cfg)
    assert not _domino_resolver_names()


@pytest.mark.parametrize(
    "expr",
    [
        "${callable:}",
        "${callable:123}",
        "${callable:a,b}",
    ],
)
@pytest.mark.parametrize("in_step", [False, True])
def test_run_rejects_malformed_callable_interpolation_args(expr, in_step):
    if in_step:
        cfg = OmegaConf.create(
            {
                "ctx": {},
                "workflow": {
                    "bad_arg": {
                        "callable": "pprint:pformat",
                        "kwargs": {"object": expr},
                    }
                },
            }
        )
        pattern = "bad_arg"
    else:
        cfg = OmegaConf.create({"ctx": {"fn": expr}, "workflow": {}})
        pattern = "callable interpolation"

    with pytest.raises(DominoLoadError, match=pattern):
        run(cfg)
    assert not _domino_resolver_names()


@pytest.mark.parametrize("use_dict_config", [False, True])
def test_validate_accepts_valid_workflow_without_executing_steps(
    tmp_path, monkeypatch, use_dict_config
):
    marker = tmp_path / "executed.txt"
    steps = tmp_path / "val_steps.py"
    steps.write_text(
        textwrap.dedent(
            f"""
            from pathlib import Path

            def side_effect(**kwargs):
                Path({str(marker)!r}).write_text("ran", encoding="utf-8")
                raise RuntimeError("must not run")
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    raw_cfg = {
        "ctx": {"init_fn": "${callable:builtins:len}"},
        "workflow": {
            "first": {
                "callable": f"{steps.name}:side_effect",
                "kwargs": {
                    "future": "${ctx.later}",
                    "out": "${ctx.dir}/file.txt",
                    "static_fn": "${callable:builtins:len}",
                    "ctx_fn": "${callable:ctx:client.fetch}",
                    "dyn_fn": "${callable:${ctx.spec}}",
                },
                "return_key": ["a", "${ctx.rk}"],
            },
            "second": {
                "callable": "ctx:client.fetch",
                "kwargs": "${ctx.dynamic_kwargs}",
                "return_key": "${ctx.out_key}",
            },
            "third": {
                "callable": "${ctx.spec}",
                "return_key": "later",
            },
        },
    }
    cfg = OmegaConf.create(raw_cfg) if use_dict_config else raw_cfg

    assert validate(cfg) == ["first", "second", "third"]
    assert not marker.exists()
    assert not _domino_resolver_names()


def test_validate_empty_workflow_returns_empty_list():
    assert validate({"workflow": {}}) == []
    assert validate(OmegaConf.create({"workflow": {}})) == []


def test_validate_dict_config_does_not_populate_caller_cold_resolver_cache():
    calls = 0

    def cached_value():
        nonlocal calls
        calls += 1
        return calls

    resolver_name = "test_domino_validate_cold_cache"
    OmegaConf.register_new_resolver(
        resolver_name,
        cached_value,
        replace=True,
        use_cache=True,
    )
    try:
        cfg = OmegaConf.create(
            {
                "ctx": {"x": f"${{{resolver_name}:}}"},
                "workflow": {
                    "show": {
                        "callable": "pprint:pformat",
                        "kwargs": {"object": "${ctx.x}"},
                    }
                },
            }
        )

        assert validate(cfg) == ["show"]
        assert dict(cfg._metadata.resolver_cache) == {}

        ctx = run(cfg)
        assert ctx["x"] == 2
        assert calls == 2
    finally:
        OmegaConf.clear_resolver(resolver_name)


@pytest.mark.parametrize(
    ("bad_cfg", "exc_type", "pattern"),
    [
        (["not", "a", "mapping"], DominoConfigError, "mapping"),
        ({"auto_bind_ctx": "no", "workflow": {}}, DominoConfigError, "auto_bind_ctx"),
        ({"ctx": "bad", "workflow": {}}, DominoConfigError, "ctx"),
        ({"ctx": {"a": "${missing}"}, "workflow": {}}, DominoConfigError, "ctx"),
        ({"ctx": {}}, DominoConfigError, "workflow"),
        ({"workflow": "not-a-map"}, DominoConfigError, "workflow"),
        (
            {"workflow": {"s": {"callable": "builtins:len", "extra": 1}}},
            DominoConfigError,
            r"s.*extra",
        ),
        ({"workflow": {"s": {}}}, DominoConfigError, r"s.*callable"),
        (
            {"workflow": {"s": {"callable": "builtins:len", "kwargs": []}}},
            DominoConfigError,
            r"s.*kwargs",
        ),
        (
            {"workflow": {"s": {"callable": "builtins:len", "return_key": ""}}},
            DominoConfigError,
            "s",
        ),
        (
            {
                "workflow": {
                    "s": {"callable": "builtins:len", "kwargs": {"x": "${missing}"}}
                }
            },
            DominoConfigError,
            "s",
        ),
        (
            {"workflow": {"s": {"callable": "builtins:len", "kwargs": {"x": "???"}}}},
            DominoConfigError,
            "s",
        ),
        (
            {
                "workflow": {
                    "s": {"callable": "builtins:len", "kwargs": {"x": "${ctx.}"}}
                }
            },
            DominoConfigError,
            r"s.*ctx\.",
        ),
        (
            {
                "workflow": {
                    "s": {"callable": "builtins:len", "kwargs": {"x": "${ctx..a}"}}
                }
            },
            DominoConfigError,
            r"s.*ctx\.\.a",
        ),
        (
            {
                "workflow": {
                    "s": {"callable": "builtins:len", "kwargs": {"x": "${ctx.a.}"}}
                }
            },
            DominoConfigError,
            r"s.*ctx\.a\.",
        ),
        (
            {
                "workflow": {
                    "s": {"callable": "builtins:len", "kwargs": {"x": "${ctx.a..b}"}}
                }
            },
            DominoConfigError,
            r"s.*ctx\.a\.\.b",
        ),
        (
            {"workflow": {"s": {"callable": "no_such_module_domino:missing"}}},
            DominoLoadError,
            r"s.*no_such_module_domino:missing",
        ),
        (
            {
                "ctx": {"fn": "${callable:no_such_module_domino:missing}"},
                "workflow": {},
            },
            DominoLoadError,
            "no_such_module_domino:missing",
        ),
        (
            {
                "workflow": {
                    "s": {
                        "callable": "builtins:len",
                        "kwargs": {"x": "${callable:no_such_module_domino:missing}"},
                    }
                }
            },
            DominoLoadError,
            r"s.*no_such_module_domino:missing",
        ),
        (
            {"workflow": {"s": {"callable": "ctx:"}}},
            DominoLoadError,
            r"s.*ctx:",
        ),
        (
            {"workflow": {"s": {"callable": "ctx:.a"}}},
            DominoLoadError,
            r"s.*ctx:\.a",
        ),
        (
            {"workflow": {"s": {"callable": "ctx:a."}}},
            DominoLoadError,
            r"s.*ctx:a\.",
        ),
        (
            {"workflow": {"s": {"callable": "ctx:a..b"}}},
            DominoLoadError,
            r"s.*ctx:a\.\.b",
        ),
        (
            {
                "workflow": {
                    "s": {
                        "callable": "builtins:len",
                        "kwargs": {"x": "${callable:ctx:}"},
                    }
                }
            },
            DominoLoadError,
            r"s.*ctx:",
        ),
        (
            {
                "workflow": {
                    "s": {
                        "callable": "builtins:len",
                        "kwargs": {"x": "${callable:ctx:.a}"},
                    }
                }
            },
            DominoLoadError,
            r"s.*ctx:\.a",
        ),
        (
            {
                "workflow": {
                    "s": {
                        "callable": "builtins:len",
                        "kwargs": {"x": "${callable:ctx:a..b}"},
                    }
                }
            },
            DominoLoadError,
            r"s.*ctx:a\.\.b",
        ),
        (
            {"workflow": {"s": {"callable": ":${ctx.target}"}}},
            DominoLoadError,
            "s",
        ),
        (
            {
                "workflow": {
                    "s": {
                        "callable": "builtins:len",
                        "kwargs": {"x": "${callable::${ctx.target}}"},
                    }
                }
            },
            DominoLoadError,
            "s",
        ),
        (
            {"workflow": {"s": {"callable": "${ctx.mod}:"}}},
            DominoLoadError,
            "s",
        ),
        (
            {
                "workflow": {
                    "s": {
                        "callable": "builtins:len",
                        "kwargs": {"x": "${callable:${ctx.mod}:}"},
                    }
                }
            },
            DominoLoadError,
            "s",
        ),
        (
            {"workflow": {"s": {"callable": "mod:${ctx.a}..b"}}},
            DominoLoadError,
            "s",
        ),
        (
            {
                "workflow": {
                    "s": {
                        "callable": "builtins:len",
                        "kwargs": {"x": "${callable:mod:${ctx.a}..b}"},
                    }
                }
            },
            DominoLoadError,
            "s",
        ),
        (
            {"workflow": {"s": {"callable": "mod:.${ctx.a}"}}},
            DominoLoadError,
            "s",
        ),
        (
            {"workflow": {"s": {"callable": "mod:${ctx.a}."}}},
            DominoLoadError,
            "s",
        ),
        (
            {"workflow": {"s": {"callable": "ctx:.${ctx.meth}"}}},
            DominoLoadError,
            "s",
        ),
        (
            {"workflow": {"s": {"callable": "ctx:${ctx.obj}..m"}}},
            DominoLoadError,
            "s",
        ),
        (
            {"workflow": {"s": {"callable": "${oc.select:${ctx.pick}}"}}},
            DominoConfigError,
            r"s.*callable",
        ),
    ],
)
def test_validate_rejects_invalid_configs_and_specs(bad_cfg, exc_type, pattern):
    with pytest.raises(exc_type, match=pattern):
        validate(bad_cfg)
    assert not _domino_resolver_names()


def test_run_logs_step_and_workflow_elapsed_timings(tmp_path, monkeypatch, caplog):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    ticks = iter([10.00, 10.00, 10.01, 10.01, 10.04, 10.05])
    monkeypatch.setattr(runner_module.time, "perf_counter", lambda: next(ticks))

    cfg = OmegaConf.create(
        {
            "ctx": {},
            "workflow": {
                "first": {
                    "callable": f"{steps.name}:make_name",
                    "return_key": "name",
                },
                "second": {
                    "callable": f"{steps.name}:echo",
                    "kwargs": {"value": "${ctx.name}"},
                    "return_key": "out",
                },
            },
        }
    )

    with caplog.at_level(logging.INFO, logger="domino.runner"):
        run(cfg)

    assert [record.getMessage() for record in caplog.records] == [
        "Start running step first...",
        "Finish step first (0.01s).",
        "Start running step second...",
        "Finish step second (0.03s).",
        "Finished workflow (2 steps, 0.05s).",
    ]


def test_run_does_not_log_finished_workflow_when_step_raises(
    tmp_path, monkeypatch, caplog
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {},
            "workflow": {
                "bad": {
                    "callable": f"{steps.name}:fail",
                }
            },
        }
    )

    with caplog.at_level(logging.INFO, logger="domino.runner"):
        with pytest.raises(DominoExecutionError, match="bad"):
            run(cfg)

    assert not any(
        "Finished workflow" in record.getMessage() for record in caplog.records
    )


@pytest.mark.parametrize("auto_bind_ctx", [True, False])
def test_run_type_error_includes_bound_kwargs_keys_and_auto_bind_flag(
    tmp_path, monkeypatch, auto_bind_ctx
):
    steps = tmp_path / "sig_steps.py"
    steps.write_text(
        textwrap.dedent(
            """
            def target(a, b=1):
                return a
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    cfg = {
        "auto_bind_ctx": auto_bind_ctx,
        "ctx": {"a": 1},
        "workflow": {
            "bad_sig": {
                "callable": f"{steps.name}:target",
                "kwargs": {"zeta": 2, "alpha": 3},
            }
        },
    }

    with pytest.raises(DominoExecutionError) as exc_info:
        run(cfg)

    msg = str(exc_info.value)
    expected_keys = ["a", "alpha", "zeta"] if auto_bind_ctx else ["alpha", "zeta"]
    assert "bad_sig" in msg
    assert f"{steps.name}:target" in msg
    assert f"bound kwargs keys {expected_keys}" in msg
    assert f"auto_bind_ctx={auto_bind_ctx}" in msg
    assert "unexpected keyword argument" in msg
    assert isinstance(exc_info.value.__cause__, TypeError)


def test_run_type_error_sorts_mixed_type_bound_kwargs_keys():
    cfg = {
        "ctx": {},
        "workflow": {
            "mixed_keys": {
                "callable": "pprint:pformat",
                "kwargs": {"object": "ok", 1: "invalid"},
            }
        },
    }

    with pytest.raises(DominoExecutionError) as exc_info:
        run(cfg)

    msg = str(exc_info.value)
    assert "mixed_keys" in msg
    assert "pprint:pformat" in msg
    assert "bound kwargs keys [1, 'object']" in msg
    assert isinstance(exc_info.value.__cause__, TypeError)


def test_embedded_structured_kwargs_with_ctx_preserves_runtime_value_and_validates():
    @dataclass
    class Options:
        object: int = II("ctx.value")

    str_cfg = {
        "ctx": {"value": "10"},
        "workflow": {
            "show": {
                "callable": "pprint:pformat",
                "kwargs": OmegaConf.structured(Options),
            }
        },
    }
    float_cfg = {
        "ctx": {"value": 10.5},
        "workflow": {
            "show": {
                "callable": "pprint:pformat",
                "kwargs": OmegaConf.structured(Options),
            }
        },
    }
    int_cfg = {
        "ctx": {"value": 10},
        "workflow": {
            "show": {
                "callable": "pprint:pformat",
                "kwargs": OmegaConf.structured(Options),
            }
        },
    }

    assert validate(str_cfg) == ["show"]
    assert validate(int_cfg) == ["show"]
    assert run(str_cfg)["show"] == "'10'"
    assert run(float_cfg)["show"] == "10.5"
    assert run(int_cfg)["show"] == "10"


def test_embedded_dictconfig_with_userdict_runtime_ctx_resolves_and_validates():
    kwargs = OmegaConf.create(
        {"object": UserDict({"ref": "${ctx.value}"})},
        flags={"allow_objects": True},
    )
    cfg = {
        "ctx": {"value": 10},
        "workflow": {"show": {"callable": "pprint:pformat", "kwargs": kwargs}},
    }

    assert validate(cfg) == ["show"]
    assert run(cfg)["show"] == "{'ref': 10}"

    bad_kwargs = OmegaConf.create(
        {"object": UserDict({"ref": "${ctx.value..part}"})},
        flags={"allow_objects": True},
    )
    bad_cfg = {
        "ctx": {"value": 10},
        "workflow": {"show": {"callable": "pprint:pformat", "kwargs": bad_kwargs}},
    }
    with pytest.raises(DominoConfigError, match="show.*ctx.value..part"):
        validate(bad_cfg)
    with pytest.raises(DominoConfigError, match="show.*ctx.value..part"):
        run(bad_cfg)


def test_embedded_structured_kwargs_plain_alias_to_ctx_validates_and_keeps_static_checks(
    tmp_path, monkeypatch
):
    steps = tmp_path / "typed_steps.py"
    steps.write_text(
        textwrap.dedent(
            """
            def collect(count, ratio, flag, items):
                return {"count": count, "ratio": ratio, "flag": flag, "items": items}
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    @dataclass
    class AliasedOptions:
        count: int = II("count_ref")
        ratio: float = II("ratio_ref")
        flag: bool = II("flag_ref")
        items: list[int] = field(default_factory=lambda: [1, II("count_ref")])

    cfg = {
        "count_ref": "${ctx.count}",
        "ratio_ref": "${ctx.ratio}",
        "flag_ref": "${ctx.flag}",
        "ctx": {"count": 10, "ratio": 2.5, "flag": True},
        "workflow": {
            "collect": {
                "callable": f"{steps.name}:collect",
                "kwargs": OmegaConf.structured(AliasedOptions),
            }
        },
    }

    assert validate(cfg) == ["collect"]
    assert run(cfg)["collect"] == {
        "count": 10,
        "ratio": 2.5,
        "flag": True,
        "items": [1, 10],
    }

    @dataclass
    class MixedBadOptions:
        count: int = II("count_ref")
        bad: int = II("bad_static")

    bad_cfg = {
        "count_ref": "${ctx.count}",
        "bad_static": "not_an_int",
        "ctx": {"count": 10},
        "workflow": {
            "collect": {
                "callable": f"{steps.name}:collect",
                "kwargs": OmegaConf.structured(MixedBadOptions),
            }
        },
    }
    with pytest.raises(DominoConfigError, match="collect"):
        validate(bad_cfg)

    calls = 0

    def once():
        nonlocal calls
        calls += 1
        if calls > 1:
            raise RuntimeError("resolver invoked twice")
        return "probe"

    @dataclass
    class OnceWithAliasOptions:
        object: str = "${test_domino_validate_once:}"
        depth: int = II("depth_ref")

    once_cfg = {
        "depth_ref": "${ctx.depth}",
        "ctx": {"depth": 2},
        "workflow": {
            "show": {
                "callable": "pprint:pformat",
                "kwargs": OmegaConf.structured(OnceWithAliasOptions),
            },
        },
    }
    OmegaConf.register_new_resolver(
        "test_domino_validate_once",
        once,
        replace=True,
        use_cache=False,
    )
    try:
        assert validate(once_cfg) == ["show"]
        assert calls == 1
    finally:
        OmegaConf.clear_resolver("test_domino_validate_once")


@pytest.mark.parametrize("api", [run, validate])
def test_unrelated_active_load_error_does_not_mask_config_error(api):
    cfg = {
        "workflow": {
            "show": {
                "callable": "pprint:pformat",
                "kwargs": {"object": "${missing}"},
            }
        }
    }

    try:
        raise DominoLoadError("earlier unrelated failure")
    except DominoLoadError:
        with pytest.raises(DominoConfigError, match="show.*missing"):
            api(cfg)


class _CustomSequence(Sequence[Any]):
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def __getitem__(self, index: Any) -> Any:
        return self._items[index]

    def __len__(self) -> int:
        return len(self._items)


class _NoDeepCopy:
    def __init__(self) -> None:
        self.calls = 0

    def __deepcopy__(self, memo: dict[int, Any]) -> Any:
        self.calls += 1
        raise AssertionError("opaque object must not be deepcopied")


@pytest.mark.parametrize("use_dict_config", [False, True])
@pytest.mark.parametrize("extra", [{}, {"objective": None}])
def test_resolve_objective_omitted_or_none_returns_none(use_dict_config, extra):
    raw_cfg = {**extra, "workflow": {}}
    cfg = OmegaConf.create(raw_cfg) if use_dict_config else raw_cfg

    assert validate(cfg) == []
    assert resolve_objective(cfg, {}) is None
    assert not _domino_resolver_names()


@pytest.mark.parametrize("use_dict_config", [False, True])
def test_resolve_objective_scalar_preserves_types_and_identity(use_dict_config):
    opaque = object()
    pair = (1, 2)
    ctx: dict[str, Any] = {
        "loss": 0.25,
        "flag": False,
        "zero": 0,
        "zero_float": 0.0,
        "none_val": None,
        "pair": pair,
        "opaque": opaque,
        "nested": {"scores": [10, (20, 30)], "lc": OmegaConf.create([40, 50])},
        "obj": SimpleNamespace(metrics={"f1": 0.9}),
    }
    cases = [
        ("ctx.loss", 0.25, float),
        ("ctx.flag", False, bool),
        ("ctx.zero", 0, int),
        ("ctx.zero_float", 0.0, float),
        ("ctx.none_val", None, type(None)),
        ("ctx.pair", pair, tuple),
        ("ctx.opaque", opaque, object),
        ("ctx.nested.scores.0", 10, int),
        ("ctx.nested.scores.1.1", 30, int),
        ("ctx.nested.lc.1", 50, int),
        ("ctx.obj.metrics.f1", 0.9, float),
    ]
    for spec, expected, expected_type in cases:
        raw_cfg = {"objective": spec, "workflow": {}}
        cfg = OmegaConf.create(raw_cfg) if use_dict_config else raw_cfg
        assert validate(cfg) == []
        result = resolve_objective(cfg, ctx)
        assert result == expected
        assert type(result) is expected_type
        if expected in (opaque, pair):
            assert result is expected


def test_resolve_objective_supports_userdict_and_mappingproxy_cfg_and_ctx():
    ctx = MappingProxyType({"metrics": UserDict({"loss": 1.5})})
    cfg_ud = UserDict({"objective": "ctx.metrics.loss", "workflow": {}})
    cfg_mp = MappingProxyType({"objective": "ctx.metrics.loss", "workflow": {}})

    assert resolve_objective(cfg_ud, ctx) == 1.5
    assert resolve_objective(cfg_mp, ctx) == 1.5
    assert validate(cfg_ud) == []
    assert validate(cfg_mp) == []


@pytest.mark.parametrize(
    "raw_objective",
    [
        ["ctx.loss"],
        ("ctx.loss",),
        UserList(["ctx.loss"]),
        OmegaConf.create(["ctx.loss"]),
        _CustomSequence(["ctx.loss"]),
    ],
)
def test_resolve_objective_single_element_sequence_returns_single_tuple(raw_objective):
    pair = (1, 2)
    cfg = {"objective": raw_objective, "workflow": {}}
    result = resolve_objective(cfg, {"loss": pair})
    assert result == (pair,)
    assert isinstance(result, tuple)
    assert len(result) == 1
    assert result[0] is pair


@pytest.mark.parametrize("use_dict_config", [False, True])
def test_resolve_objective_multi_element_sequence_preserves_order_and_identity(
    use_dict_config,
):
    opaque = object()
    raw_cfg = {
        "objective": ["ctx.loss", "ctx.flag", "ctx.none_val", "ctx.opaque", "ctx.n"],
        "workflow": {},
    }
    cfg = OmegaConf.create(raw_cfg) if use_dict_config else raw_cfg
    ctx = {"loss": 0.1, "flag": True, "none_val": None, "opaque": opaque, "n": 7}

    assert validate(cfg) == []
    result = resolve_objective(cfg, ctx)
    assert result == (0.1, True, None, opaque, 7)
    assert isinstance(result, tuple)
    assert result[1] is True
    assert result[2] is None
    assert result[3] is opaque
    assert type(result[4]) is int


@pytest.mark.parametrize("use_dict_config", [False, True])
@pytest.mark.parametrize(
    ("raw_cfg", "ctx", "expected"),
    [
        (
            {
                "target": "ctx.loss",
                "objective": "${target}",
                "workflow": {},
            },
            {"loss": 0.5},
            0.5,
        ),
        (
            {
                "metric": "loss",
                "objective": "ctx.${metric}",
                "workflow": {},
            },
            {"loss": 0.25},
            0.25,
        ),
        (
            {
                "group": "val",
                "metric": "acc",
                "objective": "ctx.${group}.${metric}",
                "workflow": {},
            },
            {"val": {"acc": 0.91}},
            0.91,
        ),
        (
            {
                "metric": "loss",
                "targets": ["ctx.${metric}", "ctx.acc"],
                "objective": "${targets}",
                "workflow": {},
            },
            {"loss": 0.2, "acc": 0.8},
            (0.2, 0.8),
        ),
        (
            {
                "metric": "acc",
                "objective": ["ctx.loss", "ctx.${metric}"],
                "workflow": {},
            },
            {"loss": 0.2, "acc": 0.8},
            (0.2, 0.8),
        ),
        (
            {
                "target": None,
                "objective": "${target}",
                "workflow": {},
            },
            {},
            None,
        ),
    ],
)
def test_resolve_objective_static_omegaconf_interpolations(
    use_dict_config, raw_cfg, ctx, expected
):
    cfg = OmegaConf.create(raw_cfg) if use_dict_config else raw_cfg
    assert validate(cfg) == []
    assert resolve_objective(cfg, ctx) == expected
    assert not _domino_resolver_names()


def test_resolve_objective_plain_mapping_special_containers_and_interpolations():
    ctx = {"loss": 0.3, "acc": 0.9}
    other = OmegaConf.create({"metric": "other", "targets": ["ctx.${metric}"]})
    configs = [
        (
            {
                "metric": "loss",
                "objective": ("ctx.${metric}", "ctx.acc"),
                "workflow": {},
            },
            (0.3, 0.9),
        ),
        (
            {
                "metric": "loss",
                "objective": UserList(["ctx.${metric}", "ctx.acc"]),
                "workflow": {},
            },
            (0.3, 0.9),
        ),
        (
            {
                "metric": "loss",
                "objective": _CustomSequence(["ctx.${metric}", "ctx.acc"]),
                "workflow": {},
            },
            (0.3, 0.9),
        ),
        (
            {
                "metric": "loss",
                "objective": other.targets,
                "workflow": {},
            },
            (0.3,),
        ),
        (
            {
                "nested": UserDict({"metric": "acc"}),
                "objective": "ctx.${nested.metric}",
                "workflow": {},
            },
            0.9,
        ),
        (
            {
                "metric": "loss",
                "targets": UserList(["ctx.${metric}", "ctx.acc"]),
                "objective": "${targets}",
                "workflow": {},
            },
            (0.3, 0.9),
        ),
        (
            {
                "target": "ctx.loss",
                "objective": [DictConfig("${target}"), "ctx.acc"],
                "workflow": {},
            },
            (0.3, 0.9),
        ),
    ]
    for cfg, expected in configs:
        assert validate(cfg) == []
        assert resolve_objective(cfg, ctx) == expected
    assert other.targets._parent is other
    assert other.targets[0] == "ctx.other"


def test_resolve_objective_sub_dictconfig_and_struct_readonly_configs():
    root = OmegaConf.create(
        {
            "metric": "loss",
            "group": {
                "metric": "acc",
                "job": {
                    "objective": ["ctx.${...metric}", "ctx.${....metric}"],
                    "ctx": {},
                    "workflow": {},
                },
            },
        }
    )
    OmegaConf.set_struct(root.group.job, True)
    OmegaConf.set_readonly(root.group.job, True)

    assert validate(root.group.job) == []
    assert resolve_objective(root.group.job, {"acc": 0.9, "loss": 0.1}) == (0.9, 0.1)

    ul = UserList(["ctx.${metric}"])
    dc_with_ul = OmegaConf.create(
        {"metric": "loss", "objective": ul, "workflow": {}},
        flags={"allow_objects": True},
    )
    OmegaConf.set_struct(dc_with_ul, True)
    OmegaConf.set_readonly(dc_with_ul, True)

    assert validate(dc_with_ul) == []
    assert resolve_objective(dc_with_ul, {"loss": 0.4}) == (0.4,)
    assert isinstance(dc_with_ul._get_node("objective")._value(), UserList)
    assert list(ul) == ["ctx.${metric}"]


def test_resolve_objective_ignores_unrelated_workflow_and_does_not_deepcopy_opaque():
    opaque = _NoDeepCopy()
    plain_cfg = {
        "metric": "loss",
        "objective": "ctx.${metric}",
        "ctx": {"opaque": opaque},
        "workflow": {
            "bad": {
                "callable": "no_such_module_domino:missing",
                "kwargs": {"x": "${ctx.later}", "y": "${missing}"},
            }
        },
    }
    assert resolve_objective(plain_cfg, {"loss": 1.25}) == 1.25
    assert opaque.calls == 0

    dc_cfg = OmegaConf.create(
        {
            "objective": "ctx.loss",
            "ctx": {"opaque": opaque},
            "workflow": {
                "bad": {
                    "callable": "no_such_module_domino:missing",
                    "kwargs": {"x": "${ctx.later}", "y": "${missing}"},
                }
            },
        },
        flags={"allow_objects": True},
    )
    assert resolve_objective(dc_cfg, {"loss": 2.5}) == 2.5
    assert opaque.calls == 0


def test_validate_objective_preserves_cold_and_warm_resolver_cache():
    calls = 0

    def cached_metric() -> str:
        nonlocal calls
        calls += 1
        return "loss"

    resolver_name = "test_domino_objective_cache"
    OmegaConf.register_new_resolver(
        resolver_name,
        cached_metric,
        replace=True,
        use_cache=True,
    )
    try:
        root = OmegaConf.create(
            {
                "metric": f"${{{resolver_name}:}}",
                "job": {
                    "objective": "ctx.${metric}",
                    "ctx": {},
                    "workflow": {},
                },
            }
        )
        assert validate(root.job) == []
        assert dict(root._metadata.resolver_cache) == {}
        assert dict(root.job._metadata.resolver_cache) == {}
        assert calls == 1

        # Warm the cache once on root and verify validate() reuses it without re-calling.
        assert root["metric"] == "loss"
        assert calls == 2
        assert validate(root.job) == []
        assert calls == 2
        assert resolve_objective(root.job, {"loss": 0.75}) == 0.75
        assert calls == 2
    finally:
        OmegaConf.clear_resolver(resolver_name)


def test_validate_objective_no_interpolation_does_not_clone_or_touch_cache():
    opaque = _NoDeepCopy()
    cfg = OmegaConf.create(
        {
            "objective": ["ctx.loss", "ctx.acc"],
            "unused": "${test_domino_never_called:}",
            "ctx": {"opaque": opaque},
            "workflow": {},
        },
        flags={"allow_objects": True},
    )

    called = False

    def never_called() -> str:
        nonlocal called
        called = True
        return "x"

    OmegaConf.register_new_resolver(
        "test_domino_never_called",
        never_called,
        replace=True,
        use_cache=True,
    )
    try:
        assert validate(cfg) == []
        assert not called
        assert dict(cfg._metadata.resolver_cache) == {}
        assert opaque.calls == 0
    finally:
        OmegaConf.clear_resolver("test_domino_never_called")


def test_run_returns_full_ctx_unchanged_with_objective_configured(
    tmp_path, monkeypatch
):
    steps = write_steps(tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg = OmegaConf.create(
        {
            "ctx": {"work_dir": "/tmp/work"},
            "objective": ["ctx.size", "ctx.value"],
            "workflow": {
                "func1": {
                    "callable": f"{steps.name}:make_base",
                    "return_key": None,
                },
                "func2": {
                    "callable": f"{steps.name}:split_value",
                    "return_key": ["value", "size"],
                },
            },
        }
    )

    assert validate(cfg) == ["func1", "func2"]
    ctx = run(cfg)
    assert set(ctx.keys()) == {"work_dir", "func1", "value", "size"}
    assert ctx["value"] == "/tmp/work/base"
    assert ctx["size"] == len("/tmp/work/base")
    assert resolve_objective(cfg, ctx) == (len("/tmp/work/base"), "/tmp/work/base")


@pytest.mark.parametrize(
    "bad_cfg",
    [
        None,
        ["not", "a", "mapping"],
        "not-a-mapping",
        123,
        OmegaConf.create(["not", "a", "mapping"]),
        DictConfig(None),
        DictConfig("???"),
    ],
)
def test_resolve_objective_rejects_non_mapping_cfg(bad_cfg):
    with pytest.raises(DominoConfigError, match=r"^Config must be a mapping\.$"):
        resolve_objective(bad_cfg, {})


@pytest.mark.parametrize(
    "bad_ctx",
    [
        None,
        [],
        "bad",
        123,
        OmegaConf.create(["a"]),
        DictConfig(None),
        DictConfig("???"),
    ],
)
@pytest.mark.parametrize("cfg", [{"workflow": {}}, {"objective": "ctx.loss"}])
def test_resolve_objective_rejects_non_mapping_ctx(bad_ctx, cfg):
    with pytest.raises(DominoConfigError, match=r"objective.*ctx") as exc_info:
        resolve_objective(cfg, bad_ctx)
    assert "Workflow step" not in str(exc_info.value)


@pytest.mark.parametrize("use_dict_config", [False, True])
@pytest.mark.parametrize(
    "bad_objective",
    [
        0,
        1.5,
        True,
        False,
        {"path": "ctx.loss"},
        {1, 2},
        b"ctx.loss",
        bytearray(b"ctx.loss"),
        memoryview(b"ctx.loss"),
        object(),
        [],
        (),
        UserList([]),
        ["ctx.a", None],
        ["ctx.a", 123],
        ["ctx.a", True],
        ["ctx.a", ["ctx.b"]],
        ["ctx.a", {"k": "v"}],
        range(3),
        "",
        "loss",
        "ctx",
        "ctx:loss",
        ["ctx.a", "loss"],
        "ctx.",
        "ctx..a",
        "ctx.a.",
        "ctx.a..b",
        ["ctx.ok", "ctx.a..b"],
        "???",
        ["ctx.a", "???"],
        "${missing}",
        "ctx.${missing}",
        ["ctx.a", "${missing}"],
        "${ctx.foo}",
        "${callable:builtins:len}",
    ],
)
def test_objective_rejects_invalid_specs_in_validate_and_resolve(
    use_dict_config, bad_objective
):
    cfg: Any = (
        OmegaConf.create(
            {"objective": bad_objective, "workflow": {}},
            flags={"allow_objects": True},
        )
        if use_dict_config
        else {"objective": bad_objective, "workflow": {}}
    )

    for fn in (validate, lambda c: resolve_objective(c, {"foo": 0.5, "a": 1, "ok": 1})):
        with pytest.raises(DominoConfigError, match="objective") as exc_info:
            fn(cfg)
        assert "Workflow step" not in str(exc_info.value)
    assert not _domino_resolver_names()


def test_objective_rejects_indirect_missing_none_item_and_static_ctx_interpolation():
    @dataclass
    class MissingObjectiveCfg:
        objective: str = MISSING
        workflow: dict[str, Any] = field(default_factory=dict)

    cases = [
        {"missing_ref": "???", "objective": "${missing_ref}", "workflow": {}},
        {"none_ref": None, "objective": ["ctx.a", "${none_ref}"], "workflow": {}},
        {"ctx": {"foo": 0.5}, "objective": "${ctx.foo}", "workflow": {}},
        OmegaConf.structured(MissingObjectiveCfg),
    ]
    for cfg in cases:
        for fn in (validate, lambda c: resolve_objective(c, {"a": 1, "foo": 0.5})):
            with pytest.raises(DominoConfigError, match="objective") as exc_info:
                fn(cfg)
            assert "Workflow step" not in str(exc_info.value)


@pytest.mark.parametrize(
    ("objective", "expected_msg"),
    [
        (
            "ctx.missing",
            "Config objective references missing context key 'ctx.missing'.",
        ),
        (
            "ctx.metrics.missing",
            "Config objective references missing context key 'ctx.metrics.missing'.",
        ),
        (
            "ctx.scores.5",
            "Config objective references missing context index 'ctx.scores.5'.",
        ),
        (
            "ctx.obj.missing",
            "Config objective references missing context attribute 'ctx.obj.missing'.",
        ),
        (
            ["ctx.loss", "ctx.missing"],
            "Config objective references missing context key 'ctx.missing'.",
        ),
    ],
)
def test_resolve_objective_reports_missing_ctx_targets_with_objective_message(
    objective, expected_msg
):
    cfg = {"objective": objective, "workflow": {}}
    ctx = {
        "loss": 0.1,
        "metrics": {"acc": 0.9},
        "scores": [1.0, 2.0],
        "obj": SimpleNamespace(present=1),
    }

    # validate() accepts valid syntax before runtime ctx keys exist.
    assert validate(cfg) == []

    with pytest.raises(DominoConfigError) as exc_info:
        resolve_objective(cfg, ctx)
    assert str(exc_info.value) == expected_msg
    assert "Workflow step" not in str(exc_info.value)


@pytest.mark.parametrize("use_dict_config", [False, True])
@pytest.mark.parametrize(
    "raw_cfg",
    [
        {"ctx": {"name": "ctx.loss"}, "objective": "${ctx.name}", "workflow": {}},
        {
            "ctx": {"metric": "loss"},
            "objective": "ctx.${ctx.metric}",
            "workflow": {},
        },
        {
            "ctx": {"name": "ctx.loss"},
            "target": "${ctx.name}",
            "objective": "${target}",
            "workflow": {},
        },
        {"ctx": {"name": "ctx.loss"}, "objective": ["${ctx.name}"], "workflow": {}},
        {
            "ctx": {"name": "ctx.loss"},
            "targets": _CustomSequence(["${ctx.name}"]),
            "objective": "${targets}",
            "workflow": {},
        },
        {"objective": "${callable:builtins:len}", "workflow": {}},
        {
            "target": "${callable:builtins:len}",
            "objective": "${target}",
            "workflow": {},
        },
        {"objective": ["${callable:builtins:len}"], "workflow": {}},
    ],
)
def test_objective_rejects_reserved_runtime_interpolations_with_path_shaped_ctx(
    use_dict_config, raw_cfg
):
    cfg = (
        OmegaConf.create(raw_cfg, flags={"allow_objects": True})
        if use_dict_config
        else raw_cfg
    )
    for fn in (validate, lambda c: resolve_objective(c, {"loss": 1.0})):
        with pytest.raises(DominoConfigError, match="objective") as exc_info:
            fn(cfg)
        assert "Workflow step" not in str(exc_info.value)
    assert not _domino_resolver_names()


@pytest.mark.parametrize("use_dict_config", [False, True])
def test_objective_allows_reserved_interpolations_in_unrelated_workflow(
    use_dict_config,
):
    raw_cfg = {
        "metric": "loss",
        "objective": "ctx.${metric}",
        "workflow": {
            "step": {
                "callable": "${callable:builtins:len}",
                "kwargs": {"value": "${ctx.later}"},
            }
        },
    }
    cfg = OmegaConf.create(raw_cfg) if use_dict_config else raw_cfg
    assert resolve_objective(cfg, {"loss": 1.5}) == 1.5
    assert not _domino_resolver_names()


@pytest.mark.parametrize("use_dict_config", [False, True])
@pytest.mark.parametrize("seq_cls", [_CustomSequence, UserList])
def test_resolve_objective_aliased_custom_sequence_resolves_static_items(
    use_dict_config, seq_cls
):
    raw_cfg = {
        "metric": "loss",
        "targets": seq_cls(["ctx.${metric}"]),
        "objective": "${targets}",
        "workflow": {},
    }
    cfg = (
        OmegaConf.create(raw_cfg, flags={"allow_objects": True})
        if use_dict_config
        else raw_cfg
    )
    assert validate(cfg) == []
    assert resolve_objective(cfg, {"loss": 1.0, "${metric}": 2.0}) == (1.0,)

    nested_raw = {
        "metric": "outer",
        "group": {
            "metric": "loss",
            "targets": seq_cls(["ctx.${..metric}"]),
        },
        "objective": "${group.targets}",
        "workflow": {},
    }
    nested_cfg = (
        OmegaConf.create(nested_raw, flags={"allow_objects": True})
        if use_dict_config
        else nested_raw
    )
    if use_dict_config:
        OmegaConf.set_struct(nested_cfg, True)
        OmegaConf.set_readonly(nested_cfg, True)

    assert validate(nested_cfg) == []
    assert resolve_objective(
        nested_cfg,
        {"loss": 1.0, "outer": 9.0, "${..metric}": 2.0},
    ) == (1.0,)
    if use_dict_config:
        assert isinstance(
            nested_cfg.group._get_node("targets")._value(),
            seq_cls,
        )


def test_resolve_objective_plain_mapping_ignores_unused_workflow_and_cycles():
    class _AccessSentinelUserDict(UserDict[Any, Any]):
        def __getitem__(self, key: Any) -> Any:
            raise AssertionError("unused workflow must not be accessed")

        def __iter__(self) -> Any:
            raise AssertionError("unused workflow must not be accessed")

        def __len__(self) -> int:
            raise AssertionError("unused workflow must not be accessed")

    cyclic: list[Any] = []
    cyclic.append(cyclic)
    for cfg in (
        {
            "metric": "loss",
            "objective": "ctx.${metric}",
            "workflow": {"bad": {"kwargs": {"x": "${unfinished"}}},
        },
        {
            "metric": "loss",
            "objective": "ctx.${metric}",
            "workflow": _AccessSentinelUserDict({"bad": "x"}),
        },
        {
            "metric": "loss",
            "objective": "ctx.${metric}",
            "unused_cycle": cyclic,
            "workflow": {},
        },
        {"objective": "${workflow.target}", "workflow": {"target": "ctx.loss"}},
    ):
        assert resolve_objective(cfg, {"loss": 1}) == 1


@pytest.mark.parametrize("nested", [False, True])
def test_resolve_objective_dictconfig_ctx_evaluates_uncached_resolver_once(nested):
    calls = 0

    def probe_uncached() -> int:
        nonlocal calls
        calls += 1
        return calls

    resolver_name = "test_domino_obj_ctx_uncached"
    OmegaConf.register_new_resolver(
        resolver_name,
        probe_uncached,
        replace=True,
        use_cache=False,
    )
    try:
        if nested:
            ctx = OmegaConf.create({"nested": {"value": f"${{{resolver_name}:}}"}})
            cfg = {"objective": "ctx.nested.value", "workflow": {}}
        else:
            ctx = OmegaConf.create({"value": f"${{{resolver_name}:}}"})
            cfg = {"objective": "ctx.value", "workflow": {}}

        assert resolve_objective(cfg, ctx) == 1
        assert calls == 1
    finally:
        OmegaConf.clear_resolver(resolver_name)


@pytest.mark.parametrize(
    ("objective", "ctx_data", "expected_pattern", "exact"),
    [
        (
            "ctx.missing",
            {},
            "Config objective references missing context key 'ctx.missing'.",
            True,
        ),
        (
            "ctx.loss",
            {"loss": "???"},
            "Config objective references missing context key 'ctx.loss'.",
            True,
        ),
        (
            "ctx.loss",
            {"loss": "${no_such}"},
            r"Config objective failed to resolve context key 'ctx\.loss'",
            False,
        ),
        (
            "ctx.loss",
            {"raw": "???", "loss": "${raw}"},
            r"Config objective failed to resolve context key 'ctx\.loss'",
            False,
        ),
        (
            "ctx.scores.0",
            {"scores": ["???"]},
            "Config objective references missing context index 'ctx.scores.0'.",
            True,
        ),
        (
            "ctx.scores.-2",
            {"scores": [0.25]},
            "Config objective references missing context index 'ctx.scores.-2'.",
            True,
        ),
        (
            "ctx.scores.foo",
            {"scores": [0.25]},
            "Config objective references missing context attribute 'ctx.scores.foo'.",
            True,
        ),
        (
            "ctx.scores.0",
            {"scores": ["${no_such}"]},
            r"Config objective failed to resolve context index 'ctx\.scores\.0'",
            False,
        ),
    ],
)
def test_resolve_objective_dictconfig_and_listconfig_ctx_errors(
    objective, ctx_data, expected_pattern, exact
):
    cfg = {"objective": objective, "workflow": {}}
    ctx = OmegaConf.create(ctx_data)

    with pytest.raises(DominoConfigError) as exc_info:
        resolve_objective(cfg, ctx)
    if exact:
        assert str(exc_info.value) == expected_pattern
    else:
        assert re.search(expected_pattern, str(exc_info.value))
    assert "Workflow step" not in str(exc_info.value)


def test_resolve_objective_listconfig_negative_index_returns_value():
    cfg = {"objective": "ctx.scores.-1", "workflow": {}}
    ctx = {"scores": OmegaConf.create([0.25])}
    assert resolve_objective(cfg, ctx) == 0.25


def test_workflow_listconfig_index_diagnostics_match_baseline(tmp_path, monkeypatch):
    steps = tmp_path / "lc_steps.py"
    steps.write_text(
        textwrap.dedent(
            """
            from omegaconf import OmegaConf

            def make_scores():
                return OmegaConf.create([0.1, 0.2])

            def echo(value):
                return value
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    ok_cfg = {
        "workflow": {
            "scores": {"callable": f"{steps.name}:make_scores", "return_key": "scores"},
            "first": {
                "callable": f"{steps.name}:echo",
                "kwargs": {"value": "${ctx.scores.0}"},
                "return_key": "first",
            },
            "last": {
                "callable": f"{steps.name}:echo",
                "kwargs": {"value": "${ctx.scores.-1}"},
                "return_key": "last",
            },
        }
    }
    ctx = run(ok_cfg)
    assert ctx["first"] == 0.1
    assert ctx["last"] == 0.2

    oob_cfg = {
        "workflow": {
            "scores": {"callable": f"{steps.name}:make_scores", "return_key": "scores"},
            "oob": {
                "callable": f"{steps.name}:echo",
                "kwargs": {"value": "${ctx.scores.2}"},
                "return_key": "oob",
            },
        }
    }
    with pytest.raises(
        DominoConfigError,
        match=r"ConfigIndexError raised while resolving interpolation: list index out of range",
    ) as exc_info:
        run(oob_cfg)
    assert "references missing context index" not in str(exc_info.value)
