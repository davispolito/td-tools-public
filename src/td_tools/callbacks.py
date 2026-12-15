"""Optional callback declarations; markers keep the original callable intact."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from .call_debug import trace_public_call

F = TypeVar('F', bound=Callable[..., Any])
_MARKERS = '_td_tools_callback_declarations'


def _marker(kind: str, target: str | tuple[str, str] | None) -> Callable[[F], F]:
    def declare(func: F) -> F:
        if not callable(func):
            raise TypeError('Callback declarations require a callable')
        markers = tuple(getattr(func, _MARKERS, ()))
        setattr(func, _MARKERS, markers + ((kind, target),))
        return func
    return declare


@trace_public_call('callbacks.on_parameter')
def on_parameter(name: str) -> Callable[[F], F]:
    """Declare a scalar value or pulse handler for an exact parameter name."""
    return _marker('parameter', name)


@trace_public_call('callbacks.on_group')
def on_group(name: str) -> Callable[[F], F]:
    """Declare a multi-member parameter-group handler."""
    return _marker('group', name)


@trace_public_call('callbacks.on_sequence_member')
def on_sequence_member(sequence: str, member: str) -> Callable[[F], F]:
    """Declare a value or pulse handler for every block of one sequence member."""
    return _marker('member', (sequence, member))


@trace_public_call('callbacks.on_sequence_block')
def on_sequence_block(sequence: str) -> Callable[[F], F]:
    """Declare a coalesced sequence-block handler."""
    return _marker('block', sequence)


@trace_public_call('callbacks.on_value_change')
def on_value_change(func: F) -> F:
    """Declare the general value handler (fallback after specific handlers)."""
    return _marker('value', None)(func)


@trace_public_call('callbacks.on_pulse')
def on_pulse(func: F) -> F:
    """Declare the general pulse handler (fallback after specific handlers)."""
    return _marker('pulse', None)(func)
