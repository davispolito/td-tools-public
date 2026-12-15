"""Per-COMP preset page: save, save-as and recall of an owner's authored state.

``PresetMixin`` is opted into by the extension class of the COMP that owns the
state. It adds a ``Presets`` custom page, snapshots the owner's custom
parameters (plus declared adapters and keyed child owners) into a
``PresetLibrary``, and recalls through journaled transactions with whole-recall
rollback. There is no project-wide controller, discovery or target parameter.

Compose it before ``BaseEXT``::

    class DrumEXT(PresetMixin, BaseEXT):
        presetKind = "drum"

        def __init__(self, ownerComp):
            BaseEXT.__init__(self, ownerComp, par_callback_on=True)
            PresetMixin.__init__(self, ownerComp)

The mixin's ``Handle*`` overrides forward to BaseEXT and then schedule a
modified-state comparison, so BaseEXT's generated callback DATs are the only
observation mechanism. A value change compares the one record it touched
against the saved preset (task 0056); a structural change, a command and the
Refresh pulse re-snapshot the whole owner tree. Nothing is recalled during
``__init__``.

The owner's identity (current preset and accepted revision) lives in the
config state file (``td_tools.config``, owner path key ``preset``, active
mode), not in OP storage, so it survives ``.tox`` rebuilds and is kept apart
per mode (task 0052). OP storage is a fallback and a one-time migration source.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ..base import BaseEXT
from ..call_debug import trace_public_class
from ..config import (ConfigStateError, _project_folder, current_mode, get_op_state, project_config,
                      set_op_states)
from ..parhelper import ParTemplate
from .library import (PresetError, PresetLibrary, Record, ValidationError, canonical_records, record_key,
                      records_differ, snapshot_differences)
from .protocol import (EXCLUDED_STYLES, SEQUENCE_STYLE, ParameterAdapter, ParameterTransaction,
                       PresetAdapter, PresetTransaction, _parameter_rollback_scope, find_par, owner_matches,
                       parameter_record,
                       relative_owner, sequence_record)

try:
    from td import COMP, Par, run  # type: ignore
except (ImportError, ModuleNotFoundError):
    from ..td_mock import COMP, Par, run


_HOOKS = {
    "presetParameters", "presetChildren", "presetAdapters", "presetPrepare",
    "presetWriteParameter", "onPresetChildrenMismatch", "onPresetSaved", "onPresetRecalled",
}
_HANDLERS = {
    "HandleParValueChange", "HandleParValuesChanged",
    "HandleParGroupValuesChanged", "HandleSeqValuesChanged", "HandleCustomParsChanged",
    "onParPresetsave", "onParPresetsaveas", "onParPresetrecall",
    "onParPresetrefresh", "onParPresetlibrary",
}


def _is_deleted_par_error(exc: BaseException) -> bool:
    """True for TD's error on reading a destroyed Par (``tdError: Invalid Par object.``)."""
    return type(exc).__name__ == "tdError" and "Invalid Par object" in str(exc)


@trace_public_class(exclude=_HOOKS | _HANDLERS)
class PresetMixin:
    """Opt-in per-COMP presets for an extension owner."""

    presetKind: str = "comp"
    # Lets consumers retire their pre-fix ancestor full-rescan workaround.
    _preset_scoped_child_records = True
    PRESET_PAGE = "Presets"
    # Namespaced so composing before BaseEXT never shadows BaseEXT.STORAGE_KEY.
    PRESET_STORAGE_KEY = "td_tools_preset_ext"
    # Pre-0.6.0 identity in OP storage: read as a fallback and migrated once.
    IDENTITY_KEY = "td_tools_preset_identity"
    # Key of the identity in the config state file (``ops: <owner path>: preset:``).
    PRESET_STATE_KEY = "preset"
    LIBRARY_DIR = "presets"
    CHILD_PREFIX = "child"
    # A recall whose adapters have not settled after this many deferred frames
    # is rolled back (20 s at 60 fps).
    RECALL_SETTLE_FRAMES = 1200
    # A recall whose owners have not finished preparing structure after this
    # many deferred frames fails before any state is written (20 s at 60 fps).
    RECALL_PREPARE_FRAMES = 1200

    def __init__(self, ownerComp: COMP, *, library_file: str | None = None) -> None:
        self.ownerComp = ownerComp
        self.Me = getattr(self, "Me", ownerComp)
        self._checkPresetMixinOrder()
        self._preset_busy = False
        self._preset_refresh_pending = False
        self._preset_pending_recall: dict[str, Any] | None = None
        self._preset_stopped = False
        self._preset_jobs: dict[str, Any] = {}
        self._preset_library: PresetLibrary | None = None
        self._preset_library_path: Path | None = None
        self._preset_library_error = ""
        self._preset_deduplicated: list[str] = []
        # Why identity is kept in OP storage instead of the state file ("" = state file).
        self._preset_state_note = ""
        # (mode, value) of an identity the state file refused; retried on the next read.
        self._preset_unsaved: tuple[str | None, Any] | None = None
        self._ensurePresetParameters(library_file)
        # The Presets page is created after BaseEXT configured its selectors and
        # properties; refresh them so the page's pulses are watched.
        refresh = getattr(self, "HandleCustomParsChanged", None)
        if refresh is not None:
            refresh()
        # Incremental "modified" tracking (task 0056). Created after the page
        # and BaseEXT's refresh: a callback that arrives before this point (the
        # owner's postInit may run PresetMixin.__init__ last) is ignored by
        # ``_presetNoteChange``, and the first full compare below covers it.
        self._presetResetTracking()
        self._storePresetInstanceOnOwner()
        self._loadPresetLibrary()
        self._presetQueue("_presetInitialRefresh")

    def _presetIsCurrent(self) -> bool:
        """A valid COMP can already belong to a newer extension instance."""
        owner = self.ownerComp
        return (not self._preset_stopped and getattr(owner, "valid", True)
                and owner.fetch(self.PRESET_STORAGE_KEY, None, search=False) is self)

    def _presetQueue(self, method: str) -> None:
        self._preset_jobs[method] = run(f"args[0].{method}()", self, delayFrames=1,
                                        fromOP=self.ownerComp)

    def _presetInitialRefresh(self) -> None:
        if self._presetIsCurrent():
            self.RefreshPresetStatus()

    def _presetCancelDeferred(self) -> None:
        """Stop this instance's queued work without rolling back a successor's state.

        Safe to call from onDestroyTD even if postInit never reached PresetMixin.
        A pending recall may have written during begin(); its new owner must
        reconcile that state rather than letting this obsolete instance restore it.
        """
        self._preset_stopped = True
        for job in getattr(self, "_preset_jobs", {}).values():
            if job is not None and hasattr(job, "kill"):
                try:
                    job.kill()
                except Exception:
                    pass
        self._preset_jobs = {}
        self._preset_pending_recall = None
        self._preset_refresh_pending = False

    # -- composition -------------------------------------------------------

    def _storePresetInstanceOnOwner(self) -> None:
        """Store this extension on the owner with a ``None`` startup value.

        TD saves a COMP's storage as one pickled blob and loses all of it on
        load when any value cannot be restored. An extension instance cannot:
        its class lives in a DAT module that is not importable while the file
        loads. A startup value is saved apart and restored instead, so the
        owner's other keys (the preset identity among them) survive a save and
        reopen. Same rule as ``BaseEXT.STORAGE_KEY`` (task 0051).
        """
        owner = self.ownerComp
        if hasattr(owner, "store"):
            owner.store(self.PRESET_STORAGE_KEY, self)
        if hasattr(owner, "storeStartupValue"):
            owner.storeStartupValue(self.PRESET_STORAGE_KEY, None)

    def _checkPresetMixinOrder(self) -> None:
        mro = type(self).__mro__
        if BaseEXT in mro and mro.index(BaseEXT) < mro.index(PresetMixin):
            raise TypeError(
                f"{type(self).__name__}: list PresetMixin before BaseEXT in the class "
                "bases so parameter changes reach the preset status refresh"
            )

    # -- hooks the owner may override ----------------------------------------

    def presetParameters(self) -> list[Par]:
        """Parameters captured by default: custom pars outside the Presets page.

        Pulses, headers, sequence counters and read-only parameters are skipped.
        """
        return [
            par for par in getattr(self.ownerComp, "customPars", [])
            if getattr(getattr(par, "page", None), "name", None) != self.PRESET_PAGE
            and str(getattr(par, "style", "") or "") not in EXCLUDED_STYLES
            and not getattr(par, "readOnly", False)
        ]

    def presetChildren(self) -> dict[str, COMP]:
        """Keyed child COMPs whose own PresetMixin state is embedded in this preset."""
        return {}

    def presetAdapters(self) -> list[PresetAdapter]:
        """Extra adapters for state that custom parameters do not cover."""
        return []

    def presetPrepare(self, context: dict[str, Any]) -> bool:
        """Settle this owner's structure for a recall; return True when ready.

        Called during ``RecallPreset`` before any transaction is built or any
        state is written, for the recalling owner and then for every child the
        preset and a fresh ``presetChildren()`` share, recursively. ``context``
        is relative to this owner: ``preset_id``, ``name``, ``records`` (owners
        ``"."``/adapter names and ``child/<key>/...``), ``selection``,
        ``children`` (``child_key``/``parent_key`` relative to this owner) and
        ``frames`` (0 on the first poll). While any owner returns False the
        recall re-polls every reachable owner one frame later, until
        ``RECALL_PREPARE_FRAMES``. Hooks are polled every frame: start
        structural work once, then report readiness. Prepare writes are the
        owner's structural policy and are never journaled or rolled back. The
        default is ready, which keeps a recall synchronous.
        """
        return True

    def presetWriteParameter(self, par: Par, value: Any, record: Record) -> bool:
        """Write one recalled parameter yourself; return True when you did.

        Called during recall for every parameter record of this owner's
        parameter transaction and of its ``ParameterAdapter`` (target)
        transactions, in ``begin()`` after the parameter's before-state is
        journaled and before the default write. ``par`` is the receiving
        parameter, ``value`` the decoded value (the resolved operator for an
        operator reference, ``""`` for an empty one; the raw constant for an
        expression record) and ``record`` a copy of the record, its owner
        relative to the transaction. Return True to skip the default write.
        Rollback and readback still apply: rollback restores the journaled
        parameter and its bind root, and verify reads the parameter back as the
        default write would (through its bind when it is bound). Return a bool;
        anything else fails the recall. The default writes nothing (False).
        """
        return False

    def onPresetChildrenMismatch(self, expected: dict[str, str], actual: dict[str, str]) -> None:
        """Reconcile child membership before recall; the default does nothing.

        ``expected`` and ``actual`` map child key to preset kind. After this
        returns, ``presetChildren()`` is read again; a remaining mismatch fails
        the recall before any write.
        """
        return None

    # -- public API ------------------------------------------------------------

    @property
    def PresetLibrary(self) -> PresetLibrary | None:
        """The loaded library, or ``None`` when ``Presetlibrary`` could not load."""
        return self._preset_library

    @property
    def PresetIdentity(self) -> tuple[str, int]:
        """``(preset_id, revision)`` for this owner in the current library, or ``("", 0)``.

        Read from the config state file for the active mode; see *Identity* in
        ``docs/presets.md`` for the storage fallback and migration.
        """
        identity = self._readPresetIdentity()
        if not isinstance(identity, dict):
            return "", 0
        if not self._presetLibraryMatches(identity.get("library")):
            return "", 0
        preset_id = str(identity.get("id") or "")
        revision = identity.get("revision", 0)
        return (preset_id, int(revision)) if preset_id and isinstance(revision, int) else ("", 0)

    def CapturePreset(self) -> dict[str, Any]:
        """Snapshot this owner, its adapters and child owners without writing."""
        records, selection, children = self._presetSnapshot("", "")
        return {"records": records, "selection": selection, "children": children}

    def SavePresetAs(self, name: str | None = None) -> dict[str, Any]:
        """Publish the current state as a new named preset of this owner's kind."""
        return self._presetCommand("save_as", name=name)

    def SavePreset(self) -> dict[str, Any]:
        """Overwrite this owner's current preset at its accepted revision."""
        return self._presetCommand("save")

    def RecallPreset(self, preset_id: str | None = None) -> dict[str, Any]:
        """Restore a preset through prepare, preflight, journaled writes and readback.

        Owners whose ``presetPrepare`` is not ready defer the recall by frames
        before anything is written (``pending: True``, ``phase: "prepare"``).
        Any failure afterwards rolls back every participant whose ``begin()``
        was called, including one whose ``begin()`` raised partway.
        Adapters that need to settle defer completion by frames; the result then
        carries ``pending: True`` and the owner stays busy until it finishes.
        """
        return self._presetCommand("recall", preset_id=preset_id)

    def RefreshPresetStatus(self, check_disk: bool = True) -> dict[str, Any]:
        """Recompare authored state to the saved record; writes no owner state.

        The full compare: it re-snapshots the owner tree, compares every record
        with the saved preset and rebuilds the incremental tracking state (the
        saved-record index, the capturable set and the dirty set) that later
        value changes update one record at a time.
        """
        if self._preset_busy:
            return {"ready": False, "busy": True}
        self._preset_busy = True
        try:
            self._preset_full_pending = False
            self._preset_notes.clear()
            if check_disk:
                self._presetFollowLibraryPath()
            preset_id, revision = self.PresetIdentity
            library = self._presetRequireLibrary()
            if check_disk and library.refresh_if_changed():
                self._presetRenderMenu()
            if self._preset_parent is None:
                self._presetAdoptParent()
            records, selection, children = self._presetSnapshot("", "")
            current, modified, state = "", False, ""
            dirty: set[tuple[str, str]] = set()
            self._preset_saved_index = None
            self._preset_saved_meta = None
            self._preset_revision_changed = False
            if preset_id:
                try:
                    saved = library.get(preset_id)
                except ValidationError:
                    self._setPresetIdentity("", 0)
                    preset_id = ""
                    state = "Saved preset no longer exists; use Save As"
                else:
                    dirty = snapshot_differences(saved, records, selection, children=children)
                    modified = bool(dirty)
                    self._preset_saved_index = {record_key(row): row for row in saved["records"]}
                    self._preset_saved_meta = (preset_id, saved["revision"], saved["name"])
                    self._preset_revision_changed = revision != saved["revision"]
                    current = saved["name"] + ("*" if modified else "")
                    state = "Modified" if modified else "Matches saved preset"
            self._preset_dirty = dirty
            if not preset_id and not state:
                state = f"Ready: {len(records)} authored parameters; use Save As"
            self._setPresetOutputs(current, modified, self._presetStatusSuffixes(state))
            result = {"ready": True, "current": current, "modified": modified,
                      "count": len(records), "preset_id": preset_id}
        except Exception as exc:
            # An unverified comparison is never proof of a clean state, and an
            # unverified capturable set is never a base for one-record compares.
            self._presetInvalidateCapture()
            label = str(self.ownerComp.par.Presetcurrent.eval()).rstrip("*")
            self._setPresetOutputs(label + ("*" if label else ""), bool(label), str(exc))
            return {"ready": False, "error": str(exc)}
        finally:
            self._preset_busy = False
        # The parent's saved record embeds this owner's; hand it the fresh
        # records so its dirty set follows without a snapshot of its own.
        self._presetForwardToParent({record_key(row): row for row in records}, {}, complete=True)
        return result

    # -- parameter callbacks (dispatched by BaseEXT) ---------------------------

    def onParPresetsave(self) -> None:
        self.SavePreset()

    def onParPresetsaveas(self) -> None:
        self.SavePresetAs()

    def onParPresetrecall(self) -> None:
        self.RecallPreset()

    def onParPresetrefresh(self) -> None:
        self.RefreshPresetStatus(check_disk=True)

    def onParPresetlibrary(self, par: Par | None = None, val: Any = None, prev: Any = None) -> None:
        # A value change: BaseEXT dispatches (par, val, prev); a pulse handler may take
        # none. The defaults keep a direct ``onParPresetlibrary()`` call working.
        self._loadPresetLibrary()
        self.RefreshPresetStatus(check_disk=False)

    def HandleCustomParsChanged(self) -> None:
        """Forward to BaseEXT, then treat the edit as structural: full compare next.

        Parameters appended, removed or re-filtered since the last snapshot
        are unknown to the capturable set; the next deferred refresh is a
        full compare, which rebuilds it (also the exit of ``SuspendCallbacks``,
        which ``ParameterTransaction`` and staged rebuilds use).
        """
        handler = getattr(super(), "HandleCustomParsChanged", None)
        if handler is not None:
            handler()
        if not self._presetTrackingReady():
            return
        self._presetInvalidateCapture()
        self._presetRequestFullCompare()

    def HandleParValueChange(self, par: Par, prev: Any = None) -> None:
        handler = getattr(super(), "HandleParValueChange", None)
        if handler is not None:
            handler(par, prev)
        self._presetNoteChange(par)

    def HandleParValuesChanged(self, changes: list[tuple[Par, Any]]) -> None:
        handler = getattr(super(), "HandleParValuesChanged", None)
        if handler is not None:
            handler(changes)
        for par, _prev in changes:
            self._presetNoteChange(par)

    def HandleParGroupValuesChanged(self, changes: list[tuple[Par, Any]]) -> None:
        handler = getattr(super(), "HandleParGroupValuesChanged", None)
        if handler is not None:
            handler(changes)
        for par, _prev in changes:
            self._presetNoteChange(par)

    def HandleSeqValuesChanged(self, changes: list[tuple[Par, Any]]) -> None:
        handler = getattr(super(), "HandleSeqValuesChanged", None)
        if handler is not None:
            handler(changes)
        for par, _prev in changes:
            self._presetNoteChange(par)

    def _presetNoteChange(self, par: Any) -> None:
        """Note one changed parameter for the next deferred refresh.

        ``None`` (state the owner holds outside its parameters, an adapter
        edit) and a deleted Par (a removed sequence row, task 0055) cannot be
        attributed to one record and request a full compare. A parameter the
        last snapshot captured, or attributed through a bind facade to a
        child's record, is compared on its own one frame later; anything else
        (excluded by ``presetParameters()``, the Presets page, a parameter
        appended since the last snapshot) schedules nothing. Tolerates being
        called before ``PresetMixin.__init__`` ran.
        """
        if not self._presetTrackingReady():
            return
        if par is None:
            self._presetRequestFullCompare()
            return
        try:
            page_name = getattr(getattr(par, "page", None), "name", None)
            name = str(par.name)
        except Exception as exc:
            # A batched callback can still hold the Par of a removed sequence
            # row. A removed row is a structural change: full compare.
            if not _is_deleted_par_error(exc):
                raise
            self._presetRequestFullCompare()
            return
        if page_name == self.PRESET_PAGE or self._preset_busy:
            return
        if self._preset_capture_names is None:
            self._presetRequestFullCompare()
            return
        if name in self._preset_capture_names:
            self._preset_notes.add(("own", name))
        elif name in self._preset_facade_targets:
            self._preset_notes.add(("facade", name))
        else:
            return
        self._presetScheduleRefresh()

    def _presetDeferredRefresh(self) -> None:
        """One frame after the first note: compare the noted records, or the tree."""
        if not self._presetIsCurrent():
            return
        if not self._preset_refresh_pending:
            return
        self._preset_refresh_pending = False
        if self._preset_full_pending or self._preset_capture_names is None:
            self.RefreshPresetStatus(check_disk=False)
            return
        notes, self._preset_notes = self._preset_notes, set()
        if self._preset_busy or not notes:
            return
        captured: dict[tuple[str, str], Record | None] = {}
        errors: dict[tuple[str, str], str] = {}
        for kind, name in sorted(notes):
            key = (".", name) if kind == "own" else self._preset_facade_targets.get(name)
            if key is None:
                continue
            try:
                records = self._presetRecordsAt(*key)
            except Exception as exc:
                errors[key] = str(exc)
                continue
            if records is None:
                captured[key] = None
            else:
                for record in records:
                    captured[record_key(record)] = record
        self._presetApplyRecords(captured, errors)

    # -- incremental modified tracking (task 0056) ------------------------------

    def _presetResetTracking(self) -> None:
        """Create the per-instance tracking state (a fresh instance knows nothing)."""
        # Keys of the current preset's records, built by the full compare only.
        self._preset_saved_index: dict[tuple[str, str], Record] | None = None
        # (preset_id, saved revision, name) of that preset.
        self._preset_saved_meta: tuple[str, int, str] | None = None
        # Whether the accepted revision differs from the saved one (status suffix).
        self._preset_revision_changed = False
        # Keys known to differ from the saved preset; Presetmodified is bool(dirty).
        self._preset_dirty: set[tuple[str, str]] = set()
        # ("own", name) / ("facade", name) noted since the last deferred refresh.
        self._preset_notes: set[tuple[str, str]] = set()
        self._preset_full_pending = False
        # (parent COMP, child key) set by the parent's walks; None when unknown.
        self._preset_parent: tuple[Any, str] | None = None
        self._preset_parent_searched = False
        self._presetInvalidateCapture()

    def _presetInvalidateCapture(self) -> None:
        """Forget the capturable set; the next note requests a full compare."""
        # Names this owner's own adapter captures after facade deduplication.
        self._preset_capture_names: set[str] | None = None
        # Deduplicated facade name -> the child record key it is attributed to.
        self._preset_facade_targets: dict[str, tuple[str, str]] = {}
        # Child key -> child COMP path from the last snapshot.
        self._preset_child_keys: dict[str, str] = {}
        self._preset_notes = set()

    def _presetTrackingReady(self) -> bool:
        return isinstance(getattr(self, "_preset_dirty", None), set)

    def _presetScheduleRefresh(self) -> None:
        if self._preset_refresh_pending:
            return
        self._preset_refresh_pending = True
        self._presetQueue("_presetDeferredRefresh")

    def _presetRequestFullCompare(self) -> None:
        """Make the next deferred refresh a full compare (none while a command runs)."""
        self._preset_full_pending = True
        if self._preset_busy:
            return
        self._presetScheduleRefresh()

    def _presetCaptureRecord(self, name: str) -> list[Record] | None:
        """This owner's fresh records for one of its own parameters, or ``None`` when absent.

        The parameter's record plus, for a sequence block parameter, its
        sequence's count record (a block value change may follow a resize).
        """
        par = find_par(self.ownerComp, name)
        if par is None:
            return None
        records = [parameter_record(par, ".", reference_owner=self.ownerComp)]
        sequence = getattr(par, "sequence", None)
        if sequence is not None and str(getattr(par, "style", "") or "") != SEQUENCE_STYLE:
            records.append(sequence_record(sequence, "."))
        return canonical_records(records)

    def _presetCachedChild(self, key: str) -> "PresetMixin":
        """The child extension the last snapshot recorded under ``key``."""
        path = self._preset_child_keys.get(key)
        comp = self.ownerComp.op(path) if path else None
        extension = comp.fetch(self.PRESET_STORAGE_KEY, None, search=False) if comp is not None else None
        if not isinstance(extension, PresetMixin) or not extension._presetTrackingReady():
            raise PresetError(f"Child {key} ({path}) has no PresetMixin extension")
        return extension

    def _presetRecordsAt(self, owner: str, parameter: str) -> list[Record] | None:
        """Fresh records for the record key ``(owner, parameter)``, in this owner's namespace.

        ``"."`` is captured here; ``child/<key>/...`` is asked of that child,
        which captures the parameter itself (the parent never captures a
        facade). ``None`` when the parameter no longer exists.
        """
        if owner == ".":
            return self._presetCaptureRecord(parameter)
        parts = owner.split("/")
        if len(parts) < 2 or parts[0] != self.CHILD_PREFIX or not parts[1]:
            raise PresetError(f"{owner}/{parameter} is not a parameter or child record of {self.ownerComp.path}")
        key, rest = parts[1], "/".join(parts[2:]) or "."
        records = self._presetCachedChild(key)._presetRecordsAt(rest, parameter)
        if records is None:
            return None
        prefix = f"{self.CHILD_PREFIX}/{key}"
        return [{**row, "owner": self._joinOwner(prefix, row["owner"])} for row in records]

    def _presetApplyRecords(self, captured: dict[tuple[str, str], Record | None],
                            errors: dict[tuple[str, str], str], *, complete_prefix: str = "") -> None:
        """Compare freshly captured records with the saved index and render.

        ``captured`` maps record keys (this owner's namespace) to a record, or
        ``None`` when the parameter is gone; ``errors`` holds keys whose capture
        raised (kept dirty: unverified is never clean). With ``complete_prefix``
        the records are a child's whole state and every saved key under that
        prefix is accounted for. Outputs are rendered and the records forwarded
        to this owner's parent.
        """
        index = self._preset_saved_index
        dirty = self._preset_dirty
        if index is not None:
            for key, record in captured.items():
                saved = index.get(key)
                if record is None:
                    differs = saved is not None
                else:
                    differs = saved is None or records_differ(record, saved)
                if differs:
                    dirty.add(key)
                else:
                    dirty.discard(key)
            if complete_prefix:
                for key in set(index) | set(dirty):
                    if key[0] == complete_prefix or key[0].startswith(complete_prefix + "/"):
                        if key not in captured and key not in errors:
                            if key in index:
                                dirty.add(key)
                            else:
                                dirty.discard(key)
            dirty.update(errors)
        self._presetRenderTracked("; ".join(errors.values()))
        self._presetForwardToParent(captured, errors, complete_prefix=complete_prefix)

    def _presetStatusSuffixes(self, state: str) -> str:
        """Append the standing suffixes in their fixed order (shared by both paths)."""
        if self._preset_revision_changed:
            state += "; saved revision changed, Recall or Save As before Save"
        if self._preset_deduplicated:
            state += f"; {len(self._preset_deduplicated)} bound facades deduplicated"
        if self._preset_state_note:
            state += f"; identity kept in owner storage ({self._preset_state_note})"
        return state

    def _presetRenderTracked(self, error: str = "") -> None:
        """Render the outputs from the dirty set, as the full compare words them."""
        meta = self._preset_saved_meta
        if meta is None:
            # No current preset: the last full compare's text stands.
            if error:
                self._presetStatus(error)
            return
        _preset_id, _revision, name = meta
        modified = bool(self._preset_dirty)
        if error:
            self._setPresetOutputs(name + ("*" if modified else ""), modified, error)
            return
        state = "Modified" if modified else "Matches saved preset"
        self._setPresetOutputs(name + ("*" if modified else ""), modified, self._presetStatusSuffixes(state))

    def _presetAdoptParent(self) -> None:
        """Once per init: adopt the nearest ancestor whose cached child keys name this COMP.

        A reinitialized child lost its registration; the walk reads cached
        state only and never calls an ancestor's ``presetChildren()``.
        """
        if self._preset_parent_searched:
            return
        self._preset_parent_searched = True
        own_path = getattr(self.ownerComp, "path", None)
        comp = self.ownerComp.parent() if hasattr(self.ownerComp, "parent") else None
        while comp is not None:
            try:
                candidate = comp.fetch(self.PRESET_STORAGE_KEY, None, search=False)
            except Exception:
                candidate = None
            if isinstance(candidate, PresetMixin) and candidate._presetTrackingReady():
                for key, path in candidate._preset_child_keys.items():
                    if path == own_path:
                        self._preset_parent = (comp, key)
                        return
            comp = comp.parent()

    def _presetForwardToParent(self, captured: dict[tuple[str, str], Record | None],
                               errors: dict[tuple[str, str], str], *, complete: bool = False,
                               complete_prefix: str = "") -> None:
        """Hand freshly captured records (owners relative to this owner) to the parent."""
        link = self._preset_parent
        if link is None:
            return
        parent_comp, key = link
        try:
            parent = parent_comp.fetch(self.PRESET_STORAGE_KEY, None, search=False)
        except Exception:
            parent = None
        if (not isinstance(parent, PresetMixin) or not parent._presetTrackingReady()
                or parent._preset_child_keys.get(key) != getattr(self.ownerComp, "path", None)):
            # Stale registration; the parent's next snapshot registers again.
            self._preset_parent = None
            return
        if complete_prefix:
            parent._presetNoteChildRecords(key, captured, errors, complete_prefix=complete_prefix)
        else:
            parent._presetNoteChildRecords(key, captured, errors, complete=complete)

    def _presetNoteChildRecords(self, key: str, captured: dict[tuple[str, str], Record | None],
                                errors: dict[tuple[str, str], str] | None = None, *,
                                complete: bool = False, complete_prefix: str = "") -> None:
        """A child's fresh records, compared against this owner's own saved preset.

        Owners are relative to the child (``"."``, an adapter name,
        ``child/anim``); they are prefixed into this owner's namespace and
        only those keys move in the dirty set. ``complete`` means the records
        are the child's whole state. A busy owner ignores the notification:
        its command's full compare follows. ``complete_prefix`` identifies a
        complete descendant subtree in the child's namespace; receiving one
        must never imply completeness for its siblings or ancestors.
        """
        if not self._presetTrackingReady() or self._preset_busy:
            return
        prefix = f"{self.CHILD_PREFIX}/{key}"
        mapped: dict[tuple[str, str], Record | None] = {}
        for (owner, parameter), record in captured.items():
            full = self._joinOwner(prefix, owner)
            mapped[(full, parameter)] = None if record is None else {**record, "owner": full}
        mapped_errors = {(self._joinOwner(prefix, owner), parameter): text
                         for (owner, parameter), text in (errors or {}).items()}
        scope = self._joinOwner(prefix, complete_prefix) if complete_prefix else prefix if complete else ""
        self._presetApplyRecords(mapped, mapped_errors, complete_prefix=scope)

    # -- parameters and outputs -------------------------------------------------

    def _presetPage(self) -> Any:
        for page in getattr(self.ownerComp, "customPages", []):
            if page.name == self.PRESET_PAGE:
                return page
        return self.ownerComp.appendCustomPage(self.PRESET_PAGE)

    def _ensurePresetParameters(self, library_file: str | None) -> None:
        page = self._presetPage()
        # Empty means "not overridden": the project's presets.library, then
        # presets/ (see _presetLibraryPath).
        default_library = library_file or ""
        created: dict[str, Any] = {}
        for name, style, default, help_text in (
            ("Preset", "StrMenu", "",
             "Saved preset of this kind to recall. Selecting alone does not recall; pulse Recall."),
            ("Presetname", "Str", "",
             "Name used by Save As. Names are unique per preset kind within one library."),
            ("Presetsave", "Pulse", None,
             "Overwrite this COMP's current preset, keeping its name and identity."),
            ("Presetsaveas", "Pulse", None,
             "Save the current authored state as a new independent named preset."),
            ("Presetrecall", "Pulse", None,
             "Restore the selected preset. Every participant is checked first; any failure rolls back."),
            ("Presetrefresh", "Pulse", None,
             "Reload the library from disk and recompare the current state. Writes nothing."),
            ("Presetlibrary", "File", default_library,
             "Preset library folder for this COMP, with one file per preset. Empty: "
             "presets.library from config.yaml (active mode), else presets/. "
             "Relative paths resolve from the project folder. Legacy JSON files remain readable."),
            ("Presetcurrent", "Str", "",
             "Current preset name. An asterisk means the authored state differs from its saved record."),
            ("Presetmodified", "Toggle", False,
             "On when the authored state differs from this COMP's current preset."),
            ("Presetstatus", "Str", "Starting",
             "Latest command result or error."),
        ):
            read_only = name in {"Presetcurrent", "Presetmodified", "Presetstatus"}
            par = ParTemplate(
                name, par_type=style, default=default, help=help_text, readOnly=read_only or None,
            ).createPar(page)
            if par is not None:
                created[name] = par
        for name in ("Presetsave", "Presetlibrary", "Presetcurrent"):
            if name in created:
                created[name].startSection = True

    def _setPresetOutputs(self, current: str, modified: bool, status: str) -> None:
        pars = self.ownerComp.par
        if pars.Presetcurrent.eval() != current:
            pars.Presetcurrent.val = current
        if bool(pars.Presetmodified.eval()) != modified:
            pars.Presetmodified.val = int(modified)
        self._presetStatus(status)

    def _presetStatus(self, message: str) -> None:
        if self.ownerComp.par.Presetstatus.eval() != message:
            self.ownerComp.par.Presetstatus.val = message

    # -- library ----------------------------------------------------------------

    @staticmethod
    def _presetProjectBase() -> Path:
        return _project_folder() or Path.cwd()

    def _presetLibraryPath(self) -> Path:
        """The library file: ``Presetlibrary``, else config.yaml's ``presets.library``,
        else ``presets/``; relative paths from the project folder."""
        raw = str(self.ownerComp.par.Presetlibrary.eval()).strip()
        if not raw:
            try:
                settings = project_config().get("presets")
            except ConfigStateError as exc:
                raise PresetError(f"Cannot read presets.library: {exc}") from exc
            configured = settings.get("library") if isinstance(settings, dict) else None
            raw = str(configured).strip() if configured else ""
        if not raw:
            raw = self.LIBRARY_DIR
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = self._presetProjectBase() / path
        return path

    def _libraryToken(self) -> str:
        return str(self._preset_library_path) if self._preset_library_path is not None else ""

    def _presetStateLibraryToken(self) -> str:
        """The library as stored in the state file: project-relative when inside it."""
        if self._preset_library_path is None:
            return ""
        path = Path(os.path.normpath(self._preset_library_path))
        base = Path(os.path.normpath(self._presetProjectBase()))
        try:
            return path.relative_to(base).as_posix()
        except ValueError:
            return str(path)

    def _presetLibraryMatches(self, token: Any) -> bool:
        """True when a stored library token (relative or absolute) names the loaded library."""
        if self._preset_library_path is None or not isinstance(token, str) or not token:
            return False
        stored = Path(token).expanduser()
        if not stored.is_absolute():
            stored = self._presetProjectBase() / stored
        return os.path.normpath(stored) == os.path.normpath(self._preset_library_path)

    def _loadPresetLibrary(self) -> None:
        self._preset_library = None
        self._preset_library_path = None
        self._preset_library_error = ""
        try:
            path = self._presetLibraryPath()
            path.parent.mkdir(parents=True, exist_ok=True)
            self._preset_library = PresetLibrary(path)
            self._preset_library_path = path
            self._presetRenderMenu()
        except Exception as exc:
            self._preset_library_error = str(exc)
            self._presetStatus(f"Cannot load preset library: {exc}")

    def _presetFollowLibraryPath(self) -> None:
        """Reload when the resolved library path changed (config.yaml or mode edit).

        A path that cannot be resolved keeps the loaded library; an unloaded
        library is retried.
        """
        try:
            wanted = self._presetLibraryPath()
        except Exception:
            wanted = None
        if self._preset_library is None or (wanted is not None and wanted != self._preset_library_path):
            self._loadPresetLibrary()

    def _presetRequireLibrary(self) -> PresetLibrary:
        if self._preset_library is None:
            raise PresetError(self._preset_library_error or "Preset library is not loaded")
        return self._preset_library

    def _presetKind(self) -> str:
        kind = str(self.presetKind).strip().casefold()
        if not kind:
            raise PresetError("presetKind must be a nonempty string")
        return kind

    def _presetRenderMenu(self) -> None:
        library = self._preset_library
        entries = sorted(library.catalog(self._presetKind()), key=lambda row: row["name"].casefold()) if library is not None else []
        par = self.ownerComp.par.Preset
        selected = str(par.eval())
        par.menuNames = [entry["name"] for entry in entries]
        par.menuLabels = [entry["name"] for entry in entries]
        legacy = next((entry for entry in entries if entry["id"] == selected), None)
        if legacy is not None:
            par.val = legacy["name"]

    def _presetSelectedId(self, value: str) -> str:
        """Resolve a readable selection; retain compatibility with stored IDs and callers."""
        entries = self._presetRequireLibrary().catalog()
        for field in ("id", "name"):
            found = next((entry for entry in entries if entry[field] == value
                          and (field == "id" or entry["kind"] == self._presetKind())), None)
            if found is not None:
                return str(found["id"])
        raise PresetError(f"Preset not found: {value}")

    def _presetSelectIdentity(self, preset_id: str, snapshot: Any = None) -> None:
        """Update a selector only after its recall has committed successfully.

        ``snapshot`` is one validated disk view shared by every owner of the
        library path during a recall; without it the library checks disk itself.
        """
        library = self._presetRequireLibrary()
        if snapshot is None:
            library.refresh_if_changed()
        else:
            library._adopt_snapshot(snapshot)
        self._presetRenderMenu()
        self.ownerComp.par.Preset.val = (
            self._presetRequireLibrary().get(preset_id)["name"] if preset_id else ""
        )

    # -- identity (config state, storage fallback) ------------------------------

    @staticmethod
    def _presetLegacyIdentity(value: Any) -> dict[str, Any] | None:
        """A well-formed identity dict from OP storage, or ``None``."""
        if not isinstance(value, dict):
            return None
        preset_id, revision = value.get("id"), value.get("revision")
        if not isinstance(preset_id, str) or not preset_id or not isinstance(revision, int):
            return None
        library = value.get("library")
        return {"id": preset_id, "revision": revision, "library": library if isinstance(library, str) else ""}

    def _readPresetIdentity(self) -> Any:
        """This owner's identity for the active mode: state file, else OP storage.

        When the state file has no ``preset`` entry for this owner and mode, a
        well-formed identity in OP storage is copied into it once (migration);
        later reads use the state entry, also when it is ``None``. When the
        state file cannot be used, OP storage is read and the reason is kept for
        ``Presetstatus``. An identity whose state write failed is written first.
        """
        owner = self.ownerComp
        absent = object()
        try:
            if self._preset_unsaved is not None:
                mode, value = self._preset_unsaved
                set_op_states([(owner, self.PRESET_STATE_KEY, value)], mode=mode)
                self._preset_unsaved = None
            stored = get_op_state(owner, self.PRESET_STATE_KEY, absent)
            if stored is absent:
                stored = None
                legacy = self._presetLegacyIdentity(owner.fetch(self.IDENTITY_KEY, None, search=False))
                if legacy is not None:
                    library = legacy["library"]
                    if self._presetLibraryMatches(library):
                        library = self._presetStateLibraryToken()
                    stored = {**legacy, "library": library}
                    set_op_states([(owner, self.PRESET_STATE_KEY, stored)])
        except (ConfigStateError, TypeError, ValueError) as exc:
            self._preset_state_note = str(exc)
            return owner.fetch(self.IDENTITY_KEY, None, search=False)
        self._preset_state_note = ""
        return stored

    def _setPresetIdentity(self, preset_id: str, revision: int) -> None:
        self._writePresetIdentities([(self, preset_id, revision)])

    @staticmethod
    def _writePresetIdentities(entries: list[tuple["PresetMixin", str, int]]) -> None:
        """Write owners' identities to the state file in one locked write.

        An empty ``preset_id`` stores ``None`` (no current preset; never
        re-migrated). When the state file cannot be written, each identity goes
        to its owner's OP storage instead (the pre-0.6.0 location, absolute
        library path), the reason is kept for ``Presetstatus``, and the next
        identity read retries the state write (a transient lock or disk error
        therefore never leaves the older state entry in charge).
        """
        if not entries:
            return
        items = []
        for ext, preset_id, revision in entries:
            value = ({"id": preset_id, "revision": int(revision), "library": ext._presetStateLibraryToken()}
                     if preset_id else None)
            items.append((ext, value))
        try:
            set_op_states([(ext.ownerComp, ext.PRESET_STATE_KEY, value) for ext, value in items])
        except (ConfigStateError, TypeError, ValueError) as exc:
            try:
                mode: str | None = current_mode()
            except ConfigStateError:
                mode = None
            for (ext, value), (_ext, preset_id, revision) in zip(items, entries):
                ext._preset_state_note = str(exc)
                ext._preset_unsaved = (mode, value)
                ext.ownerComp.store(ext.IDENTITY_KEY, {
                    "id": preset_id, "revision": int(revision), "library": ext._libraryToken(),
                } if preset_id else None)
            return
        for ext, _value in items:
            ext._preset_state_note = ""
            ext._preset_unsaved = None
            # The incremental path renders from the identity the last full
            # compare read; an owner whose identity another owner's command
            # rewrote (a kit recall writing its drums') compares in full next.
            # The busy owner's own command ends in a full compare already.
            if ext._presetTrackingReady() and not ext._preset_busy:
                ext._presetRequestFullCompare()

    # -- snapshot ---------------------------------------------------------------

    @staticmethod
    def _joinOwner(prefix: str, owner: str) -> str:
        if not prefix:
            return owner
        return prefix if owner == "." else f"{prefix}/{owner}"

    @staticmethod
    def _selectionKey(prefix: str, name: str) -> str:
        return name if not prefix else f"{prefix}.{name}"

    def _presetParameterAdapter(self) -> ParameterAdapter:
        return ParameterAdapter([par.name for par in self.presetParameters()])

    def _presetChildExtension(self, key: str, comp: Any) -> "PresetMixin":
        if not isinstance(key, str) or not key or "/" in key or key.strip() != key:
            raise PresetError(f"Child key {key!r} must be a nonempty name without slashes")
        extension = comp.fetch(self.PRESET_STORAGE_KEY, None, search=False) if comp is not None else None
        if not isinstance(extension, PresetMixin):
            raise PresetError(f"Child {key} ({getattr(comp, 'path', comp)}) has no PresetMixin extension")
        # Registration, not discovery: every parent-to-child walk proves the
        # relationship, so the child can notify this COMP's live extension of
        # its edits (the COMP, never this instance: a reinit re-stores itself).
        if extension._presetTrackingReady():
            extension._preset_parent = (self.ownerComp, key)
        return extension

    def _presetSnapshot(
        self, prefix: str, parent_key: str,
    ) -> tuple[list[Record], dict[str, Any], list[dict[str, str]]]:
        owner = self.ownerComp
        child_records: list[Record] = []
        selection: dict[str, Any] = {
            self._selectionKey(prefix, "kind"): self._presetKind(),
            self._selectionKey(prefix, "source_path"): owner.path,
        }
        children: list[dict[str, str]] = []
        child_keys: dict[str, str] = {}
        # Children first: their captured parameters decide which of this
        # owner's bind facades are duplicates.
        for key, comp in self.presetChildren().items():
            child = self._presetChildExtension(key, comp)
            child_keys[key] = getattr(comp, "path", None)
            child_key = f"{parent_key}/{key}" if parent_key else key
            children.append({
                "child_key": child_key, "parent_key": parent_key,
                "kind": child._presetKind(), "child_preset_id": child.PresetIdentity[0],
            })
            child_prefix = self._joinOwner(prefix, f"{self.CHILD_PREFIX}/{key}")
            sub_records, sub_selection, sub_children = child._presetSnapshot(child_prefix, child_key)
            child_records.extend(sub_records)
            selection.update(sub_selection)
            children.extend(sub_children)
        # (source path, parameter) of every child record -> the record's owner
        # (in the caller's namespace), so a facade's bind-chain hit yields the
        # child record key it is attributed to.
        captured_by_children: dict[tuple[Any, str], str] = {}
        for row in child_records:
            source = selection.get(self._selectionKey(row["owner"], "source_path"))
            captured_by_children.setdefault((source, row["parameter"]), row["owner"])
        parameters = []
        deduplicated: list[str] = []
        facade_targets: dict[str, tuple[str, str]] = {}
        for par in self.presetParameters():
            hit = next((key for key in self._bindMasterKeys(par) if key in captured_by_children), None)
            if hit is not None:
                deduplicated.append(par.name)
                target_owner = captured_by_children[hit]
                if prefix:
                    target_owner = relative_owner(target_owner, prefix, ".")
                facade_targets[par.name] = (target_owner, hit[1])
                continue
            parameters.append(par)
        if not prefix:
            self._preset_deduplicated = deduplicated
        adapter = ParameterAdapter([par.name for par in parameters])
        # The capturable set for one-record compares, in this owner's namespace.
        self._preset_capture_names = set(adapter.names or [])
        self._preset_facade_targets = facade_targets
        self._preset_child_keys = child_keys
        records: list[Record] = []
        for record in adapter.capture(owner):
            records.append({**record, "owner": self._joinOwner(prefix, record["owner"])})
        for extra in self.presetAdapters():
            for record in extra.capture(owner):
                records.append({**record, "owner": self._joinOwner(prefix, record["owner"])})
        selection[self._selectionKey(prefix, "parameters")] = " ".join(adapter.names or [])
        if deduplicated:
            selection[self._selectionKey(prefix, "deduplicated")] = " ".join(deduplicated)
        records.extend(child_records)
        return records, selection, children

    @classmethod
    def _bindMasterKeys(cls, par: Any) -> list[tuple[str, str]]:
        """``(owner path, parameter name)`` for every master along a bind chain.

        A facade may bind onto another facade (kit → drum → anim); the chain is
        followed so the state is deduplicated wherever it is actually captured.
        Reads ``mode`` and ``bindMaster`` only; never evaluates the parameter.
        """
        keys: list[tuple[str, str]] = []
        current = par
        for _ in range(16):
            mode = getattr(getattr(current, "mode", None), "name", None) or str(getattr(current, "mode", ""))
            if str(mode).upper() != "BIND":
                break
            master = getattr(current, "bindMaster", None)
            master_owner = getattr(master, "owner", None)
            master_name = getattr(master, "name", None)
            if master is None or master_owner is None or not master_name:
                break
            key = (getattr(master_owner, "path", None), str(master_name))
            if key in keys:
                break
            keys.append(key)
            current = master
        return keys

    # -- recall: prepare --------------------------------------------------------

    @staticmethod
    def _presetRelativeContext(pending: dict[str, Any], prefix: str, owner_key: str) -> dict[str, Any]:
        """The recall's records, selection and child rows relative to one owner.

        ``prefix`` is the owner's record prefix (``child/kick``) and
        ``owner_key`` its child key path (``kick``); both are empty at the root.
        """
        records = [dict(row) for row in pending["records"]]
        selection = dict(pending["selection"])
        children = [dict(row) for row in pending["children"]]
        if prefix:
            records = [{**row, "owner": relative_owner(row["owner"], prefix, ".")}
                       for row in records if owner_matches(row["owner"], prefix)]
            selection = {key[len(prefix) + 1:]: value for key, value in selection.items()
                         if key.startswith(prefix + ".") or key.startswith(prefix + "/")}
        if owner_key:
            base = owner_key + "/"
            children = [
                {**row, "child_key": row["child_key"][len(base):],
                 "parent_key": "" if row["parent_key"] == owner_key else row["parent_key"][len(base):]}
                for row in children if row["child_key"].startswith(base)
            ]
        return {"preset_id": pending["preset_id"], "name": pending["name"], "records": records,
                "selection": selection, "children": children, "frames": pending["frames"]}

    def _presetPrepareTree(self, pending: dict[str, Any], prefix: str, owner_key: str,
                           waiting: list[str]) -> None:
        """Poll this owner's ``presetPrepare`` and then its preset children's, recursively.

        Every reachable owner is polled (no short-circuit) so independent
        structural work starts in the same frame. Paths of owners that are not
        ready are appended to ``waiting``. While this owner is not ready, a child
        that has no PresetMixin extension yet is skipped as still under
        construction; once it reports ready, such a child fails the recall.
        """
        path = getattr(self.ownerComp, "path", str(self.ownerComp))
        context = self._presetRelativeContext(pending, prefix, owner_key)
        try:
            ready = self.presetPrepare(context)
        except Exception as exc:
            raise PresetError(f"{path}: presetPrepare raised {type(exc).__name__}: {exc}") from exc
        if not isinstance(ready, bool):
            raise PresetError(f"{path}: presetPrepare returned {ready!r}; return True or False")
        if not ready:
            waiting.append(path)
        expected = {
            row["child_key"].rsplit("/", 1)[-1]
            for row in pending["children"] if row["parent_key"] == owner_key
        }
        for key, comp in self.presetChildren().items():
            if key not in expected:
                continue
            if not ready:
                extension = (comp.fetch(self.PRESET_STORAGE_KEY, None, search=False)
                             if comp is not None else None)
                if not isinstance(extension, PresetMixin):
                    continue
            child = self._presetChildExtension(key, comp)
            child_key = f"{owner_key}/{key}" if owner_key else key
            child_prefix = self._joinOwner(prefix, f"{self.CHILD_PREFIX}/{key}")
            child._presetPrepareTree(pending, child_prefix, child_key, waiting)

    # -- recall -----------------------------------------------------------------

    def _presetTransactions(
        self,
        records: list[Record],
        children_rows: list[dict[str, str]],
        selection: dict[str, Any],
        prefix: str,
        parent_key: str,
    ) -> list[PresetTransaction]:
        owner = self.ownerComp
        transactions: list[PresetTransaction] = []
        own_owner = prefix or "."
        source = selection.get(self._selectionKey(prefix, "source_path"))
        own_records = [{**row, "owner": "."} for row in records if row["owner"] == own_owner]
        own = ParameterAdapter(None).transaction(owner, own_records, source_path=source)
        own.write_hook = self.presetWriteParameter
        transactions.append(own)
        for extra in self.presetAdapters():
            extra_owner = self._joinOwner(prefix, extra.name)
            # An adapter's records carry owners equal to or nested under its name;
            # hand them back relative to the adapter.
            extra_records = [
                {**row, "owner": relative_owner(row["owner"], extra_owner, extra.name)}
                for row in records if owner_matches(row["owner"], extra_owner)
            ]
            if extra_records:
                transaction = extra.transaction(owner, extra_records, source_path=source)
                # Parameter writes of a target adapter reach the owner's write hook too.
                if isinstance(transaction, ParameterTransaction) and transaction.write_hook is None:
                    transaction.write_hook = self.presetWriteParameter
                transactions.append(transaction)
        expected = {
            row["child_key"].rsplit("/", 1)[-1]: row["kind"]
            for row in children_rows if row["parent_key"] == parent_key
        }
        actual = {key: self._presetChildExtension(key, comp)._presetKind()
                  for key, comp in self.presetChildren().items()}
        if expected != actual:
            self.onPresetChildrenMismatch(dict(expected), dict(actual))
            actual = {key: self._presetChildExtension(key, comp)._presetKind()
                      for key, comp in self.presetChildren().items()}
            if expected != actual:
                raise PresetError(
                    f"{owner.path}: child structure differs from the preset "
                    f"(expected {expected}, found {actual})"
                )
        for key, comp in self.presetChildren().items():
            child = self._presetChildExtension(key, comp)
            child_key = f"{parent_key}/{key}" if parent_key else key
            child_prefix = self._joinOwner(prefix, f"{self.CHILD_PREFIX}/{key}")
            transactions.extend(
                child._presetTransactions(records, children_rows, selection, child_prefix, child_key)
            )
        return transactions

    def _presetApplyChildIdentities(self, library: PresetLibrary, children_rows: list[dict[str, str]],
                                    parent_key: str, out: list[tuple["PresetMixin", str, int]]) -> None:
        """Collect each child's recorded identity (written together by the caller)."""
        for key, comp in self.presetChildren().items():
            child = self._presetChildExtension(key, comp)
            child_key = f"{parent_key}/{key}" if parent_key else key
            row = next((r for r in children_rows if r["child_key"] == child_key), None)
            child_id = row["child_preset_id"] if row is not None else ""
            revision = 0
            if child_id:
                try:
                    revision = library.get(child_id)["revision"]
                except ValidationError:
                    child_id = ""
            if child._preset_library_path == self._preset_library_path:
                out.append((child, child_id, revision))
            child._presetApplyChildIdentities(library, children_rows, child_key, out)

    def _presetCommand(self, action: str, *, name: str | None = None,
                       preset_id: str | None = None) -> dict[str, Any]:
        if self._preset_busy:
            return {"success": False, "error": "Preset owner is busy"}
        self._preset_busy = True
        begun: list[PresetTransaction] = []
        try:
            library = self._presetRequireLibrary()
            if library.refresh_if_changed():
                self._presetRenderMenu()
            kind = self._presetKind()
            if action == "recall":
                chosen = preset_id or str(self.ownerComp.par.Preset.eval()).strip()
                if not chosen:
                    raise PresetError("Choose a preset before recalling")
                chosen = self._presetSelectedId(chosen)
                saved = library.get(chosen)
                if saved["kind"] != kind:
                    raise PresetError(f"Preset {saved['name']} is a {saved['kind']} preset, not {kind}")
                pending = {"phase": "prepare", "preset_id": chosen, "revision": saved["revision"],
                           "name": saved["name"], "records": saved["records"],
                           "selection": saved["selection"], "children": saved["children"],
                           "transactions": [], "begun": begun, "frames": 0}
                # Prepare may restructure owners; the completing full compare refills.
                self._presetInvalidateCapture()
                return self._presetAdvanceRecall(pending)
            records, selection, children = self._presetSnapshot("", "")
            if action == "save_as":
                chosen_name = name if name is not None else str(self.ownerComp.par.Presetname.eval())
                new_id = library.save_as(chosen_name, kind, records, selection, children=children)
                revision = library.get(new_id)["revision"]
            elif action == "save":
                new_id, expected = self.PresetIdentity
                if not new_id:
                    raise PresetError("No current preset for this COMP; use Save As")
                revision = library.save(new_id, expected, records, selection, children=children)
            else:
                raise PresetError(f"Unknown preset action {action!r}")
            self._setPresetIdentity(new_id, revision)
            self._presetRenderMenu()
            self._presetSelectIdentity(new_id)
            hook = getattr(self, "onPresetSaved", None)
            if hook is not None:
                hook(new_id, revision)
            result = {"success": True, "action": action, "preset_id": new_id, "revision": revision}
        except Exception as exc:
            error = self._presetFailure(begun, exc)
            published = bool(getattr(exc, "published", False))
            if published:
                try:
                    library = self._presetRequireLibrary()
                    library.load()
                    self._presetRenderMenu()
                except Exception:
                    pass
            self._presetStatus(f"{'Bundle published; ' if published else ''}{action} failed: {error}")
            return {"success": False, "action": action, "published": published, "error": error}
        finally:
            if self._preset_pending_recall is None:
                self._preset_busy = False
        self.RefreshPresetStatus(check_disk=False)
        return result

    def _presetAdvanceRecall(self, pending: dict[str, Any]) -> dict[str, Any]:
        """Run the recall's current phase: prepare, then build/preflight/begin and settle."""
        if pending["phase"] == "prepare":
            waiting: list[str] = []
            self._presetPrepareTree(pending, "", "", waiting)
            if waiting:
                pending["frames"] += 1
                if pending["frames"] > self.RECALL_PREPARE_FRAMES:
                    raise PresetError(f"{waiting[0]} did not finish preparing")
                self._preset_pending_recall = pending
                self._presetStatus(f"Preparing {pending['name']}\u2026")
                self._presetQueue("_presetContinueRecall")
                return {"success": True, "action": "recall", "pending": True, "phase": "prepare",
                        "preset_id": pending["preset_id"], "revision": pending["revision"]}
            pending["phase"] = "settle"
            pending["frames"] = 0
            transactions = self._presetTransactions(
                pending["records"], pending["children"], pending["selection"], "", "",
            )
            for transaction in transactions:
                transaction.preflight()
            for transaction in transactions:
                # Listed before begin(): a begin() that raises after writing
                # part of its state is rolled back with the others.
                pending["begun"].append(transaction)
                transaction.begin()
            pending["transactions"] = transactions
        return self._presetSettleRecall(pending)

    def _presetSettleRecall(self, pending: dict[str, Any]) -> dict[str, Any]:
        transactions: list[PresetTransaction] = pending["transactions"]
        if not all(transaction.ready() for transaction in transactions):
            pending["frames"] += 1
            if pending["frames"] > self.RECALL_SETTLE_FRAMES:
                raise PresetError("Recall did not settle in time")
            self._preset_pending_recall = pending
            self._presetQueue("_presetContinueRecall")
            return {"success": True, "action": "recall", "pending": True,
                    "preset_id": pending["preset_id"], "revision": pending["revision"]}
        for transaction in transactions:
            transaction.verify()
        for transaction in transactions:
            transaction.commit()
        library = self._presetRequireLibrary()
        identities: list[tuple[PresetMixin, str, int]] = [(self, pending["preset_id"], pending["revision"])]
        self._presetApplyChildIdentities(library, pending["children"], "", identities)
        self._writePresetIdentities(identities)
        snapshots: dict[Any, Any] = {}
        for child, child_id, _revision in identities:
            # One freshness check per distinct path; every owner adopts it.
            path = child._preset_library_path
            if path not in snapshots:
                snapshots[path] = child._presetRequireLibrary()._capture_snapshot()
            child._presetSelectIdentity(child_id, snapshots[path])
        self._preset_pending_recall = None
        warnings: list[str] = []
        for transaction in transactions:
            try:
                transaction.release()
            except Exception as exc:
                warnings.append(str(exc))
        result: dict[str, Any] = {"success": True, "action": "recall", "pending": False,
                                  "preset_id": pending["preset_id"], "revision": pending["revision"]}
        if warnings:
            result["warning"] = "; ".join(warnings)
        hook = getattr(self, "onPresetRecalled", None)
        if hook is not None:
            hook(pending["preset_id"])
        self._preset_busy = False
        self.RefreshPresetStatus(check_disk=False)
        if warnings:
            self._presetStatus(f"Recalled {pending['name']}; cleanup warnings: {result['warning']}")
        return result

    def _presetContinueRecall(self) -> dict[str, Any] | None:
        if not self._presetIsCurrent():
            return None
        pending = self._preset_pending_recall
        if pending is None:
            return None
        try:
            return self._presetAdvanceRecall(pending)
        except Exception as exc:
            self._preset_pending_recall = None
            error = self._presetFailure(pending["begun"], exc)
            self._preset_busy = False
            self._presetStatus(f"recall failed: {error}")
            return {"success": False, "action": "recall", "error": error}

    def _presetFailure(self, transactions: list[PresetTransaction], cause: Exception) -> str:
        # Some applications override _presetRollback for structural cleanup
        # and intentionally return None even when the base rollback failed.
        failures: list[str] = []
        self._preset_rollback_failures = failures
        try:
            self._presetRollback(transactions)
        except Exception as exc:
            failures.append(str(exc))
        finally:
            self._preset_rollback_failures = None
        if failures:
            return f"{cause}; rollback failed: " + "; ".join(failures)
        return str(cause)

    def _presetRollback(self, transactions: list[PresetTransaction]) -> None:
        failures = getattr(self, "_preset_rollback_failures", None)
        reporting_directly = failures is None
        if reporting_directly:
            failures = []
        with _parameter_rollback_scope():
            for transaction in reversed(transactions):
                try:
                    transaction.rollback()
                except Exception as exc:
                    failures.append(str(exc))
        if reporting_directly and failures:
            self._presetStatus("recall rollback failed: " + "; ".join(failures))


__all__ = ["PresetMixin"]
