"""Transparent preset tables and atomic, revision-checked persistence.

The four string-cell matrices (``catalog``, ``selection``, ``state``,
``children``) are the runtime library representation. The JSON file is only a
publication container for those matrices. No TouchDesigner objects are imported
or accessed here. Callers capture and restore owners through adapters (see
``td_tools.presets.protocol``) and compare authored state with ``is_modified``.

Writers cooperate through a nonblocking advisory lock (``fcntl`` on POSIX,
``msvcrt`` on Windows). External editors must honor that lock for concurrent
writes; digest checks also detect ordinary out-of-band changes. The destination
directory must already exist.

This module began as the ``preset_core`` of the Volumes project. Bundles written
by that project (``format == "volumes-presets"``) are read and republished with
their original format string, so a shared library never flips format on save.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import tempfile
import uuid
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any, TypeAlias

from ..call_debug import trace_public_class

Scalar: TypeAlias = str | int | float | bool | None
Record: TypeAlias = dict[str, Any]
Tables: TypeAlias = dict[str, list[list[str]]]

FORMAT = "td-tools-presets"
LEGACY_FORMATS = frozenset({"volumes-presets"})
ACCEPTED_FORMATS = frozenset({FORMAT}) | LEGACY_FORMATS
SCHEMA_VERSION = 1
HEADERS = {
    "catalog": ["id", "kind", "name", "revision"],
    "selection": ["preset_id", "key", "type", "value"],
    "state": [
        "preset_id",
        "owner",
        "parameter",
        "style",
        "mode",
        "constant_type",
        "constant",
        "expression",
        "bind",
    ],
    "children": [
        "preset_id",
        "child_key",
        "parent_key",
        "kind",
        "child_preset_id",
    ],
}
RECORD_FIELDS = frozenset({
    "owner",
    "parameter",
    "style",
    "mode",
    "constant",
    "expression",
    "bind",
})
CHILD_FIELDS = frozenset({"child_key", "parent_key", "kind", "child_preset_id"})
MODES = frozenset({"CONSTANT", "EXPRESSION", "BIND", "EXPORT"})


class PresetError(Exception):
    """Base class for validation, conflict and persistence errors."""


class ValidationError(PresetError):
    """Input or a stored bundle violates the preset contract."""


class ConflictError(PresetError):
    """A name, record revision, writer lock or disk generation conflicts."""


class DurabilityError(PresetError):
    """The new bundle was published, but directory durability is unconfirmed."""

    published = True


def _text(value: Any, label: str, *, empty: bool = False) -> str:
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise ValidationError(
            f"{label} must be {'a' if empty else 'a nonempty'} string"
        )
    return value


def scalar_cells(value: Any) -> tuple[str, str]:
    """Encode a typed JSON scalar in two transparent string cells."""
    if value is None:
        return "null", ""
    if type(value) is bool:
        return "bool", "true" if value else "false"
    if type(value) is int:
        return "int", str(value)
    if type(value) is float:
        if not math.isfinite(value):
            raise ValidationError("Non-finite scalar values are not supported")
        return "float", repr(value)
    if type(value) is str:
        return "str", value
    raise ValidationError(f"Expected a JSON scalar, got {type(value).__name__}")


def read_scalar(kind: str, value: str) -> Scalar:
    """Decode the two-cell scalar encoding, requiring one canonical form."""
    try:
        if kind == "str":
            result: Scalar = value
        elif kind == "null" and value == "":
            result = None
        elif kind == "bool" and value in {"true", "false"}:
            result = value == "true"
        elif kind == "int":
            result = int(value)
        elif kind == "float":
            result = float(value)
        else:
            raise ValueError("Unknown scalar encoding")
        # Require one representation, including full precision and signed zero.
        if scalar_cells(result) != (kind, value):
            raise ValueError("Noncanonical scalar encoding")
        return result
    except (ValueError, OverflowError) as exc:
        raise ValidationError(f"Invalid {kind!r} scalar cell: {value!r}") from exc


def canonical_records(records: Iterable[Mapping[str, Any]]) -> list[Record]:
    """Validate and sort authored records without losing authored fields.

    Every record contains exactly owner, parameter, style, mode, constant,
    expression and bind. Constants retain their JSON scalar type and precision;
    expressions/bind expressions retain their exact text. Evaluated values and
    other runtime metadata are not accepted as authored input.
    """
    output: list[Record] = []
    seen: set[tuple[str, str]] = set()
    for record in records:
        if not isinstance(record, Mapping) or set(record) != RECORD_FIELDS:
            raise ValidationError(
                "Authored records must contain exactly the seven contract fields"
            )
        normalized = {
            key: _text(record[key], key, empty=key in {"expression", "bind"})
            for key in RECORD_FIELDS - {"constant"}
        }
        normalized["mode"] = normalized["mode"].upper()
        if normalized["mode"] not in MODES:
            raise ValidationError(f"Unsupported parameter mode: {normalized['mode']}")
        scalar_cells(record["constant"])
        result: Record = dict(normalized)
        result["constant"] = record["constant"]
        key = (normalized["owner"], normalized["parameter"])
        if key in seen:
            raise ValidationError(f"Duplicate authored parameter: {key}")
        seen.add(key)
        output.append(result)
    return sorted(output, key=lambda row: (row["owner"], row["parameter"]))


def record_key(record: Mapping[str, Any]) -> tuple[str, str]:
    """The ``(owner, parameter)`` key a library row is stored under."""
    return str(record["owner"]), str(record["parameter"])


def record_signature(record: Mapping[str, Any]) -> tuple[str, ...]:
    """The comparable form of one canonical record.

    The six string fields plus the two-cell scalar encoding of the constant, so
    ``1``, ``1.0`` and ``True`` stay distinct exactly as the JSON encoding kept
    them (never a plain ``==`` on the constant).
    """
    return (
        str(record["owner"]), str(record["parameter"]), str(record["style"]),
        str(record["mode"]).upper(), str(record["expression"]), str(record["bind"]),
        *scalar_cells(record["constant"]),
    )


def records_differ(current: Mapping[str, Any], saved: Mapping[str, Any]) -> bool:
    """True when two records of the same key hold different authored state.

    A saved float also matches the value TD gives back after a project reload.
    TD writes custom parameter values to the ``.toe`` with six significant
    digits, so ``1/3`` returns as ``0.333333`` without anyone editing it. TD may
    read a fraction back one representable step off; whole numbers are exact.
    """
    now, was = record_signature(current), record_signature(saved)
    if now == was:
        return False
    if now[:-1] != was[:-1] or type(current["constant"]) is not float:
        return True
    reloaded = float(f"{saved['constant']:.6g}")
    step = 0.0 if reloaded.is_integer() else math.ulp(reloaded)
    return abs(current["constant"] - reloaded) > step


def record_differences(
    saved: Iterable[Mapping[str, Any]], current: Iterable[Mapping[str, Any]],
) -> set[tuple[str, str]]:
    """Keys whose record differs, or exists on one side only."""
    saved_by_key = {record_key(row): row for row in saved}
    current_by_key = {record_key(row): row for row in current}
    keys = set(saved_by_key) ^ set(current_by_key)
    for key in saved_by_key.keys() & current_by_key.keys():
        if records_differ(current_by_key[key], saved_by_key[key]):
            keys.add(key)
    return keys


def canonical_children(children: Iterable[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Validate a preset's child graph and return rows sorted by semantic key.

    Parent edges use ``parent_key``; an empty parent denotes the preset root.
    Child preset IDs are associations, not references that must exist in this
    library. Embedded authored records remain the caller's responsibility.
    """
    try:
        iterator = iter(children)
    except TypeError as exc:
        raise ValidationError("Children must be an iterable of child records") from exc
    by_key: dict[str, dict[str, str]] = {}
    for child in iterator:
        if not isinstance(child, Mapping) or set(child) != CHILD_FIELDS:
            raise ValidationError("Children must contain exactly the four contract fields")
        row = {
            key: _text(child[key], key, empty=key in {"parent_key", "child_preset_id"})
            for key in CHILD_FIELDS
        }
        for field in ("child_key", "parent_key"):
            path = row[field]
            if field == "parent_key" and path == "":
                continue
            if ("\\" in path or any(ord(char) < 32 for char in path)
                    or any(not part or part.strip() != part or part in {".", ".."}
                           for part in path.split("/"))):
                raise ValidationError(f"{field} must be a canonical relative semantic path")
        if row["kind"] != _kind(row["kind"]):
            raise ValidationError("Child kind must use its canonical spelling")
        key = row["child_key"]
        if key in by_key:
            raise ValidationError(f"Duplicate child key: {key}")
        by_key[key] = row
    for child in by_key.values():
        parent = child["parent_key"]
        if parent and parent not in by_key:
            raise ValidationError(f"Orphan child parent: {parent}")
    # Iterative traversal handles arbitrarily deep graphs without recursion.
    complete: set[str] = set()
    for key in by_key:
        visiting: set[str] = set()
        current = key
        while current and current not in complete:
            if current in visiting:
                raise ValidationError(f"Cycle in child graph at: {current}")
            visiting.add(current)
            current = by_key[current]["parent_key"]
        complete.update(visiting)
    return [by_key[key] for key in sorted(by_key)]


def _authored_selection(selection: Mapping[str, Scalar]) -> dict[str, Scalar]:
    """Exclude only target provenance, including nested owner provenance."""
    return {key: value for key, value in selection.items()
            if key != "source_path" and not key.endswith(".source_path")}


SELECTION_KEY = ("", "selection")
CHILDREN_KEY = ("", "children")


def _structure_children(children: Iterable[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Child rows without the independent ``child_preset_id`` association."""
    return [{key: value for key, value in row.items() if key != "child_preset_id"}
            for row in canonical_children(children)]


def snapshot_differences(
    saved: Mapping[str, Any],
    records: Iterable[Mapping[str, Any]],
    selection: Mapping[str, Any],
    *,
    children: Iterable[Mapping[str, Any]] = (),
) -> set[tuple[str, str]]:
    """Compare a captured state with one ``PresetLibrary.get`` snapshot.

    Returns the record keys that differ plus ``SELECTION_KEY`` when the authored
    selection metadata differs and ``CHILDREN_KEY`` when the child structure
    differs (source provenance and child preset associations never count).
    Empty means the state matches the saved record.
    """
    keys = record_differences(saved["records"], canonical_records(records))
    current_selection = {key: scalar_cells(value)
                         for key, value in _authored_selection(_selection(selection)).items()}
    saved_selection = {key: scalar_cells(value)
                       for key, value in _authored_selection(saved["selection"]).items()}
    if current_selection != saved_selection:
        keys.add(SELECTION_KEY)
    if _structure_children(children) != _structure_children(saved["children"]):
        keys.add(CHILDREN_KEY)
    return keys


def _selection(selection: Mapping[str, Any]) -> dict[str, Scalar]:
    if not isinstance(selection, Mapping):
        raise ValidationError("Selection must be a mapping of names to scalar values")
    result: dict[str, Scalar] = {}
    for key, value in selection.items():
        _text(key, "Selection key")
        scalar_cells(value)
        result[key] = value
    if "source_path" in result and not isinstance(result["source_path"], str):
        raise ValidationError("selection.source_path must be a string")
    return dict(sorted(result.items()))


def _empty_tables() -> Tables:
    return {name: [list(header)] for name, header in HEADERS.items()}


def _name(value: Any) -> str:
    return _text(value, "Preset name").strip()


def _kind(value: Any) -> str:
    return _text(value, "Preset kind").strip().casefold()


def _record_from_row(row: list[str]) -> Record:
    return {
        "owner": row[1],
        "parameter": row[2],
        "style": row[3],
        "mode": row[4],
        "constant": read_scalar(row[5], row[6]),
        "expression": row[7],
        "bind": row[8],
    }


def validate_tables(tables: Any) -> Tables:
    """Return a detached, validated set of transparent string-cell matrices."""
    if not isinstance(tables, dict) or set(tables) != set(HEADERS):
        raise ValidationError(
            "Library requires catalog, selection, state and children tables"
        )
    result: Tables = copy.deepcopy(tables)
    for name, header in HEADERS.items():
        matrix = result[name]
        if not isinstance(matrix, list) or not matrix or matrix[0] != header:
            raise ValidationError(f"Invalid {name} table header")
        for row in matrix:
            if not isinstance(row, list) or len(row) != len(header):
                raise ValidationError(f"Invalid {name} table row width")
            if any(not isinstance(cell, str) for cell in row):
                raise ValidationError(f"Every {name} table cell must be a string")
    ids: set[str] = set()
    names: set[tuple[str, str]] = set()
    for preset_id, kind, name, revision in result["catalog"][1:]:
        _text(preset_id, "Preset ID")
        if preset_id in ids:
            raise ValidationError(f"Duplicate preset ID: {preset_id}")
        if kind != _kind(kind) or name != _name(name):
            raise ValidationError(
                "Catalog names/kinds must use their canonical spelling"
            )
        name_key = (kind, name.casefold())
        if name_key in names:
            raise ValidationError(f"Duplicate preset name in {kind}: {name}")
        try:
            number = int(revision)
        except ValueError as exc:
            raise ValidationError("Preset revision must be a positive integer") from exc
        if number < 1 or str(number) != revision:
            raise ValidationError(
                "Preset revision must be a canonical positive integer"
            )
        ids.add(preset_id)
        names.add(name_key)
    selected: dict[str, dict[str, Scalar]] = {key: {} for key in ids}
    records: dict[str, list[Record]] = {key: [] for key in ids}
    children: dict[str, list[dict[str, str]]] = {key: [] for key in ids}
    for preset_id, key, value_type, value in result["selection"][1:]:
        if preset_id not in ids or key in selected[preset_id]:
            raise ValidationError("Orphan or duplicate selection row")
        selected[preset_id][key] = read_scalar(value_type, value)
    for row in result["state"][1:]:
        if row[0] not in ids:
            raise ValidationError("Orphan authored-state row")
        records[row[0]].append(_record_from_row(row))
    for preset_id, child_key, parent_key, kind, child_preset_id in result["children"][1:]:
        if preset_id not in ids:
            raise ValidationError("Orphan child snapshot row")
        children[preset_id].append({
            "child_key": child_key, "parent_key": parent_key,
            "kind": kind, "child_preset_id": child_preset_id,
        })
    for preset_id in ids:
        _selection(selected[preset_id])
        canonical_records(records[preset_id])
        canonical_children(children[preset_id])
    return result


def _validate_bundle(bundle: Any) -> dict[str, Any]:
    if not isinstance(bundle, dict) or set(bundle) != {
        "format",
        "schema",
        "generation",
        "tables",
    }:
        raise ValidationError("Invalid library bundle fields")
    if (
        bundle["format"] not in ACCEPTED_FORMATS
        or type(bundle["schema"]) is not int
        or bundle["schema"] != SCHEMA_VERSION
    ):
        raise ValidationError("Unsupported library format/schema")
    generation = bundle["generation"]
    if type(generation) is not int or generation < 0:
        raise ValidationError("Library generation must be a nonnegative integer")
    return {
        "format": bundle["format"],
        "schema": SCHEMA_VERSION,
        "generation": generation,
        "tables": validate_tables(bundle["tables"]),
    }


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError(f"Duplicate JSON member: {key}")
        result[key] = value
    return result


def _decode_bundle(data: bytes) -> dict[str, Any]:
    try:
        return _validate_bundle(json.loads(data, object_pairs_hook=_unique_object))
    except (ValueError, UnicodeError, TypeError) as exc:
        raise ValidationError(f"Invalid library JSON: {exc}") from exc


def _encode_bundle(bundle: dict[str, Any]) -> bytes:
    return (
        json.dumps(
            bundle, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False
        )
        + "\n"
    ).encode("utf-8")


def _digest(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _read_file(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _empty_bundle() -> dict[str, Any]:
    return {
        "format": FORMAT,
        "schema": SCHEMA_VERSION,
        "generation": 0,
        "tables": _empty_tables(),
    }


@contextmanager
def _exclusive_lock(lock: IO[bytes]) -> Iterator[None]:
    """Hold a nonblocking exclusive advisory lock on an open lock file.

    POSIX uses ``flock``; Windows uses ``msvcrt.locking`` on the first byte.
    ``BlockingIOError``/``OSError`` from a held lock becomes ``ConflictError``.
    """
    try:
        import fcntl
    except ImportError:  # Windows
        import msvcrt

        try:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise ConflictError("Another writer is saving this preset library") from exc
        try:
            yield
        finally:
            try:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        return
    try:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        raise ConflictError("Another writer is saving this preset library") from exc
    yield
    # Closing the file releases flock; a process exit releases it as well.


def _fsync_directory(directory: Path) -> None:
    """Flush the directory entry after ``os.replace``; no-op where unsupported."""
    if os.name == "nt":
        return
    directory_fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


@trace_public_class
class PresetLibrary:
    """A table-backed preset library with explicit disk/revision conflicts.

    Construction loads an existing valid bundle or creates an empty in-memory
    library. ``save_as``/``save`` are the only methods that write the bundle.
    ``adopt_tables`` lets native Table DAT matrices remain the runtime storage.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self._directory = self.path.is_dir() or self.path.suffix.lower() != ".json"
        self._bundle: dict[str, Any] = {}
        self._digest: str | None = None
        self._load()

    @property
    def tables(self) -> Tables:
        """Return detached matrices safe to render into native Table DATs."""
        return copy.deepcopy(self._bundle["tables"])

    @property
    def generation(self) -> int:
        """Return the generation last loaded or published by this instance."""
        return int(self._bundle["generation"])

    @property
    def format(self) -> str:
        """Return the format string this library reads and republishes."""
        return str(self._bundle["format"])

    @property
    def digest(self) -> str | None:
        """Return the expected committed file digest, or None before first save."""
        return self._digest

    def _load(self) -> None:
        """Adopt the validated disk state without copying; failure keeps old state."""
        if self._directory:
            from .directory import read_directory
            bundle, digest = read_directory(self.path)
        else:
            data = _read_file(self.path)
            bundle = _decode_bundle(data) if data is not None else _empty_bundle()
            digest = _digest(data)
        self._bundle = bundle
        self._digest = digest

    def load(self) -> dict[str, Any]:
        """Load and validate disk state; leave existing state intact on failure."""
        self._load()
        return copy.deepcopy(self._bundle)

    def _capture_snapshot(self) -> Any:
        """Validate current disk state once for ``_adopt_snapshot`` on several owners.

        Returns an opaque ``(bundle, digest)`` view, shared and never mutated.
        Directory libraries decode only when the content version is not resident.
        """
        if self._directory:
            from .directory import capture_directory, snapshot_from_capture
            digest, files = capture_directory(self.path)
            return snapshot_from_capture(self.path, digest, files)
        from .directory import DirectorySnapshot
        data = _read_file(self.path)
        bundle = _decode_bundle(data) if data is not None else _empty_bundle()
        return DirectorySnapshot(bundle, _digest(data))

    def _adopt_snapshot(self, snapshot: Any) -> bool:
        """Adopt a snapshot from ``_capture_snapshot`` of the same path if it differs."""
        if snapshot.digest == self._digest:
            return False
        self._bundle, self._digest = snapshot.bundle, snapshot.digest
        return True

    def refresh_if_changed(self) -> bool:
        """Adopt a changed valid disk bundle, including library removal.

        An unchanged directory is detected from file bytes alone, with no decoding.
        """
        if self._directory:
            from .directory import capture_directory, snapshot_from_capture
            digest, files = capture_directory(self.path)
            if digest == self._digest:
                return False
            return self._adopt_snapshot(snapshot_from_capture(self.path, digest, files))
        data = _read_file(self.path)
        digest = _digest(data)
        if digest == self._digest:
            return False
        bundle = _decode_bundle(data) if data is not None else _empty_bundle()
        self._bundle = bundle
        self._digest = digest
        return True

    def adopt_tables(self, tables: Tables) -> None:
        """Validate runtime DAT matrices without resetting the disk conflict token."""
        validated = validate_tables(tables)
        self._bundle = {**self._bundle, "tables": validated}

    def catalog(self, kind: str | None = None) -> list[dict[str, Any]]:
        """Return catalog entries, optionally restricted to one canonical kind."""
        wanted = _kind(kind) if kind is not None else None
        return [
            {"id": row[0], "kind": row[1], "name": row[2], "revision": int(row[3])}
            for row in self._bundle["tables"]["catalog"][1:]
            if wanted is None or row[1] == wanted
        ]

    def get(self, preset_id: str) -> dict[str, Any]:
        """Return one detached snapshot and its independently saved record revision."""
        tables = self._bundle["tables"]
        catalog = next(
            (row for row in tables["catalog"][1:] if row[0] == preset_id), None
        )
        if catalog is None:
            raise ValidationError(f"Preset not found: {preset_id}")
        selection = {
            row[1]: read_scalar(row[2], row[3])
            for row in tables["selection"][1:]
            if row[0] == preset_id
        }
        records = canonical_records(
            _record_from_row(row) for row in tables["state"][1:] if row[0] == preset_id
        )
        return {
            "id": catalog[0],
            "kind": catalog[1],
            "name": catalog[2],
            "revision": int(catalog[3]),
            "records": records,
            "children": canonical_children(
                dict(zip(HEADERS["children"][1:], row[1:]))
                for row in tables["children"][1:] if row[0] == preset_id
            ),
            "selection": selection,
            "source_path": selection.get("source_path"),
        }

    def modified_keys(
        self,
        preset_id: str,
        records: Iterable[Mapping[str, Any]],
        selection: Mapping[str, Any],
        *,
        children: Iterable[Mapping[str, Any]] = (),
    ) -> set[tuple[str, str]]:
        """The record keys whose authored state differs from the current record.

        ``(owner, parameter)`` for every record that differs or exists on one
        side only, plus ``("", "selection")`` when the authored selection
        metadata differs and ``("", "children")`` when the child structure
        (keys, parent relationships, kinds) differs. Source provenance and
        independent child preset associations never count. ``is_modified`` is
        ``bool(modified_keys(...))``; see ``snapshot_differences`` to compare
        against a snapshot already read with ``get``.
        """
        return snapshot_differences(self.get(preset_id), records, selection, children=children)

    def is_modified(
        self,
        preset_id: str,
        records: Iterable[Mapping[str, Any]],
        selection: Mapping[str, Any],
        *,
        children: Iterable[Mapping[str, Any]] = (),
    ) -> bool:
        """Compare authored state and child structure to the current record.

        Source provenance and independent child preset associations do not mark
        the parent modified. Child keys, parent relationships and kinds do.
        Scalar type distinctions are kept (``True``, ``1`` and ``1.0`` differ).
        Call ``refresh_if_changed`` on library notifications before this method
        to compare against changes published by another controller/process.
        """
        return bool(self.modified_keys(preset_id, records, selection, children=children))

    def save_as(
        self,
        name: str,
        kind: str,
        records: Iterable[Mapping[str, Any]],
        selection: Mapping[str, Any],
        *,
        children: Iterable[Mapping[str, Any]] = (),
    ) -> str:
        """Publish a new ID without modifying an existing named preset."""
        name, kind = _name(name), _kind(kind)
        for row in self._bundle["tables"]["catalog"][1:]:
            if row[1] == kind and row[2].casefold() == name.casefold():
                raise ConflictError(f"Preset already exists in {kind}: {name}")
        preset_id = uuid.uuid4().hex
        candidate = self._replacement(preset_id, kind, name, 1, records, selection, children)
        self._publish(candidate)
        return preset_id

    def save(
        self,
        preset_id: str,
        expected_revision: int,
        records: Iterable[Mapping[str, Any]],
        selection: Mapping[str, Any],
        *,
        children: Iterable[Mapping[str, Any]] = (),
    ) -> int:
        """Replace this record and its child rows at the expected revision.

        Omitting ``children`` writes an empty graph. Associated independently
        named child records are never saved or revised by this operation.
        """
        saved = self.get(preset_id)
        if type(expected_revision) is not int or saved["revision"] != expected_revision:
            raise ConflictError(
                "Preset changed since the last Recall/Save; Recall or use Save As"
            )
        revision = expected_revision + 1
        candidate = self._replacement(
            preset_id, saved["kind"], saved["name"], revision, records, selection, children
        )
        self._publish(candidate)
        return revision

    def _replacement(
        self,
        preset_id: str,
        kind: str,
        name: str,
        revision: int,
        records: Iterable[Mapping[str, Any]],
        selection: Mapping[str, Any],
        children: Iterable[Mapping[str, Any]],
    ) -> dict[str, Any]:
        records = canonical_records(records)
        selected = _selection(selection)
        child_rows = canonical_children(children)
        tables = self.tables
        for table_name in HEADERS:
            tables[table_name] = [tables[table_name][0]] + [
                row for row in tables[table_name][1:] if row[0] != preset_id
            ]
        tables["catalog"].append([preset_id, kind, name, str(revision)])
        for key, value in selected.items():
            value_type, cell = scalar_cells(value)
            tables["selection"].append([preset_id, key, value_type, cell])
        for record in records:
            value_type, cell = scalar_cells(record["constant"])
            tables["state"].append(
                [
                    preset_id,
                    record["owner"],
                    record["parameter"],
                    record["style"],
                    record["mode"],
                    value_type,
                    cell,
                    record["expression"],
                    record["bind"],
                ]
            )
        for child in child_rows:
            tables["children"].append(
                [preset_id] + [child[key] for key in HEADERS["children"][1:]]
            )
        for table_name in tables:
            tables[table_name][1:] = sorted(tables[table_name][1:])
        return _validate_bundle(
            {
                "format": self.format,
                "schema": SCHEMA_VERSION,
                "generation": self.generation + 1,
                "tables": tables,
            }
        )

    def _publish(self, candidate: dict[str, Any]) -> None:
        if self._directory:
            from .directory import publish_directory
            publish_directory(self, candidate)
            return
        payload = _encode_bundle(candidate)
        temporary: Path | None = None
        published = False
        lock_path = self.path.with_name(f".{self.path.name}.lock")
        try:
            # Keep the lock inode: deleting it permits concurrent locks on
            # different inodes. A process exit automatically releases the lock.
            with lock_path.open("a+b") as lock, _exclusive_lock(lock):
                if _digest(_read_file(self.path)) != self._digest:
                    raise ConflictError(
                        "Preset library changed on disk; reload before saving"
                    )
                descriptor, filename = tempfile.mkstemp(
                    prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent
                )
                temporary = Path(filename)
                with os.fdopen(descriptor, "wb") as output:
                    output.write(payload)
                    output.flush()
                    os.fsync(output.fileno())
                readback = temporary.read_bytes()
                if readback != payload or _decode_bundle(readback) != candidate:
                    raise ValidationError("Staged library read-back did not match")
                if _digest(_read_file(self.path)) != self._digest:
                    raise ConflictError(
                        "Preset library changed during staging; reload before saving"
                    )
                os.replace(temporary, self.path)
                published = True
                temporary = None
                self._bundle = copy.deepcopy(candidate)
                self._digest = _digest(payload)
                _fsync_directory(self.path.parent)
        except OSError as exc:
            if published:
                raise DurabilityError(
                    f"Preset bundle published, but durability is unconfirmed: {exc}"
                ) from exc
            raise PresetError(f"Preset save failed before publication: {exc}") from exc
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    # An uncommitted sibling is never read as the library.
                    pass
