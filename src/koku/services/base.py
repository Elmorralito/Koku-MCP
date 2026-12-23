"""What every service shares, and the decorators that serialize and mark interactive calls."""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Concatenate, ParamSpec, TypeVar

from koku.services.handles import EnvironmentHandles
from koku.services.runtime import Runtime

_T = TypeVar("_T")
_P = ParamSpec("_P")


class Service:
    """A service: plain constructor injection of the runtime and the open environment files."""

    def __init__(self, rt: Runtime, handles: EnvironmentHandles) -> None:
        self.rt = rt
        self.handles = handles


_S = TypeVar("_S", bound=Service)


def locked(method: Callable[Concatenate[_S, _P], _T]) -> Callable[Concatenate[_S, _P], _T]:
    """Serialize engine calls: the socket thread and the scheduler share one writer."""

    @functools.wraps(method)
    def wrapper(self: _S, /, *args: _P.args, **kwargs: _P.kwargs) -> _T:
        with self.rt.lock:
            return method(self, *args, **kwargs)

    return wrapper


def interactive(method: Callable[Concatenate[_S, _P], _T]) -> Callable[Concatenate[_S, _P], _T]:
    """Mark the call as interactive so background work yields (docs/v1/04 §6)."""

    @functools.wraps(method)
    def wrapper(self: _S, /, *args: _P.args, **kwargs: _P.kwargs) -> _T:
        self.rt.touch()
        return method(self, *args, **kwargs)

    return wrapper
