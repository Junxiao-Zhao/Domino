import sys
import textwrap
import threading
import time
from pathlib import Path
from types import ModuleType

import pytest

from domino.exceptions import DominoLoadError
from domino.loader import load_callable, load_context_callable, resolve_callable


class Client:
    value = "not-callable"

    def fetch(self, suffix=""):
        return f"fetched{suffix}"


def test_load_callable_from_importable_module():
    func = load_callable("math:sqrt")

    assert func(9) == 3


def test_load_callable_from_dotted_importable_target():
    func = load_callable("pathlib:Path.cwd")

    assert func() == Path.cwd()


def test_load_callable_from_python_file_path(tmp_path, monkeypatch):
    module_path = tmp_path / "steps.py"
    module_path.write_text(
        textwrap.dedent(
            """
            def make_value():
                return 42

            class api:
                @staticmethod
                def make_value():
                    return 84
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    func = load_callable("steps.py:make_value")

    assert func() == 42


def test_load_callable_from_dotted_python_file_path(tmp_path, monkeypatch):
    module_path = tmp_path / "steps.py"
    module_path.write_text(
        textwrap.dedent(
            """
            class api:
                @staticmethod
                def make_value():
                    return 42
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    func = load_callable("steps.py:api.make_value")

    assert func() == 42


def test_load_callable_caches_file_module_in_sys_modules(tmp_path, monkeypatch):
    module_path = tmp_path / "cached_steps.py"
    module_path.write_text(
        textwrap.dedent(
            """
            EXEC_COUNT = 0
            EXEC_COUNT += 1

            class Token:
                pass

            def get_info():
                return EXEC_COUNT, Token
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    first = load_callable("cached_steps.py:get_info")
    second = load_callable(f"{module_path}:get_info")

    count1, cls1 = first()
    count2, cls2 = second()
    assert first is second
    assert count1 == 1
    assert count2 == 1
    assert cls1 is cls2
    assert first.__module__ in sys.modules


def test_load_callable_registers_module_before_exec_for_dataclass_annotations(
    tmp_path, monkeypatch
):
    module_path = tmp_path / "dataclass_steps.py"
    module_path.write_text(
        textwrap.dedent(
            """
            from __future__ import annotations

            from dataclasses import dataclass
            from typing import get_type_hints

            @dataclass
            class Item:
                name: str
                count: int

            HINTS = get_type_hints(Item)

            def make_item():
                return Item("widget", 3), HINTS
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    func = load_callable("dataclass_steps.py:make_item")
    item, hints = func()

    assert item.name == "widget"
    assert item.count == 3
    assert hints == {"name": str, "count": int}


def test_load_callable_concurrent_same_file_waits_for_full_init(tmp_path, monkeypatch):
    coord_name = "_domino_test_concurrent_coord"
    coord = ModuleType(coord_name)
    coord.started = threading.Event()  # type: ignore[attr-defined]
    coord.release = threading.Event()  # type: ignore[attr-defined]
    coord.exec_count = 0  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, coord_name, coord)

    module_path = tmp_path / "concurrent_steps.py"
    module_path.write_text(
        textwrap.dedent(
            f"""
            import sys

            _coord = sys.modules[{coord_name!r}]
            _coord.exec_count += 1
            _coord.started.set()
            assert _coord.release.wait(timeout=5.0)

            VALUE = "initialized"

            def get_value():
                return VALUE
            """
        ),
        encoding="utf-8",
    )

    results: list[object] = []
    errors: list[BaseException] = []
    second_ready = threading.Event()

    def load_first():
        try:
            results.append(load_callable(f"{module_path}:get_value"))
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    def load_second():
        try:
            second_ready.set()
            results.append(load_callable(f"{module_path}:get_value"))
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    t1 = threading.Thread(target=load_first)
    t2 = threading.Thread(target=load_second)
    t1.start()
    assert coord.started.wait(timeout=5.0)
    t2.start()
    assert second_ready.wait(timeout=5.0)
    time.sleep(0.05)
    coord.release.set()

    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert not t1.is_alive()
    assert not t2.is_alive()
    assert not errors
    assert len(results) == 2
    assert results[0] is results[1]
    assert callable(results[0])
    assert results[0]() == "initialized"
    assert coord.exec_count == 1


def test_load_callable_independent_file_in_worker_thread_does_not_deadlock(tmp_path):
    file_b = tmp_path / "file_b.py"
    file_b.write_text(
        textwrap.dedent(
            """
            def value_b():
                return "from-b"
            """
        ),
        encoding="utf-8",
    )

    file_a = tmp_path / "file_a.py"
    file_a.write_text(
        textwrap.dedent(
            f"""
            import threading
            from domino.loader import load_callable

            _result = []
            _error = []

            def _worker():
                try:
                    fn = load_callable({f"{file_b}:value_b"!r})
                    _result.append(fn())
                except BaseException as exc:
                    _error.append(exc)

            _t = threading.Thread(target=_worker)
            _t.start()
            _t.join(timeout=5.0)
            if _t.is_alive():
                raise RuntimeError("deadlock while loading independent file")
            if _error:
                raise _error[0]

            LOADED = _result[0]

            def get_loaded():
                return LOADED
            """
        ),
        encoding="utf-8",
    )

    func = load_callable(f"{file_a}:get_loaded")

    assert func() == "from-b"


def test_load_callable_cleans_sys_modules_after_runtime_error(tmp_path):
    module_path = tmp_path / "broken_runtime.py"
    module_path.write_text('raise RuntimeError("broken")\n', encoding="utf-8")

    with pytest.raises(DominoLoadError, match=str(module_path)):
        load_callable(f"{module_path}:make_value")

    module_path.write_text(
        textwrap.dedent(
            """
            def make_value():
                return "recovered"
            """
        ),
        encoding="utf-8",
    )

    func = load_callable(f"{module_path}:make_value")
    assert func() == "recovered"


def test_load_callable_cleans_sys_modules_after_keyboard_interrupt(tmp_path):
    module_path = tmp_path / "broken_interrupt.py"
    module_path.write_text("raise KeyboardInterrupt()\n", encoding="utf-8")

    with pytest.raises(KeyboardInterrupt):
        load_callable(f"{module_path}:make_value")

    module_path.write_text(
        textwrap.dedent(
            """
            def make_value():
                return "recovered-after-interrupt"
            """
        ),
        encoding="utf-8",
    )

    func = load_callable(f"{module_path}:make_value")
    assert func() == "recovered-after-interrupt"


def test_load_callable_requires_colon():
    with pytest.raises(DominoLoadError, match="module:target"):
        load_callable("math.sqrt")


def test_load_callable_rejects_empty_module_or_target():
    with pytest.raises(DominoLoadError, match="module:target"):
        load_callable("math:")
    with pytest.raises(DominoLoadError, match="module:target"):
        load_callable(":sqrt")


def test_load_callable_rejects_missing_target():
    with pytest.raises(DominoLoadError, match="missing target 'missing'"):
        load_callable("math:missing")


def test_load_callable_rejects_missing_dotted_target():
    with pytest.raises(DominoLoadError, match="missing target 'Path.missing'"):
        load_callable("pathlib:Path.missing")


def test_load_callable_rejects_empty_dotted_target_segment():
    with pytest.raises(DominoLoadError, match="module:target"):
        load_callable("pathlib:Path..cwd")


def test_load_callable_rejects_non_callable():
    with pytest.raises(DominoLoadError, match="not callable"):
        load_callable("math:pi")


def test_load_context_callable_resolves_ctx_instance_method():
    func = load_context_callable("ctx:client.fetch", {"client": Client()})

    assert func("!") == "fetched!"


def test_resolve_callable_uses_context_callable_path():
    func = resolve_callable("ctx:client.fetch", {"client": Client()})

    assert func("?") == "fetched?"


def test_resolve_callable_preserves_module_loading():
    func = resolve_callable("math:sqrt", {})

    assert func(9) == 3


def test_load_context_callable_rejects_missing_context_key():
    with pytest.raises(DominoLoadError, match="client"):
        load_context_callable("ctx:client.fetch", {})


def test_load_context_callable_rejects_missing_attribute():
    with pytest.raises(DominoLoadError, match="missing"):
        load_context_callable("ctx:client.missing", {"client": Client()})


def test_load_context_callable_rejects_empty_dotted_segment():
    with pytest.raises(DominoLoadError, match="ctx:client..fetch"):
        load_context_callable("ctx:client..fetch", {"client": Client()})


def test_load_context_callable_rejects_non_callable_target():
    with pytest.raises(DominoLoadError, match="not callable"):
        load_context_callable("ctx:client.value", {"client": Client()})
