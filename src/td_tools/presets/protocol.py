"""Adapter and transaction protocol for preset capture and recall.

An adapter turns one owner's authored state into library records and back.
Recall is a two-phase transaction so that every participant (the owner's own
parameters, extra adapters, and nested child owners) is checked before anything
is written, and everything already written is rolled back when any step fails.

Record ownership: an adapter's records carry ``owner`` equal to the adapter's
``name`` or nested under it (``"<name>/<anything>"``). The mixin prefixes owners
for children and strips the prefix again on recall, so an adapter always sees
owners relative to itself.

Rollback contract: the mixin calls ``rollback()`` once and never polls
``ready()`` afterwards. A transaction's rollback must therefore be synchronous or
own its own settling. The mixin lists a transaction for rollback before calling
its ``begin()``, so ``rollback()`` also runs after a ``begin()`` that raised,
possibly before it wrote anything: journal each piece of state before writing it
and restore only what was journaled. The built-in transactions do.

The default ``ParameterAdapter`` handles custom parameters, including sequence
block counts; with ``target`` it handles any parameters of an operator inside
the owner. ``TableAdapter`` handles Table DAT rows. Projects add adapters for
anything else.

Recall puts each value where it lives (0.6.2): a receiving parameter that is
bound keeps its bind and the value is written to the bind's root parameter;
operator references are recorded relative to the owner COMP and resolved from
the receiving owner. See *Recall writes* in ``docs/presets.md``.
"""

from __future__ import annotations

import json
import math
import posixpath
import re
from collections.abc import Iterable, Mapping
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, runtime_checkable

from ..base import BaseEXT, _is_retired_par
from ..call_debug import trace_public_class
from .library import MODES, PresetError, Record, ValidationError, canonical_records

try:
    from td import Par  # type: ignore
    from tdutils.TDDefinitions import ParMode  # type: ignore
except (ImportError, ModuleNotFoundError):
    from ..td_mock import Par, ParMode

NATIVE_MODES: dict[str, Any] = {member.name: member for member in ParMode}
NUMERIC_STYLES = frozenset({"Float", "Int", "XY", "XYZ", "XYZW", "UV", "UVW", "RGB", "RGBA"})
# Styles whose value is not authored state worth snapshotting.
EXCLUDED_STYLES = frozenset({"Pulse", "Momentary", "Header", "Sequence"})
SEQUENCE_STYLE = "Sequence"
TABLE_STYLE = "Table"
TABLE_PARAMETER = "rows"
# Styles of operator-reference parameters. TD 2025.33230 reports these for custom
# OP, COMP, CHOP, TOP, SOP, DAT, MAT, POP, OBJ ("Object") and PanelCOMP
# parameters and sets ``Par.isOP``; ``is_op_reference`` checks both.
OP_STYLES = frozenset({"OP", "COMP", "CHOP", "TOP", "SOP", "DAT", "MAT", "POP", "OBJ", "Object", "PanelCOMP"})
# A bind chain longer than this is treated as unresolvable.
MAX_BIND_HOPS = 16

# A per-parameter write hook: ``hook(par, value, record) -> bool``; True means
# the hook wrote the value and the default write is skipped.
WriteHook = Callable[[Any, Any, dict[str, Any]], bool]


@runtime_checkable
class PresetTransaction(Protocol):
    """One reversible participant in a recall.

    ``preflight`` validates without writing. ``begin`` journals the before-state
    and writes. ``ready`` reports whether asynchronous settling has finished.
    ``verify`` reads back the written state. ``rollback`` restores the journal
    synchronously, also after a ``begin`` that raised partway (or before any
    write), so it must restore only what was journaled. ``commit`` makes the
    write final; ``release`` discards recovery data.
    """

    def preflight(self) -> None: ...
    def begin(self) -> None: ...
    def ready(self) -> bool: ...
    def verify(self) -> None: ...
    def rollback(self) -> None: ...
    def commit(self) -> None: ...
    def release(self) -> None: ...


@runtime_checkable
class PresetAdapter(Protocol):
    """Capture one owner's authored state and build a recall transaction.

    ``name`` is the record ``owner`` prefix; ``"."`` denotes the owner itself.
    Records may use owners nested under the name (``"<name>/sub"``).
    """

    name: str

    def capture(self, owner: Any) -> list[Record]: ...
    def transaction(
        self, owner: Any, records: Iterable[Mapping[str, Any]], *, source_path: str | None = None,
    ) -> PresetTransaction: ...


def owner_matches(owner: str, name: str) -> bool:
    """True when a record owner is the adapter name or nested under it."""
    return owner == name or owner.startswith(name + "/")


def relative_owner(owner: str, name: str, relative_name: str) -> str:
    """Rewrite ``owner`` (equal to or under ``name``) so its root is ``relative_name``."""
    if owner == name:
        return relative_name
    tail = owner[len(name):]
    return relative_name + tail if relative_name != "." else tail.lstrip("/")


def mode_name(par: Any) -> str:
    """Return a parameter's mode as the library's uppercase string."""
    mode = getattr(par, "mode", None)
    name = getattr(mode, "name", None)
    return str(name if name is not None else mode or "CONSTANT").upper()


def scalar_value(value: Any) -> Any:
    """Coerce a native parameter value to a JSON scalar."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def find_par(owner: Any, name: str) -> Any:
    """Resolve a parameter by name on an owner, returning ``None`` when absent."""
    pars = getattr(owner, "par", None)
    if pars is None:
        return None
    try:
        par = pars[name]
    except (KeyError, TypeError, AttributeError):
        par = None
    if par is None:
        par = getattr(pars, name, None)
    return par


def find_sequence(owner: Any, name: str) -> Any:
    """Resolve a custom sequence by header name, or ``None``."""
    collection = getattr(owner, "seq", None)
    if collection is None:
        return None
    try:
        sequence = collection[name]
    except (KeyError, TypeError, AttributeError):
        sequence = None
    if sequence is None:
        sequence = getattr(collection, name, None)
    return sequence


def is_op_reference(par: Any) -> bool:
    """True when ``par`` holds an operator reference (``isOP`` or an ``OP_STYLES`` style)."""
    flag = getattr(par, "isOP", None)
    if isinstance(flag, bool):
        return flag
    return str(getattr(par, "style", "") or "") in OP_STYLES


def reference_path(target: Any, owner: Any) -> str:
    """``target``'s path relative to the COMP ``owner``: ``owner.op(result)`` finds it.

    A child is ``anim/scurve_vel``, a sibling of the owner ``../shared/lut``,
    the owner itself ``.``. Without an owner path the absolute path is returned.
    """
    target_path = str(getattr(target, "path"))
    owner_path = getattr(owner, "path", None)
    if not owner_path:
        return target_path
    return posixpath.relpath(target_path, str(owner_path))


def resolve_reference(path: str, owner: Any) -> Any:
    """The operator ``path`` names relative to ``owner`` (absolute paths as-is), or ``None``."""
    finder = getattr(owner, "op", None)
    if not isinstance(path, str) or not path or finder is None:
        return None
    try:
        return finder(path)
    except Exception:
        return None


def bind_root(par: Any) -> Any:
    """The parameter at the end of ``par``'s bind chain, or ``None``.

    ``None`` unless ``par`` is in ``BIND`` mode with a ``bindMaster`` that is a
    parameter. Masters that are themselves bound are followed (kit facade ←
    drum ← anim) to the first parameter not in ``BIND`` mode, which holds the
    value; a chain that breaks, loops or exceeds ``MAX_BIND_HOPS`` has no root.
    """
    if _is_retired_par(par) or mode_name(par) != "BIND":
        return None
    current = par
    seen: set[int] = set()
    for _ in range(MAX_BIND_HOPS):
        master = getattr(current, "bindMaster", None)
        if master is None or _is_retired_par(master) or not isinstance(master, Par) or id(master) in seen:
            return None
        seen.add(id(master))
        if mode_name(master) != "BIND":
            return master
        current = master
    return None


def is_bound(par: Any) -> bool:
    """True when ``par`` is in ``BIND`` mode with a resolvable master."""
    return mode_name(par) == "BIND" and getattr(par, "bindMaster", None) is not None


def _reference_constant(par: Any, mode: str, constant: Any, reference_owner: Any) -> Any:
    """The record constant of an operator-reference parameter (see ``parameter_record``)."""
    context = reference_owner if reference_owner is not None else getattr(par, "owner", None)
    if mode == "BIND":
        target = constant
    else:
        if constant is None or constant == "":
            return ""
        target = constant
        if not hasattr(constant, "path"):
            try:
                target = par.eval()
            except Exception:
                target = None
    if target is not None and not isinstance(target, str) and hasattr(target, "path"):
        return reference_path(target, context)
    if mode == "BIND":
        # Nothing resolves through the bind; recall writes no operator.
        return "" if target is None else scalar_value(target)
    # A reference that does not resolve keeps its raw text.
    return scalar_value(constant)


def parameter_record(par: Any, owner_name: str = ".", *, reference_owner: Any = None) -> Record:
    """Build one authored record from a parameter.

    Constants and expressions use the raw ``val`` (never an evaluated result).
    A parameter in ``BIND`` mode is different: its own ``val`` is a stale local
    constant and the authored value lives on the master, so the record carries
    the bound value (``eval()``), which recall writes back to the bind's root.

    An operator reference (``is_op_reference``) in constant or bind mode
    records the referenced operator's path relative to ``reference_owner`` (the
    preset owner COMP; default ``par.owner``): ``anim/scurve_vel``,
    ``../shared/lut``. Empty stays empty; a reference that does not resolve
    keeps its raw text. In expression mode the raw local text is kept.
    """
    mode = mode_name(par)
    if mode == "BIND":
        try:
            constant = par.eval()
        except Exception as exc:  # broken bind: never silently record a stale constant
            raise PresetError(f"{par.name}: bound value could not be read: {exc}") from exc
    else:
        constant = par.val
    if mode != "EXPRESSION" and is_op_reference(par):
        constant = _reference_constant(par, mode, constant, reference_owner)
    return {
        "owner": owner_name,
        "parameter": par.name,
        "style": str(getattr(par, "style", "") or ""),
        "mode": mode,
        "constant": scalar_value(constant),
        "expression": str(getattr(par, "expr", "") or ""),
        "bind": str(getattr(par, "bindExpr", "") or ""),
    }


def sequence_record(sequence: Any, owner_name: str = ".") -> Record:
    """One record carrying a sequence's block count (``style="Sequence"``)."""
    return {
        "owner": owner_name,
        "parameter": str(sequence.name),
        "style": SEQUENCE_STYLE,
        "mode": "CONSTANT",
        "constant": int(sequence.numBlocks),
        "expression": "",
        "bind": "",
    }


def _same_value(observed: Any, expected: Any, op_reference: bool = False) -> bool:
    """Compare two parameter values; operators compare by path (``None`` and ``""`` alike for references)."""
    if op_reference:
        observed, expected = (
            "" if value is None else value.path if hasattr(value, "path") and not isinstance(value, str) else value
            for value in (observed, expected)
        )
    return observed == expected


def _par_state(par: Any) -> tuple[Any, Any, Any]:
    """``(mode, expr, val)``: the raw state that defines a parameter's value."""
    return getattr(par, "mode", None), getattr(par, "expr", None), par.val


def _set_par_state(par: Any, state: tuple[Any, Any, Any]) -> None:
    mode, expr, val = state
    par.mode = NATIVE_MODES["CONSTANT"]
    if getattr(par, "expr", None) != expr:
        par.expr = expr
    par.mode = NATIVE_MODES["CONSTANT"]
    par.val = val
    par.mode = mode


def _script_change(par: Any) -> tuple[Any, ...] | None:
    """Read the native write marker without retaining the callback DAT."""
    info = getattr(par, "lastScriptChange", None)
    if info is None:
        return None
    return info.function, info.line, info.frame, info.timeStamp


_rollback_markers: ContextVar[dict | None] = ContextVar("_rollback_markers", default=None)


@contextmanager
def _parameter_rollback_scope():
    """Share proven write history across the participants of one recall rollback."""
    token = _rollback_markers.set({})
    try:
        yield
    finally:
        _rollback_markers.reset(token)


def _original_marker(par: Any, marker: tuple[Any, ...] | None) -> tuple[Any, ...] | None:
    changes = _rollback_markers.get()
    if changes is None or marker is None:
        return marker
    key = (getattr(par.owner, "id", par.owner.path), par.name, marker)
    return changes.get(key, marker)


def _remember_restoration(par: Any, saved_marker: tuple[Any, ...] | None) -> None:
    changes = _rollback_markers.get()
    if changes is None or getattr(par, "sequence", None) is None or saved_marker is None:
        return
    marker = _script_change(par)
    if marker is not None and marker != saved_marker:
        key = (getattr(par.owner, "id", par.owner.path), par.name, marker)
        changes[key] = _original_marker(par, saved_marker)


def _same_live_par(expected: Any, observed: Any) -> bool:
    if observed is None or _is_retired_par(expected) or _is_retired_par(observed):
        return False
    is_same = getattr(expected, "isSamePar", None)
    return is_same(observed) if is_same is not None else expected is observed


def _local_state(par: Any) -> tuple[Any, Any, Any, Any]:
    return (*_par_state(par), getattr(par, "bindExpr", ""))


def _saved_local_state(saved: Mapping[str, Any]) -> tuple[Any, Any, Any, Any]:
    return saved["mode"], saved["expr"], saved["val"], saved["bindExpr"]


def _record_write(par: Any, saved: dict[str, Any]) -> None:
    if not _is_retired_par(par):
        saved["par_after"] = _local_state(par), _script_change(par)
    root = saved.get("root")
    if root is None:
        return
    if _is_retired_par(root):
        saved["root_retired"] = True
        return
    state, stamp = _par_state(root), _script_change(root)
    if (state, stamp) != (saved["root_state"], saved["root_stamp"]):
        saved["root_after"] = state, stamp


def _journal(par: Any) -> dict[str, Any]:
    """Before-state of one parameter for rollback.

    ``val`` is the raw local constant in every mode. A parameter in ``BIND``
    mode also journals its bound value (``eval()``) under ``"bound"`` and, when
    the chain has a root parameter (``bind_root``), that root and its raw
    ``(mode, expr, val)`` under ``"root"``/``"root_state"``: its authored state
    lives on the root, which a recall may have changed by writing through the
    bind, so rollback restores the root.
    """
    saved = {
        "par": par,
        "stamp": _script_change(par),
        "val": par.val,
        "expr": getattr(par, "expr", ""),
        "bindExpr": getattr(par, "bindExpr", ""),
        "mode": getattr(par, "mode", NATIVE_MODES["CONSTANT"]),
    }
    if mode_name(par) == "BIND":
        try:
            saved["bound"] = par.eval()
        except Exception:
            # A bind that cannot be read has no reachable master to revert;
            # rollback restores the local constant, mode and bind text only.
            pass
        root = bind_root(par)
        if root is not None:
            saved["root"] = root
            saved["root_name"] = root.name
            saved["root_state"] = _par_state(root)
            saved["root_stamp"] = _script_change(root)
    return saved


class _LiftedClamps:
    """Disable a custom numeric parameter's enabled clamps around an assignment.

    Native numeric setters clamp a raw value that already sits outside its
    evaluated range. TD lets Python set clamp flags on custom parameters only
    (a built-in parameter raises ``Custom parameter expected``), so a built-in
    parameter is written with its clamps untouched.
    """

    def __init__(self, par: Any) -> None:
        self.par = par
        self.clamps: dict[str, Any] = {}

    def __enter__(self) -> None:
        par = self.par
        if str(getattr(par, "style", "") or "") in NUMERIC_STYLES and getattr(par, "isCustom", False):
            for flag in ("clampMin", "clampMax"):
                if getattr(par, flag, False):
                    self.clamps[flag] = True
                    setattr(par, flag, False)

    def __exit__(self, *_exc: Any) -> None:
        for flag, value in self.clamps.items():
            setattr(self.par, flag, value)


_FROM_RECORD = object()


def _write(par: Any, record: Mapping[str, Any], value: Any = _FROM_RECORD) -> None:
    """Restore mode, expression, bind and constant on one parameter.

    ``value`` replaces the record's constant (a resolved operator for an
    operator reference). Enabled clamps of a custom numeric parameter are
    lifted only around the assignment (``_LiftedClamps``).
    """
    constant = record["constant"] if value is _FROM_RECORD else value
    constant_mode = NATIVE_MODES["CONSTANT"]
    par.mode = constant_mode
    par.bindExpr = record["bind"]
    par.mode = constant_mode
    par.expr = record["expression"]
    par.mode = constant_mode
    with _LiftedClamps(par):
        par.val = constant
        par.mode = NATIVE_MODES[record["mode"]]
        if record["mode"] == "BIND":
            # A bound parameter reads its master; assigning val while bound
            # pushes the recalled value through the bind to that master. This is
            # what lets a facade whose master is not captured carry the state.
            par.val = constant


def _write_constant(par: Any, value: Any) -> None:
    """Switch one parameter to constant mode with ``value``; expression and bind text stay."""
    par.mode = NATIVE_MODES["CONSTANT"]
    with _LiftedClamps(par):
        par.val = value


def _write_through(par: Any, value: Any, op_reference: bool = False) -> None:
    """Write ``value`` where a bound parameter's value lives; the bind is untouched.

    Nothing is written when the parameter already reads ``value``: TD switches
    a master it writes to constant mode, so an expression master holding the
    value stays an expression. Otherwise the value goes to the bind's root
    parameter (``bind_root``), the same write TD makes through a one-hop bind;
    over longer chains TD would store an operator path relative to the first
    master (task 0054), which the direct write avoids. Without a root parameter
    the value is assigned through the bind.
    """
    if _same_value(par.eval(), value, op_reference):
        return
    root = bind_root(par)
    if root is not None:
        root.val = value
    else:
        par.val = value


def _restore(par: Any, saved: Mapping[str, Any], *, recreated: bool = False) -> None:
    """Put one parameter back to its journaled state (see ``_journal``).

    Restore local state before checking the original bind writer. TD can
    revalidate a removed sequence Par when a new row takes the old slot. For
    a sequence root, require the write marker we saw when the recall wrote it.
    A retired or replaced root must never receive the old bound value.
    """
    if par is None or _is_retired_par(par) or (not recreated and not _same_live_par(saved["par"], par)):
        raise PresetError("parameter was retired or replaced during recall")
    state = _local_state(par)
    original = _saved_local_state(saved)
    if state != original:
        written = saved.get("par_after", (original, saved["stamp"]))
        if (not recreated and getattr(par, "sequence", None) is not None
                and (state, _original_marker(par, _script_change(par))) != written):
            raise PresetError("sequence parameter changed since the recall write")
        constant_mode = NATIVE_MODES["CONSTANT"]
        par.mode = constant_mode
        par.bindExpr = saved["bindExpr"]
        par.mode = constant_mode
        par.expr = saved["expr"]
        par.mode = constant_mode
        par.val = saved["val"]
        par.mode = saved["mode"]
        if not recreated:
            _remember_restoration(par, saved["stamp"])
    if saved.get("root_retired"):
        raise PresetError(f"bind root {saved['root_name']} retired during recall")
    if "root_after" not in saved:
        return
    expected_root = saved["root"]
    current_root = bind_root(par)
    name = saved["root_name"]
    if not _same_live_par(expected_root, current_root):
        raise PresetError(f"bind root {name} was retired or replaced during recall")
    state = _par_state(current_root)
    if state == saved["root_state"]:
        return
    after_state, after_stamp = saved["root_after"]
    if (getattr(current_root, "sequence", None) is not None
            and (state, _original_marker(current_root, _script_change(current_root))) != (after_state, after_stamp)):
        raise PresetError(f"sequence bind root {name} changed since the recall write")
    _set_par_state(current_root, saved["root_state"])
    _remember_restoration(current_root, saved["root_stamp"])


def _callback_suspension(owner: Any):
    """Suspend the owner's BaseEXT callbacks around structural sequence changes."""
    extension = owner.fetch(BaseEXT.STORAGE_KEY, None, search=False) if hasattr(owner, "fetch") else None
    suspend = getattr(extension, "SuspendCallbacks", None)
    return suspend() if suspend is not None else nullcontext()


def _block_pars(sequence: Any) -> list[Any]:
    """Every Par in every block.

    Iterating a native SequenceBlock yields ParGroups (TD 2023.10000+); the mock
    yields Pars. Expand anything that is not a single Par.
    """
    pars: list[Any] = []
    seen: set[int] = set()

    def add(par: Any) -> None:
        if id(par) not in seen:
            seen.add(id(par))
            pars.append(par)

    for block in sequence.blocks:
        for item in block:
            if isinstance(item, Par):
                add(item)
            else:
                for par in item:
                    add(par)
    return pars


# How one parameter record is written (``ParameterTransaction._plan``).
_NATIVE = "native"      # mode, expression, bind and constant as recorded
_THROUGH = "through"    # bound receiver: value to the bind root, bind untouched
_KEEP = "keep"          # expression record whose bind root already holds it: nothing
_CONSTANT = "constant"  # bind captured on another owner: its value as a constant


@dataclass
class _SequenceJournal:
    name: str
    before: int
    after: int
    saved: list[tuple[str, dict[str, Any]]]
    added: dict[str, tuple[Any, ...]] = field(default_factory=dict)


@trace_public_class
class ParameterTransaction:
    """Journaled restore of parameter records (and sequence counts) on one owner.

    Sequence count records (``style="Sequence"``) are applied before block
    parameters so recall onto a different block count resizes first. The journal
    holds raw state by name and uses Par handles and native write markers only
    as guards. Rollback restores counts first, then resolves the live parameters.

    ``context_path`` is the path compared with ``source_path`` by the
    expression/bind provenance guard; it defaults to ``owner.path``. A target
    adapter passes the preset owner's path, since its records were captured in
    that owner's context. ``reference_owner`` is the COMP operator references
    are relative to (default ``owner``); a target adapter passes the preset
    owner. ``write_hook(par, value, record) -> bool`` is called for every
    parameter record in ``begin()`` after its journal entry; True skips the
    default write (``PresetMixin.presetWriteParameter``).

    Each record is written by a plan chosen against the receiving parameter
    (see *Recall writes* in ``docs/presets.md``): a bound receiver keeps its
    bind and gets the value at its bind root; an expression record onto a bound
    receiver is accepted only when the bind root already holds that expression
    (nothing is written); a bind record captured on another owner is written as
    a constant; everything else is written as recorded.
    """

    def __init__(
        self,
        owner: Any,
        records: Iterable[Mapping[str, Any]],
        *,
        source_path: str | None = None,
        owner_name: str = ".",
        context_path: str | None = None,
        reference_owner: Any = None,
        write_hook: WriteHook | None = None,
    ) -> None:
        self.owner = owner
        self.records = canonical_records(records)
        self.source_path = source_path
        self.owner_name = owner_name
        self.context_path = context_path
        self.reference_owner = reference_owner if reference_owner is not None else owner
        self.write_hook = write_hook
        self.count_records = [r for r in self.records if r["style"] == SEQUENCE_STYLE]
        self.par_records = [r for r in self.records if r["style"] != SEQUENCE_STYLE]
        self._journal: list[tuple[str, dict[str, Any]]] = []
        self._sequence_journal: list[_SequenceJournal] = []
        self._plans: dict[str, tuple[str, Any]] = {}
        self._begun = False

    # -- helpers ---------------------------------------------------------------

    def _par(self, name: str) -> Any:
        par = find_par(self.owner, name)
        if par is None:
            raise PresetError(f"{getattr(self.owner, 'path', self.owner)} has no parameter {name}")
        return par

    def _sequence(self, name: str) -> Any:
        sequence = find_sequence(self.owner, name)
        if sequence is None:
            raise PresetError(f"{getattr(self.owner, 'path', self.owner)} has no sequence {name}")
        return sequence

    def _target_counts(self) -> dict[str, int]:
        return {r["parameter"]: int(r["constant"]) for r in self.count_records}

    def _block_of(self, name: str) -> tuple[str, int] | None:
        """Return ``(sequence, index)`` when ``name`` is a block parameter of a counted sequence."""
        for sequence_name in self._target_counts():
            if name.lower().startswith(sequence_name.lower()):
                digits = re.match(r"^(\d+)(.+)$", name[len(sequence_name):])
                if digits:
                    return sequence_name, int(digits.group(1))
        return None

    def _owner_path(self) -> str | None:
        return self.context_path if self.context_path is not None else getattr(self.owner, "path", None)

    def _from_source_owner(self) -> bool:
        """True unless the records were captured on another owner (``source_path``)."""
        owner_path = self._owner_path()
        return self.source_path is None or owner_path is None or self.source_path == owner_path

    def _value(self, par: Any, record: Mapping[str, Any]) -> Any:
        """The value a record writes: its constant, or the operator a reference resolves to.

        An operator path resolves relative to ``reference_owner`` (an absolute
        path as-is); empty stays empty. A path that does not resolve fails.
        """
        constant = record["constant"]
        if record["mode"] == "EXPRESSION" or not is_op_reference(par):
            return constant
        if constant is None or constant == "":
            return ""
        target = resolve_reference(constant, self.reference_owner) if isinstance(constant, str) else None
        if target is None:
            raise PresetError(
                f"{record['parameter']}: operator path {constant!r} does not resolve from "
                f"{getattr(self.reference_owner, 'path', self.reference_owner)}"
            )
        return target

    def _plan(self, par: Any, record: Mapping[str, Any], *, bound: bool) -> tuple[str, Any]:
        """How ``record`` is written onto ``par`` and the value it writes; raises when it cannot be."""
        name = record["parameter"]
        mode = record["mode"]
        if bound:
            if mode != "EXPRESSION":
                return _THROUGH, self._value(par, record)
            root = bind_root(par)
            root_expr = str(getattr(root, "expr", "") or "") if root is not None else None
            if root is None or mode_name(root) != "EXPRESSION" or root_expr != record["expression"]:
                where = (f"{getattr(getattr(root, 'owner', None), 'path', '?')}:{getattr(root, 'name', '?')}"
                         if root is not None else "unresolved")
                raise PresetError(
                    f"{name}: an expression cannot be written through a bind; the bind root "
                    f"({where}) does not already hold {record['expression']!r}"
                )
            return _KEEP, record["constant"]
        if mode == "BIND" and not self._from_source_owner():
            # A bind is never transplanted onto another owner; its value is.
            return _CONSTANT, self._value(par, record)
        if mode == "EXPRESSION" and not self._from_source_owner():
            current = parameter_record(par, record["owner"], reference_owner=self.reference_owner)
            if current["mode"] != "EXPRESSION" or current["expression"] != record["expression"] \
                    or current["bind"] != record["bind"]:
                raise PresetError(
                    f"{name}: expression/bind captured on {self.source_path} needs its "
                    f"original context; {self._owner_path()} does not already hold it"
                )
        return _NATIVE, self._value(par, record)

    def _expected_record(self, par: Any, record: Mapping[str, Any], value: Any) -> dict[str, Any]:
        """The record a natively written parameter reads back (operator paths re-relativized)."""
        expected = dict(record)
        if record["mode"] != "EXPRESSION" and is_op_reference(par):
            expected["constant"] = (reference_path(value, self.reference_owner)
                                    if hasattr(value, "path") and not isinstance(value, str) else "")
        return expected

    # -- protocol --------------------------------------------------------------

    def preflight(self) -> None:
        counts = self._target_counts()
        for record in self.count_records:
            sequence = self._sequence(record["parameter"])
            count = record["constant"]
            if type(count) is not int or count < 1:
                raise PresetError(f"{record['parameter']}: block count must be a positive integer")
            maximum = getattr(sequence, "maxBlocks", None)
            if maximum is not None and count > maximum:
                raise PresetError(f"{record['parameter']}: {count} blocks exceeds maxBlocks {maximum}")
        for record in self.par_records:
            name = record["parameter"]
            if record["mode"] not in NATIVE_MODES:
                raise PresetError(f"{name}: mode {record['mode']} cannot be restored")
            block = self._block_of(name)
            if block is not None and block[1] >= counts[block[0]]:
                raise PresetError(f"{name}: block {block[1]} is beyond the recalled count")
            par = find_par(self.owner, name)
            new_block = False
            if par is None and block is not None:
                # The block does not exist yet; validate against block 0's template.
                sequence_name, index = block
                template_name = f"{name[:len(sequence_name)]}0{name[len(sequence_name) + len(str(index)):]}"
                par = find_par(self.owner, template_name)
                if par is None:
                    raise PresetError(f"{name}: no template parameter {template_name} for the new block")
                new_block = True
            elif par is None:
                raise PresetError(f"{getattr(self.owner, 'path', self.owner)} has no parameter {name}")
            if getattr(par, "readOnly", False):
                raise PresetError(f"{name} is read-only")
            style = str(getattr(par, "style", "") or "")
            if style and record["style"] and style != record["style"]:
                raise PresetError(f"{name}: style {style} differs from saved style {record['style']}")
            constant = record["constant"]
            if isinstance(constant, float) and not math.isfinite(constant):
                raise PresetError(f"{name}: non-finite constant")
            plan, _value = self._plan(par, record, bound=not new_block and is_bound(par))
            writes_constant = plan in {_THROUGH, _CONSTANT} or (plan == _NATIVE and record["mode"] == "CONSTANT")
            if getattr(par, "isMenu", False) and writes_constant:
                names = list(getattr(par, "menuNames", []) or [])
                if names and style != "StrMenu" and constant not in names:
                    raise PresetError(f"{name}: {constant!r} is not a menu entry")

    def begin(self) -> None:
        if self._begun:
            raise PresetError("Transaction already begun")
        self._begun = True
        for record in self.count_records:
            sequence = self._sequence(record["parameter"])
            before = int(sequence.numBlocks)
            saved = [(p.name, _journal(p)) for p in _block_pars(sequence)]
            entry = _SequenceJournal(record["parameter"], before, before, saved)
            self._sequence_journal.append(entry)
            if before != record["constant"]:
                try:
                    with _callback_suspension(self.owner):
                        sequence.numBlocks = record["constant"]
                finally:
                    live_sequence = self._sequence(entry.name)
                    entry.after = int(live_sequence.numBlocks)
                    if entry.after > before:
                        for par in _block_pars(live_sequence):
                            block = self._block_of(par.name)
                            if block is not None and block[1] >= before:
                                entry.added[par.name] = _local_state(par), _script_change(par)
        for record in self.par_records:
            name = record["parameter"]
            par = self._par(name)
            saved = _journal(par)
            self._journal.append((name, saved))
            try:
                plan, value = self._plan(par, record, bound=is_bound(par))
                self._plans[name] = (plan, value)
                if self.write_hook is not None:
                    handled = self.write_hook(par, value, dict(record))
                    if not isinstance(handled, bool):
                        raise PresetError(
                            f"{name}: presetWriteParameter returned {handled!r}; return True or False"
                        )
                    if handled:
                        continue
                if plan == _THROUGH:
                    _write_through(par, value, is_op_reference(par))
                elif plan == _CONSTANT:
                    _write_constant(par, value)
                elif plan == _NATIVE:
                    _write(par, record, value)
            finally:
                _record_write(par, saved)

    def ready(self) -> bool:
        return True

    def verify(self) -> None:
        for record in self.count_records:
            observed = int(self._sequence(record["parameter"]).numBlocks)
            if observed != record["constant"]:
                raise PresetError(
                    f"{record['parameter']}: block count read back {observed}, expected {record['constant']}"
                )
        for record in self.par_records:
            name = record["parameter"]
            par = self._par(name)
            plan, value = self._plans.get(name, (_NATIVE, record["constant"]))
            op_reference = is_op_reference(par)
            if plan in {_THROUGH, _CONSTANT}:
                wanted_mode = "BIND" if plan == _THROUGH else "CONSTANT"
                observed = par.eval()
                if mode_name(par) != wanted_mode or not _same_value(observed, value, op_reference):
                    raise PresetError(
                        f"{name} did not read back the recalled value"
                        f"{' through its bind' if plan == _THROUGH else ''}: expected {value!r}, "
                        f"observed {observed!r} ({mode_name(par)})"
                    )
            elif plan == _KEEP:
                root = bind_root(par)
                if root is None or mode_name(root) != "EXPRESSION" \
                        or str(getattr(root, "expr", "") or "") != record["expression"]:
                    raise PresetError(f"{name}: the bind root no longer holds {record['expression']!r}")
            else:
                expected = self._expected_record(par, record, value)
                actual = parameter_record(par, record["owner"], reference_owner=self.reference_owner)
                if expected != actual:
                    raise PresetError(
                        f"{name} did not read back the recalled state: "
                        f"expected {expected['constant']!r}, observed {actual['constant']!r}"
                    )

    def rollback(self) -> None:
        """Restore every journaled count and parameter, also after a partial ``begin``.

        Each restore is attempted even when an earlier one fails (the entry
        whose write made ``begin`` raise may fail again); failures are raised
        together afterwards.
        """
        failures: list[str] = []
        restored_counts: set[str] = set()
        added_names = {name for entry in self._sequence_journal for name in entry.added}
        writes = {name: saved["par_after"] for name, saved in self._journal if "par_after" in saved}
        for entry in reversed(self._sequence_journal):
            if entry.before == entry.after:
                continue
            try:
                sequence = self._sequence(entry.name)
                if int(sequence.numBlocks) != entry.after:
                    raise PresetError("sequence count changed after the recall write")
                for name, initial in entry.added.items():
                    par = find_par(self.owner, name)
                    if (par is None or _is_retired_par(par)
                            or (_local_state(par), _script_change(par)) != writes.get(name, initial)):
                        raise PresetError(f"added row parameter {name} changed after the recall write")
                with _callback_suspension(self.owner):
                    sequence.numBlocks = entry.before
                if int(self._sequence(entry.name).numBlocks) != entry.before:
                    raise PresetError("sequence count changed during rollback")
                restored_counts.add(entry.name)
            except Exception as exc:
                failures.append(f"{entry.name}: {exc}")

        failed_names: set[str] = set()
        for name, saved in reversed(self._journal):
            if name in added_names:
                # The rollback either removed this row or preserved a concurrent edit.
                continue
            try:
                _restore(find_par(self.owner, name), saved)
            except Exception as exc:
                failed_names.add(name)
                failures.append(f"{name}: {exc}")

        for entry in reversed(self._sequence_journal):
            for name, saved in entry.saved:
                if name in failed_names:
                    continue
                block = self._block_of(name)
                recreated = (entry.name in restored_counts and block is not None and block[1] >= entry.after)
                try:
                    _restore(find_par(self.owner, name), saved, recreated=recreated)
                except Exception as exc:
                    failures.append(f"{name}: {exc}")
        self._journal = []
        self._sequence_journal = []
        self._plans = {}
        self._begun = False
        if failures:
            raise PresetError(
                f"{getattr(self.owner, 'path', self.owner)}: rollback incomplete: " + "; ".join(failures)
            )

    def commit(self) -> None:
        return None

    def release(self) -> None:
        self._journal = []
        self._sequence_journal = []
        self._plans = {}


@trace_public_class
class ParameterAdapter:
    """Capture and restore parameters by name on one owner COMP or an operator inside it.

    With ``names=None`` every custom parameter is included except pulses,
    headers, sequence counters and read-only parameters. Every sequence that any
    captured block parameter belongs to contributes one block-count record.

    ``target`` is an operator path relative to the owner (``owner.op(target)``),
    resolved at capture and when a recall builds the transaction; any operator
    family works and explicit ``names`` may be built-in parameters. A target
    adapter needs its own ``name`` (not ``"."``), which becomes its records'
    owner.
    """

    def __init__(self, names: Iterable[str] | None = None, *, name: str = ".",
                 target: str | None = None) -> None:
        self.names: list[str] | None = None if names is None else list(names)
        self.name = name
        self.target = target
        if self.names is not None and len(set(self.names)) != len(self.names):
            raise ValidationError("Parameter names must be unique")
        if target is not None:
            if not isinstance(target, str) or not target.strip() or target.startswith("/"):
                raise ValidationError(
                    "ParameterAdapter target must be a nonempty operator path relative to the owner"
                )
            if not isinstance(name, str) or not name or name == ".":
                raise ValidationError(
                    "A ParameterAdapter with a target needs its own name; '.' holds the owner's own records"
                )

    def _resolve(self, owner: Any) -> Any:
        """The operator whose parameters this adapter reads: ``owner`` or its target."""
        if self.target is None:
            return owner
        finder = getattr(owner, "op", None)
        found = finder(self.target) if finder is not None else None
        if found is None:
            raise PresetError(f"{getattr(owner, 'path', owner)} has no target operator {self.target}")
        return found

    def parameters(self, owner: Any) -> list[Any]:
        """Resolve the parameters this adapter captures on ``owner`` (or its target)."""
        owner = self._resolve(owner)
        if self.names is None:
            return [
                par for par in getattr(owner, "customPars", [])
                if str(getattr(par, "style", "") or "") not in EXCLUDED_STYLES
                and not getattr(par, "readOnly", False)
            ]
        result = []
        for name in self.names:
            par = find_par(owner, name)
            if par is None:
                raise PresetError(f"{getattr(owner, 'path', owner)} has no parameter {name}")
            result.append(par)
        return result

    def sequences(self, owner: Any) -> list[Any]:
        """Sequences owning any captured block parameter, in first-seen order."""
        result: list[Any] = []
        seen: set[str] = set()
        for par in self.parameters(owner):
            sequence = getattr(par, "sequence", None)
            if sequence is None or str(getattr(par, "style", "")) == SEQUENCE_STYLE:
                continue
            if sequence.name not in seen:
                seen.add(sequence.name)
                result.append(sequence)
        return result

    def capture(self, owner: Any) -> list[Record]:
        # Operator references are relative to the owner COMP, also for a target.
        records = [parameter_record(par, self.name, reference_owner=owner) for par in self.parameters(owner)]
        records.extend(sequence_record(sequence, self.name) for sequence in self.sequences(owner))
        return canonical_records(records)

    def transaction(
        self, owner: Any, records: Iterable[Mapping[str, Any]], *, source_path: str | None = None,
    ) -> ParameterTransaction:
        if self.target is None:
            return ParameterTransaction(
                owner, records, source_path=source_path, owner_name=self.name
            )
        # Resolved now, after the recall's prepare phase may have created it; a
        # missing target fails here, before any participant writes.
        return ParameterTransaction(
            self._resolve(owner), records, source_path=source_path, owner_name=self.name,
            context_path=getattr(owner, "path", None), reference_owner=owner,
        )


def table_rows(dat: Any) -> list[list[str]]:
    """Read a Table DAT as a list of string rows."""
    return [[str(cell.val) for cell in row] for row in dat.rows()]


def _write_rows(dat: Any, rows: list[list[str]]) -> None:
    dat.clear()
    for row in rows:
        dat.appendRow(row)


def _decode_rows(constant: Any, label: str) -> list[list[str]]:
    try:
        rows = json.loads(constant) if isinstance(constant, str) else None
    except ValueError as exc:
        raise PresetError(f"{label}: table rows are not valid JSON") from exc
    if not isinstance(rows, list) or any(
        not isinstance(row, list) or any(not isinstance(cell, str) for cell in row) for row in rows
    ):
        raise PresetError(f"{label}: table rows must be a JSON list of string lists")
    return rows


@trace_public_class
class TableTransaction:
    """Journaled restore of Table DAT rows on one owner."""

    def __init__(
        self,
        owner: Any,
        records: Iterable[Mapping[str, Any]],
        *,
        source_path: str | None = None,
        adapter_name: str = "tables",
    ) -> None:
        self.owner = owner
        self.records = canonical_records(records)
        self.source_path = source_path
        self.adapter_name = adapter_name
        self._journal: list[tuple[str, list[list[str]]]] = []
        self._begun = False

    def _table_name(self, record: Mapping[str, Any]) -> str:
        owner = record["owner"]
        prefix = self.adapter_name + "/"
        if not owner.startswith(prefix) or record["parameter"] != TABLE_PARAMETER \
                or record["style"] != TABLE_STYLE:
            raise PresetError(f"{owner}/{record['parameter']}: not a table record")
        return owner[len(prefix):]

    def _dat(self, name: str) -> Any:
        dat = self.owner.op(name) if hasattr(self.owner, "op") else None
        if dat is None or not hasattr(dat, "rows"):
            raise PresetError(f"{getattr(self.owner, 'path', self.owner)} has no table DAT {name}")
        return dat

    def preflight(self) -> None:
        for record in self.records:
            name = self._table_name(record)
            self._dat(name)
            if record["mode"] != "CONSTANT":
                raise PresetError(f"{name}: table records must be constant")
            _decode_rows(record["constant"], name)

    def begin(self) -> None:
        if self._begun:
            raise PresetError("Transaction already begun")
        self._begun = True
        for record in self.records:
            name = self._table_name(record)
            dat = self._dat(name)
            self._journal.append((name, table_rows(dat)))
            _write_rows(dat, _decode_rows(record["constant"], name))

    def ready(self) -> bool:
        return True

    def verify(self) -> None:
        for record in self.records:
            name = self._table_name(record)
            observed = table_rows(self._dat(name))
            if observed != _decode_rows(record["constant"], name):
                raise PresetError(f"{name}: table rows did not read back the recalled content")

    def rollback(self) -> None:
        """Restore every journaled table, also after a partial ``begin``.

        A table that no longer exists is skipped. Other failures (TD refuses to
        edit a DAT that is not editable, for example) do not stop the remaining
        tables; they are raised together afterwards.
        """
        failures: list[str] = []
        for name, rows in reversed(self._journal):
            try:
                _write_rows(self._dat(name), rows)
            except PresetError:
                continue
            except Exception as exc:
                failures.append(f"{name}: {exc}")
        self._journal = []
        self._begun = False
        if failures:
            raise PresetError(
                f"{getattr(self.owner, 'path', self.owner)}: table rollback incomplete: " + "; ".join(failures)
            )

    def commit(self) -> None:
        return None

    def release(self) -> None:
        self._journal = []


@trace_public_class
class TableAdapter:
    """Capture and restore Table DAT rows by name relative to the owner COMP.

    Each table yields one record: ``owner="<name>/<dat>"``, ``parameter="rows"``,
    ``style="Table"``, ``constant=<JSON rows>``. A missing table fails capture and
    preflight before any write.
    """

    def __init__(self, names: Iterable[str], *, name: str = "tables") -> None:
        self.names = list(names)
        self.name = name
        if not self.names or len(set(self.names)) != len(self.names):
            raise ValidationError("Table names must be nonempty and unique")
        if "/" in name or not name or name == ".":
            raise ValidationError("TableAdapter name must be a single nonempty segment")

    def tables(self, owner: Any) -> list[tuple[str, Any]]:
        """Resolve ``(name, dat)`` pairs on ``owner``."""
        result = []
        for name in self.names:
            dat = owner.op(name) if hasattr(owner, "op") else None
            if dat is None or not hasattr(dat, "rows"):
                raise PresetError(f"{getattr(owner, 'path', owner)} has no table DAT {name}")
            result.append((name, dat))
        return result

    def capture(self, owner: Any) -> list[Record]:
        return canonical_records(
            {
                "owner": f"{self.name}/{name}",
                "parameter": TABLE_PARAMETER,
                "style": TABLE_STYLE,
                "mode": "CONSTANT",
                "constant": json.dumps(table_rows(dat), ensure_ascii=False),
                "expression": "",
                "bind": "",
            }
            for name, dat in self.tables(owner)
        )

    def transaction(
        self, owner: Any, records: Iterable[Mapping[str, Any]], *, source_path: str | None = None,
    ) -> TableTransaction:
        return TableTransaction(owner, records, source_path=source_path, adapter_name=self.name)


__all__ = [
    "EXCLUDED_STYLES",
    "MAX_BIND_HOPS",
    "MODES",
    "NATIVE_MODES",
    "NUMERIC_STYLES",
    "OP_STYLES",
    "SEQUENCE_STYLE",
    "TABLE_PARAMETER",
    "TABLE_STYLE",
    "Par",
    "ParMode",
    "ParameterAdapter",
    "ParameterTransaction",
    "PresetAdapter",
    "PresetTransaction",
    "TableAdapter",
    "TableTransaction",
    "WriteHook",
    "bind_root",
    "find_par",
    "find_sequence",
    "is_bound",
    "is_op_reference",
    "mode_name",
    "owner_matches",
    "parameter_record",
    "reference_path",
    "relative_owner",
    "resolve_reference",
    "scalar_value",
    "sequence_record",
    "table_rows",
]
