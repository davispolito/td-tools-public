"""Crash-conscious helpers for TouchDesigner parameter sequences."""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Iterable
from typing import Any

from .base import BaseEXT
from .call_debug import trace_public_call, trace_public_class
from .clone_guard import CloneGuardError, clone_guard_reason, report_clone_guard_error

try:
    from td import debug  # type: ignore
except (ImportError, ModuleNotFoundError):
    from .td_mock import debug


ChangeReport = dict[str, list[str]]


class SequenceInitError(RuntimeError):
    """Raised when structural sequence work is refused during extension construction.

    Only raised for ``BaseEXT`` subclasses that opt in with the class attribute
    ``network_generating = True``. Nothing has been mutated when it is raised.
    Move the structural work into a deferred ``postInit``.
    """


@trace_public_class
class MonitorSequence:
    """Observe a name DAT and publish keyed snapshots and settled changes.

    The first update publishes a baseline; identical snapshots are silent.
    Only plain keys/indexes are retained, never native sequence blocks or Pars.
    Scheduling and DAT wiring remain the caller's responsibility.
    """

    def __init__(self, publish: Callable[[list[str], dict[str, Any]], None]) -> None:
        self._publish = publish
        self._keys: tuple[str, ...] | None = None

    def update(self, dat: Any) -> None:
        """Read keys from column zero and publish baseline/add/remove/move data."""
        keys = tuple(dat[i, 0].val for i in range(dat.numRows))
        if keys == self._keys:
            return
        old = self._keys
        change = {
            "baseline": old is None,
            "previous": list(old or ()),
            "current": list(keys),
            "added": [k for k in keys if old is not None and k not in old],
            "removed": [k for k in old or () if k not in keys],
            "moved": [
                {"key": k, "from": old.index(k), "to": i}
                for i, k in enumerate(keys)
                if old is not None and k in old and old.index(k) != i
            ],
        }
        self._publish(list(keys), change)
        self._keys = keys


@trace_public_call("sequence.SyncSequenceFromNames")
def SyncSequenceFromNames(
    seq: Any,
    names: Iterable[str],
    key_par: str = "Name",
    *,
    pre_destroy: Callable[[Any, str], None] | None = None,
    clone_guard: bool = True,
) -> ChangeReport:
    """Synchronize sequence blocks to unique names using surgical operations.

    Callers must remove external binds or other references to blocks that will
    be destroyed or reindexed before calling. ``pre_destroy`` can perform that
    teardown immediately before each removal.

    When ``clone_guard`` is true (the default), refuses to run -- raising
    ``CloneGuardError`` instead of mutating anything -- if ``seq.owner`` is
    itself an armed clone or has armed clones referencing it. See
    ``docs/sequence-safety.md`` "Clone masters": an armed clone makes the
    owner's entire custom parameter table an invisible external consumer,
    and structural sequence mutation into that state is a known crash
    family. Pass ``clone_guard=False`` only when the caller has already
    verified it is safe by some other means.

    Separately, a ``BaseEXT`` subclass that declares the class attribute
    ``network_generating = True`` promises not to change sequence structure
    while it is being constructed. If this call runs inside an ``__init__``
    frame of such an extension for the same owner -- before or after
    ``super().__init__()`` -- and ``names`` would change the sequence, it
    raises ``SequenceInitError`` (and reports a script error on the owner)
    before calling ``pre_destroy`` or touching any block. A call that would
    change nothing (``names`` already match the sequence) is allowed. Do the
    work in a deferred ``postInit`` instead. Detection is stateless: it only
    inspects the Python call stack, so it ignores extensions that do not opt
    in and deferred work, which runs after ``__init__`` has returned.
    """
    if clone_guard:
        owner = getattr(seq, "owner", None)
        if owner is not None:
            reason = clone_guard_reason(owner)
            if reason is not None:
                message = f"structural sequence work refused: {reason}"
                report_clone_guard_error(owner, message)
                raise CloneGuardError(message)
    desired = list(dict.fromkeys(str(name) for name in names))
    if not desired:
        desired = [""]

    original = [_key_value(block, key_par) for block in seq]
    if original != desired:
        _refuse_if_extension_initializing(getattr(seq, "owner", None), "SyncSequenceFromNames")
    desired_set = set(desired)
    seen: set[str] = set()
    remove_indexes: list[int] = []
    removed = []
    for index, key in enumerate(original):
        if key not in desired_set or key in seen:
            remove_indexes.append(index)
            if key not in removed:
                removed.append(key)
        else:
            seen.add(key)

    spare_key: str | None = None
    if remove_indexes and len(remove_indexes) == len(original):
        remove_indexes.remove(0)
        spare_key = original[0]
        if pre_destroy is not None:
            pre_destroy(seq[0], spare_key)
    for index in reversed(remove_indexes):
        block = seq[index]
        key = _key_value(block, key_par)
        if pre_destroy is not None:
            pre_destroy(block, key)
        seq.destroyBlock(index)

    added: list[str] = []
    for target, key in enumerate(desired):
        current = _find_key(seq, key_par, key)
        if current is None:
            if spare_key is not None and target < len(seq):
                block = seq[target]
                spare_key = None
            else:
                block = _insert_block(seq, target)
            _write_key(block, key_par, key)
            added.append(key)
            continue
        if current != target:
            values = _capture_values(seq, seq[current])
            seq.moveBlock(current, target)
            _restore_values(seq, seq[target], values)

    original_positions = {key: index for index, key in enumerate(original) if key in desired_set}
    added_set = set(added)
    moved = [
        key
        for index, key in enumerate(desired)
        if key not in added_set and original_positions.get(key) != index
    ]
    unchanged = [
        key
        for index, key in enumerate(desired)
        if key not in added_set and original_positions.get(key) == index
    ]
    return {
        "added": added,
        "removed": removed,
        "moved": moved,
        "unchanged": unchanged,
    }


def _refuse_if_extension_initializing(owner: Any, operation: str) -> None:
    if owner is None:
        return
    extension = _initializing_network_generating_extension(owner)
    if extension is None:
        return
    cls_name = type(extension).__name__
    message = (
        f"structural sequence work refused: {cls_name}.__init__ is still running "
        f"for {_owner_label(owner)} and {cls_name} declares network_generating = True; "
        f"move {operation} into a deferred postInit"
    )
    _report_refusal(owner, message)
    raise SequenceInitError(message)


def _initializing_network_generating_extension(owner: Any) -> Any:
    """Return the innermost opted-in ``BaseEXT`` whose ``__init__`` is on the stack for ``owner``.

    Stateless: walks the call stack, so it needs no flag that ``BaseEXT.__init__``
    could not clear on behalf of subclass code that runs after ``super().__init__()``.
    A frame only counts once ``self.ownerComp`` is assigned (``BaseEXT.__init__``
    does that), so work before ``super().__init__()`` is only seen if the
    subclass assigned ``self.ownerComp`` first.
    """
    frame = sys._getframe(1)
    while frame is not None:
        if frame.f_code.co_name == "__init__":
            candidate = frame.f_locals.get("self")
            if (
                isinstance(candidate, BaseEXT)
                and getattr(type(candidate), "network_generating", False) is True
                and _same_op(getattr(candidate, "ownerComp", None), owner)
            ):
                return candidate
        frame = frame.f_back
    return None


def _same_op(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return False
    if left is right:
        return True
    try:
        return bool(left == right)
    except Exception:
        return False


def _owner_label(owner: Any) -> str:
    path = getattr(owner, "path", None)
    return path if isinstance(path, str) and path else repr(owner)


def _report_refusal(owner: Any, message: str) -> None:
    try:
        debug(f"[td_tools.sequence] {message}")
    except Exception:
        pass
    report = getattr(owner, "addScriptError", None)
    if report is not None:
        try:
            report(message)
        except Exception:
            pass


@trace_public_call("sequence.copy_par_metadata")
def copy_par_metadata(target: Any, source: Any, menus: bool = False) -> list[str]:
    """Copy parameter metadata, writing only fields whose values differ."""
    fields = [
        "label",
        "help",
        "default",
        "min",
        "max",
        "normMin",
        "normMax",
        "clampMin",
        "clampMax",
    ]
    if menus:
        fields.extend(("menuNames", "menuLabels"))
    changed: list[str] = []
    for field in fields:
        if not hasattr(source, field) or not hasattr(target, field):
            continue
        value = getattr(source, field)
        if field in {"menuNames", "menuLabels"}:
            value = list(value)
        if getattr(target, field) == value:
            continue
        setattr(target, field, value)
        changed.append(field)
    return changed


def _insert_block(seq: Any, index: int) -> Any:
    if index < len(seq):
        return seq.insertBlock(index)
    inserted = seq.insertBlock(len(seq) - 1)
    seq.moveBlock(inserted, len(seq) - 1)
    return seq[len(seq) - 1]


def _key_value(block: Any, key_par: str) -> str:
    par = _block_par(block, key_par)
    if par is None:
        raise ValueError(f"Sequence block has no key parameter {key_par!r}")
    try:
        value = par.eval()
    except AttributeError:
        value = par
    return "" if value is None else str(value)


def _find_key(seq: Any, key_par: str, key: str) -> int | None:
    for index, block in enumerate(seq):
        if _key_value(block, key_par) == key:
            return index
    return None


def _write_key(block: Any, key_par: str, value: str) -> None:
    par = _block_par(block, key_par)
    if par is None:
        raise ValueError(f"Sequence block has no key parameter {key_par!r}")
    was_read_only = bool(getattr(par, "readOnly", False))
    if was_read_only:
        par.readOnly = False
    try:
        par.val = value
    finally:
        if was_read_only:
            par.readOnly = True


def _block_par(block: Any, name: str) -> Any:
    collection = getattr(block, "par", None)
    if collection is None:
        return None
    try:
        return getattr(collection, name)
    except AttributeError:
        try:
            return collection[name]
        except (KeyError, TypeError):
            pass
    target = name.lower()
    for par in _iter_block_pars(block):
        if getattr(par, "name", "").lower().endswith(target):
            return par
    return None


def _iter_block_pars(block: Any) -> list[Any]:
    collection = getattr(block, "par", None)
    if collection is None:
        return []
    try:
        values = list(collection.values())
    except AttributeError:
        try:
            values = list(collection)
        except TypeError:
            values = list(block)
    result: list[Any] = []
    seen: set[int] = set()
    for par in values:
        identity = id(par)
        if identity not in seen:
            seen.add(identity)
            result.append(par)
    return result


def _suffix(seq: Any, block: Any, par: Any) -> str:
    prefix = rf"^{re.escape(seq.name)}{block.index}"
    return re.sub(prefix, "", par.name, count=1, flags=re.IGNORECASE).lower()


def _capture_values(seq: Any, block: Any) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for par in _iter_block_pars(block):
        try:
            values[_suffix(seq, block, par)] = par.eval()
        except AttributeError:
            values[_suffix(seq, block, par)] = getattr(par, "val", None)
    return values


def _restore_values(seq: Any, block: Any, values: dict[str, Any]) -> None:
    for par in _iter_block_pars(block):
        suffix = _suffix(seq, block, par)
        if suffix in values and getattr(par, "val", None) != values[suffix]:
            par.val = values[suffix]
