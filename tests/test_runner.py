import logging
import textwrap
from collections import UserDict
from dataclasses import dataclass
from pathlib import Path

import pytest
from omegaconf import OmegaConf

from domino.exceptions import DominoConfigError, DominoExecutionError
from domino.runner import run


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
    assert [record.getMessage() for record in caplog.records] == [
        "Start running step func1...",
        "Finish step func1.",
        "Start running step func2...",
        "Finish step func2.",
        "Start running step func3...",
        "Finish step func3.",
    ]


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
