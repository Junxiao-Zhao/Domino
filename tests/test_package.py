import domino
from domino.exceptions import (
    DominoConfigError,
    DominoError,
    DominoExecutionError,
    DominoLoadError,
)
from domino.loader import resolve_callable
from domino.runner import resolve_objective, run, validate


def test_package_exports_public_api():
    expected_all = [
        "DominoConfigError",
        "DominoError",
        "DominoExecutionError",
        "DominoLoadError",
        "resolve_callable",
        "resolve_objective",
        "run",
        "validate",
    ]

    assert sorted(domino.__all__) == expected_all
    assert domino.run is run
    assert domino.validate is validate
    assert domino.resolve_callable is resolve_callable
    assert domino.resolve_objective is resolve_objective
    assert domino.DominoError is DominoError
    assert domino.DominoConfigError is DominoConfigError
    assert domino.DominoLoadError is DominoLoadError
    assert domino.DominoExecutionError is DominoExecutionError
    for name in domino.__all__:
        assert hasattr(domino, name)
