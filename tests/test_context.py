import inspect

import pytest

from domino.context import build_step_kwargs, store_result
from domino.exceptions import DominoConfigError


def sample(a, b, c, *, d):
    return a, b, c, d


def with_variadic(a, *args, **kwargs):
    return a


def with_ctx(ctx):
    return ctx


def test_build_step_kwargs_prefers_config_kwargs_over_ctx():
    ctx = {"a": "ctx-a", "b": "ctx-b", "d": "ctx-d"}
    kwargs = {"b": "kw-b", "c": "kw-c"}

    assert build_step_kwargs(sample, ctx, kwargs) == {
        "a": "ctx-a",
        "b": "kw-b",
        "c": "kw-c",
        "d": "ctx-d",
    }


def test_build_step_kwargs_omits_missing_values():
    assert build_step_kwargs(sample, {}, {}) == {}


def test_build_step_kwargs_ignores_variadic_parameters():
    assert build_step_kwargs(with_variadic, {"a": 1, "args": 2}, {"kwargs": 3}) == {
        "a": 1,
        "kwargs": 3,
    }


def test_build_step_kwargs_keeps_explicit_kwargs_not_in_signature():
    assert build_step_kwargs(sample, {}, {"extra": "value"}) == {"extra": "value"}


def test_build_step_kwargs_passes_full_context_for_ctx_parameter():
    ctx = {"a": 1}

    assert build_step_kwargs(with_ctx, ctx, {}) == {"ctx": ctx}


def test_build_step_kwargs_allows_explicit_kwargs_to_override_ctx_parameter():
    ctx = {"a": 1}
    explicit_ctx = {"override": True}

    assert build_step_kwargs(with_ctx, ctx, {"ctx": explicit_ctx}) == {
        "ctx": explicit_ctx
    }


def test_build_step_kwargs_auto_bind_ctx_false_disables_all_implicit_binding(
    monkeypatch,
):
    def fail_signature(_func):
        raise AssertionError("inspect.signature must not be called")

    monkeypatch.setattr(inspect, "signature", fail_signature)
    ctx = {"a": "ctx-a", "b": "ctx-b", "d": "ctx-d"}

    assert build_step_kwargs(sample, ctx, {"b": "kw-b"}, auto_bind_ctx=False) == {
        "b": "kw-b"
    }
    assert build_step_kwargs(with_ctx, ctx, {}, auto_bind_ctx=False) == {}
    explicit_ctx = {"override": True}
    assert build_step_kwargs(
        with_ctx, ctx, {"ctx": explicit_ctx}, auto_bind_ctx=False
    ) == {"ctx": explicit_ctx}


def test_store_result_skips_none():
    ctx = {}

    store_result(ctx, "step", None, None)

    assert ctx == {}


def test_store_result_uses_step_name_when_return_key_missing():
    ctx = {}

    store_result(ctx, "step", 123, None)

    assert ctx == {"step": 123}


def test_store_result_uses_string_return_key():
    ctx = {}

    store_result(ctx, "step", 123, "answer")

    assert ctx == {"answer": 123}


def test_store_result_preserves_literal_non_empty_whitespace_keys():
    ctx = {}

    store_result(ctx, "step", 123, " ")
    store_result(ctx, "step2", [1, 2], [" ", "  "])

    assert ctx == {" ": 1, "  ": 2}


def test_store_result_splits_sequence_across_return_key_list():
    ctx = {}

    store_result(ctx, "step", ["left", "right"], ["a", "b"])

    assert ctx == {"a": "left", "b": "right"}


def test_store_result_rejects_list_key_for_non_sequence_result():
    with pytest.raises(DominoConfigError, match="must return a sequence"):
        store_result({}, "step", object(), ["a", "b"])


@pytest.mark.parametrize("result", ["ab", b"ab", bytearray(b"ab")])
def test_store_result_rejects_string_and_bytes_for_list_return_key(result):
    with pytest.raises(DominoConfigError, match="must return a sequence"):
        store_result({}, "step", result, ["a", "b"])


def test_store_result_rejects_list_key_length_mismatch():
    with pytest.raises(DominoConfigError, match="length"):
        store_result({}, "step", ("only",), ["a", "b"])


@pytest.mark.parametrize(
    "bad_return_key",
    [
        "",
        b"ab",
        bytearray(b"ab"),
        123,
        {"a": 1},
        ["a", ""],
        ["a", 1],
        ["a", None],
        ["a", b"b"],
    ],
)
def test_store_result_rejects_invalid_return_key(bad_return_key):
    with pytest.raises(DominoConfigError, match="return_key"):
        store_result({}, "step", ["x", "y"], bad_return_key)


@pytest.mark.parametrize(
    "bad_return_key",
    ["", b"ab", bytearray(b"ab"), 123, ["a", ""], ["a", 1]],
)
def test_store_result_rejects_invalid_return_key_even_when_result_is_none(
    bad_return_key,
):
    with pytest.raises(DominoConfigError, match="return_key"):
        store_result({}, "step", None, bad_return_key)
