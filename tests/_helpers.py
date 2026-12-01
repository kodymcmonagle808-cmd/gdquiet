"""Small helpers shared by the tests."""

from __future__ import annotations

from typing import Any, TypeVar, cast

T = TypeVar("T")


def some(value: T | None) -> T:
    """`value`, failing the test if it's None (and telling type checkers it isn't)."""
    assert value is not None, "expected a value, got None"
    return value


def fake(value: object) -> Any:
    """A test double standing in for a real object (a fake, stub or mock)."""
    return cast(Any, value)
