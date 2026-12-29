"""Task 0056: incremental "modified" tracking (one edit compares one record).

After an owner's first full compare, a value change on a captured parameter
captures that one record and compares it with the saved-record index; it never
runs ``presetParameters()``, ``_presetSnapshot``, ``PresetLibrary.get`` /
``is_modified`` / ``modified_keys`` or ``refresh_if_changed``. A child's edit
reaches its parent through the registration ``_presetChildExtension`` makes,
and an edit through a deduplicated bind facade is attributed to the child's
record key. Structural events (``HandleCustomParsChanged``, a deleted Par,
``_presetNoteChange(None)``, commands, the Refresh pulse) still run the full
compare.

The mock ``run()`` is a no-op, so deferred refreshes are driven explicitly
(``settle``); ``patch("td_tools.presets.mixin.run")`` observes what is
scheduled.
"""

from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from td_tools import BaseEXT, ParTemplate, PresetMixin, SeqTemplate
from td_tools.presets import PresetLibrary
from td_tools.presets import library as library_module
from td_tools.presets import mixin as mixin_module
from td_tools.presets.library import CHILDREN_KEY, SELECTION_KEY, snapshot_differences
from td_tools.td_mock import COMP, ParMode, tdError


DEFERRED_REFRESH = "args[0]._presetDeferredRefresh()"


class OwnerEXT(PresetMixin, BaseEXT):
    """Generic owner: kind, children and the captured set are set per test."""

    presetKind = "unit"

    def __init__(self, owner: COMP, library: Path, *, kind: str | None = None,
                 children: dict[str, COMP] | None = None, exclude: set[str] | None = None) -> None:
        if kind is not None:
            self.presetKind = kind
        self.children = dict(children or {})
        self.exclude = set(exclude or ())
        BaseEXT.__init__(self, owner, par_callback_on=False, defer_ready=False)
        PresetMixin.__init__(self, owner, library_file=str(library))

    def presetChildren(self) -> dict[str, COMP]:
        return dict(self.children)

    def presetParameters(self):
        return [par for par in super().presetParameters() if par.name not in self.exclude]

    def _should_include_callback(self, par) -> bool:
        # Volumes' owners skip deleted Pars in BaseEXT's dispatch (task 0055).
        if isinstance(par, DeletedPar):
            return False
        return super()._should_include_callback(par)


class DeletedPar:
    """A native Par whose parameter was destroyed: every attribute read raises."""

    def __getattr__(self, name: str):
        raise tdError("Invalid Par object.")


class BrokenMaster:
    """A bind master whose value cannot be read (a broken bind)."""

    name = "Gone"
    owner = None

    def eval(self):
        raise RuntimeError("master is gone")


def add_pars(comp: COMP, names: list[str], *, page: str = "S") -> None:
    page_obj = comp.appendCustomPage(page)
    for name in names:
        style = "Str" if name in {"Label", "Name"} else "Float"
        default = "" if style == "Str" else 0.5
        ParTemplate(name, par_type=style, default=default, help="x").createPar(page_obj)


def bind(facade, master, text: str) -> None:
    facade.mode = ParMode.BIND
    facade.bindExpr = text
    facade.bindMaster = master


class Counters:
    """Counting overrides for everything the incremental path must not call."""

    def __init__(self) -> None:
        self.calls: dict[str, int] = {}

    def _wrap(self, target, name: str, label: str):
        original = getattr(target, name)
        counts = self.calls

        def wrapper(*args, **kwargs):
            counts[label] = counts.get(label, 0) + 1
            return original(*args, **kwargs)

        return patch.object(target, name, wrapper)

    def __enter__(self) -> "Counters":
        self.stack = ExitStack()
        for target, name, label in (
            (OwnerEXT, "presetParameters", "presetParameters"),
            (PresetMixin, "_presetSnapshot", "_presetSnapshot"),
            (PresetLibrary, "get", "library.get"),
            (PresetLibrary, "is_modified", "library.is_modified"),
            (PresetLibrary, "modified_keys", "library.modified_keys"),
            (PresetLibrary, "refresh_if_changed", "library.refresh_if_changed"),
            (mixin_module, "snapshot_differences", "snapshot_differences"),
        ):
            if hasattr(target, name):  # absent on 0.6.3, so the counts decide there too
                self.stack.enter_context(self._wrap(target, name, label))
        return self

    def __exit__(self, *exc) -> None:
        self.stack.close()


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        folder = patch("td_tools.td_mock.project.folder", self.temp.name, create=True)
        folder.start()
        self.addCleanup(folder.stop)
        self.library = Path(self.temp.name) / "lib.json"
        self.root = COMP("project1")

    def comp(self, name: str, parent: COMP | None = None) -> COMP:
        return (parent or self.root).create("baseCOMP", name)

    # -- fixtures --------------------------------------------------------------

    def drum(self, name: str = "kick", **options) -> tuple[COMP, OwnerEXT]:
        comp = self.comp(name)
        add_pars(comp, ["Gain", "Tx", "Label"])
        return comp, OwnerEXT(comp, self.library, kind="drum", **options)

    def kit(self, drums: int = 1, *, anim: bool = False):
        """A kit whose ``<Key>gain`` facades bind onto its drums' ``Gain``.

        With ``anim`` every drum owns an ``anim`` child (``Tx``, ``Ty``) and
        the drum's ``Tx`` is a facade onto ``anim.Tx``; the kit's ``Kicktx``
        facade then binds onto the first drum's ``Tx`` (a two-hop chain).
        """
        kit = self.comp("kit")
        keys = ["kick"] + [f"d{index}" for index in range(2, drums + 1)]
        add_pars(kit, [key.capitalize() + "gain" for key in keys] + ["Spread"] + (["Kicktx"] if anim else []))
        drums_by_key: dict[str, COMP] = {}
        exts: dict[str, OwnerEXT] = {}
        for key in keys:
            drum = self.comp(key, kit)
            add_pars(drum, ["Gain", "Tx", "Label"])
            children = {}
            if anim:
                anim_comp = self.comp("anim", drum)
                add_pars(anim_comp, ["Tx", "Ty"])
                bind(drum.par.Tx, anim_comp.par.Tx, "op('anim').par.Tx")
                exts[f"{key}/anim"] = OwnerEXT(anim_comp, self.library, kind="anim")
                children = {"anim": anim_comp}
            bind(kit.par[key.capitalize() + "gain"], drum.par.Gain, f"op('{key}').par.Gain")
            exts[key] = OwnerEXT(drum, self.library, kind="drum", children=children)
            drums_by_key[key] = drum
        if anim:
            bind(kit.par.Kicktx, drums_by_key["kick"].par.Tx, "op('kick').par.Tx")
        exts["kit"] = OwnerEXT(kit, self.library, kind="kit", children=drums_by_key)
        return kit, drums_by_key, exts

    def save_all(self, exts: dict[str, OwnerEXT]) -> dict[str, str]:
        ids = {}
        for key, ext in exts.items():
            result = ext.SavePresetAs(key.replace("/", " "))
            self.assertTrue(result["success"], result)
            ids[key] = result["preset_id"]
        return ids

    # -- driving ---------------------------------------------------------------

    def edit(self, ext: PresetMixin, par, value) -> None:
        prev = par.val
        par.val = value
        ext.HandleParValueChange(par, prev)

    def settle(self, *exts: PresetMixin) -> None:
        for ext in exts:
            ext._presetDeferredRefresh()

    def assertClean(self, comp: COMP, ext: PresetMixin, name: str) -> None:
        self.assertFalse(comp.par.Presetmodified.eval(), comp.path)
        self.assertEqual(comp.par.Presetcurrent.eval(), name)
        self.assertTrue(comp.par.Presetstatus.eval().startswith("Matches saved preset"),
                        comp.par.Presetstatus.eval())
        self.assertEqual(ext._preset_dirty, set())

    def assertModified(self, comp: COMP, ext: PresetMixin, name: str, keys: set | None = None) -> None:
        self.assertTrue(comp.par.Presetmodified.eval(), comp.path)
        self.assertEqual(comp.par.Presetcurrent.eval(), name + "*")
        self.assertTrue(comp.par.Presetstatus.eval().startswith("Modified"), comp.par.Presetstatus.eval())
        if keys is not None:
            self.assertEqual(ext._preset_dirty, keys)


class SingleOwnerTests(Case):
    def test_one_change_marks_modified_and_revert_clears(self) -> None:
        comp, ext = self.drum()
        ext.SavePresetAs("Soft")
        with Counters() as counters:
            self.edit(ext, comp.par.Gain, 0.9)
            self.settle(ext)
            self.assertModified(comp, ext, "Soft", {(".", "Gain")})
            self.edit(ext, comp.par.Gain, 0.5)
            self.settle(ext)
            self.assertClean(comp, ext, "Soft")
        self.assertEqual(counters.calls, {})

    def test_two_notes_in_one_frame_compare_both_records(self) -> None:
        comp, ext = self.drum()
        ext.SavePresetAs("Soft")
        with patch("td_tools.presets.mixin.run") as run:
            self.edit(ext, comp.par.Gain, 0.9)
            self.edit(ext, comp.par.Label, "x")
        self.assertEqual([call.args[0] for call in run.call_args_list], [DEFERRED_REFRESH])
        self.settle(ext)
        self.assertModified(comp, ext, "Soft", {(".", "Gain"), (".", "Label")})
        self.edit(ext, comp.par.Gain, 0.5)
        self.settle(ext)
        self.assertModified(comp, ext, "Soft", {(".", "Label")})

    def test_status_suffixes_follow_the_incremental_path(self) -> None:
        comp, ext = self.drum()
        preset_id = ext.SavePresetAs("Soft")["preset_id"]
        other = PresetLibrary(self.library)
        saved = other.get(preset_id)
        other.save(preset_id, 1, saved["records"], saved["selection"])
        ext.RefreshPresetStatus(check_disk=True)
        suffix = "; saved revision changed, Recall or Save As before Save"
        self.assertEqual(comp.par.Presetstatus.eval(), "Matches saved preset" + suffix)
        with Counters() as counters:
            self.edit(ext, comp.par.Gain, 0.9)
            self.settle(ext)
            self.assertEqual(comp.par.Presetstatus.eval(), "Modified" + suffix)
            self.assertEqual(comp.par.Presetcurrent.eval(), "Soft*")
            self.edit(ext, comp.par.Gain, 0.5)
            self.settle(ext)
            self.assertEqual(comp.par.Presetstatus.eval(), "Matches saved preset" + suffix)
        self.assertEqual(counters.calls, {})

    def test_owner_without_a_preset_keeps_its_text_and_forwards(self) -> None:
        comp, ext = self.drum()
        ext.RefreshPresetStatus()
        text = comp.par.Presetstatus.eval()
        self.assertTrue(text.startswith("Ready: 3 authored parameters"), text)
        with Counters() as counters:
            self.edit(ext, comp.par.Gain, 0.9)
            self.settle(ext)
        self.assertEqual(counters.calls, {})
        self.assertEqual(comp.par.Presetstatus.eval(), text)
        self.assertFalse(comp.par.Presetmodified.eval())
        self.assertEqual(ext._preset_dirty, set())

    def test_scalar_types_stay_distinct(self) -> None:
        comp, ext = self.drum()
        comp.par.Gain.val = 1.0
        preset_id = ext.SavePresetAs("One")["preset_id"]
        library = ext.PresetLibrary
        for value, expect in ((1, True), (True, True), (1.0, False), (1, True), (1.0, False)):
            with self.subTest(value=repr(value)):
                with Counters() as counters:
                    self.edit(ext, comp.par.Gain, value)
                    self.settle(ext)
                self.assertEqual(counters.calls, {})
                self.assertEqual(bool(comp.par.Presetmodified.eval()), expect)
                snapshot = ext.CapturePreset()
                self.assertEqual(library.is_modified(preset_id, snapshot["records"], snapshot["selection"],
                                                     children=snapshot["children"]), expect)
                self.assertEqual(library.modified_keys(preset_id, snapshot["records"], snapshot["selection"],
                                                       children=snapshot["children"]),
                                 {(".", "Gain")} if expect else set())

    def test_capture_error_keeps_key_dirty_and_reports(self) -> None:
        comp, ext = self.drum()
        ext.SavePresetAs("Soft")
        comp.par.Gain.mode = ParMode.BIND
        comp.par.Gain.bindMaster = BrokenMaster()
        with Counters() as counters:
            self.edit(ext, comp.par.Label, "x")  # a note; Gain's bind breaks in the same frame
            ext.HandleParValueChange(comp.par.Gain, 0.5)
            self.settle(ext)
        self.assertEqual(counters.calls, {})
        self.assertEqual(ext._preset_dirty, {(".", "Gain"), (".", "Label")})
        self.assertTrue(comp.par.Presetmodified.eval())
        self.assertEqual(comp.par.Presetcurrent.eval(), "Soft*")
        self.assertIn("master is gone", comp.par.Presetstatus.eval())
        self.assertFalse(ext._preset_full_pending)

    def test_sequence_block_change_captures_the_count_record_too(self) -> None:
        comp = self.comp("seq")
        page = comp.appendCustomPage("Seq")
        SeqTemplate("Block", [ParTemplate("Amount", par_type="Float", default=0.0, help="x")],
                    help="Blocks.", numBlocks=1).createPar(page)
        ext = OwnerEXT(comp, self.library)
        ext.SavePresetAs("Seq")
        self.assertIn("Block0amount", ext._preset_capture_names)
        self.assertEqual(ext._presetCaptureRecord("Block0amount")[0]["parameter"], "Block")
        self.assertEqual([r["parameter"] for r in ext._presetCaptureRecord("Block0amount")],
                         ["Block", "Block0amount"])
        with Counters() as counters:
            self.edit(ext, comp.par.Block0amount, 0.7)
            self.settle(ext)
        self.assertEqual(counters.calls, {})
        self.assertEqual(ext._preset_dirty, {(".", "Block0amount")})
        # A resize under SuspendCallbacks reaches the full compare through HandleCustomParsChanged.
        with patch("td_tools.presets.mixin.run") as run:
            with ext.SuspendCallbacks():
                comp.seq.Block.numBlocks = 2
        self.assertEqual([call.args[0] for call in run.call_args_list], [DEFERRED_REFRESH])
        self.assertTrue(ext._preset_full_pending)
        self.assertIsNone(ext._preset_capture_names)
        with Counters() as counters:
            self.settle(ext)
        self.assertEqual(counters.calls["_presetSnapshot"], 1)
        self.assertIn((".", "Block"), ext._preset_dirty)
        self.assertIn((".", "Block1amount"), ext._preset_dirty)


class NoteChangeGuardTests(Case):
    def test_excluded_and_presets_page_parameters_schedule_nothing(self) -> None:
        comp, ext = self.drum(exclude={"Label"})
        ext.SavePresetAs("Soft")
        self.assertEqual(ext._preset_capture_names, {"Gain", "Tx"})
        with patch("td_tools.presets.mixin.run") as run, Counters() as counters:
            self.edit(ext, comp.par.Label, "typed")
            self.edit(ext, comp.par.Presetname, "n")
            self.settle(ext)
        self.assertEqual(run.call_args_list, [])
        self.assertEqual(counters.calls, {})
        self.assertFalse(ext._preset_refresh_pending)
        self.assertFalse(comp.par.Presetmodified.eval())
        self.assertEqual(ext._preset_dirty, set())

    def test_deleted_par_requests_one_full_compare(self) -> None:
        comp, ext = self.drum()
        ext.SavePresetAs("Soft")
        comp.par.Gain.val = 0.9
        with patch("td_tools.presets.mixin.run") as run:
            ext.HandleParValuesChanged([(DeletedPar(), None), (comp.par.Gain, 0.5)])
        self.assertEqual([call.args[0] for call in run.call_args_list], [DEFERRED_REFRESH])
        self.assertTrue(ext._preset_full_pending)
        with Counters() as counters:
            self.settle(ext)
        self.assertEqual(counters.calls["_presetSnapshot"], 1)
        self.assertFalse(ext._preset_full_pending)
        self.assertModified(comp, ext, "Soft", {(".", "Gain")})

    def test_note_change_before_init_returns(self) -> None:
        comp = self.comp("early")
        add_pars(comp, ["Gain"])
        ext = OwnerEXT.__new__(OwnerEXT)
        PresetMixin._presetNoteChange(ext, comp.par.Gain)
        PresetMixin._presetNoteChange(ext, None)
        PresetMixin._presetNoteChange(ext, DeletedPar())
        # Volumes' window: _preset_busy exists (set first in __init__) but the tracking state does not.
        ext._preset_busy = False
        with patch("td_tools.presets.mixin.run") as run:
            PresetMixin._presetNoteChange(ext, comp.par.Gain)
        self.assertEqual(run.call_args_list, [])
        self.assertFalse(hasattr(ext, "_preset_refresh_pending"))

    def test_note_change_none_requests_full_compare(self) -> None:
        comp, ext = self.drum()
        ext.SavePresetAs("Soft")
        with patch("td_tools.presets.mixin.run") as run:
            ext._presetNoteChange(None)
            ext._presetNoteChange(None)
        self.assertEqual([call.args[0] for call in run.call_args_list], [DEFERRED_REFRESH])
        self.assertTrue(ext._preset_full_pending)
        with Counters() as counters:
            self.settle(ext)
        self.assertEqual(counters.calls["_presetSnapshot"], 1)
        self.assertFalse(ext._preset_full_pending)

    def test_note_while_busy_waits_for_the_command(self) -> None:
        comp, ext = self.drum()
        ext.SavePresetAs("Soft")
        ext._preset_busy = True
        with patch("td_tools.presets.mixin.run") as run:
            ext._presetNoteChange(comp.par.Gain)
            ext._presetNoteChange(None)
        self.assertEqual(run.call_args_list, [])
        self.assertTrue(ext._preset_full_pending)
        ext._preset_busy = False
        ext.RefreshPresetStatus(check_disk=False)
        self.assertFalse(ext._preset_full_pending)

    def test_parameter_appended_after_snapshot_waits_for_custom_pars_changed(self) -> None:
        comp, ext = self.drum()
        ext.SavePresetAs("Soft")
        page = next(p for p in comp.customPages if p.name == "S")
        ParTemplate("Extra", par_type="Float", default=0.0, help="x").createPar(page)
        with patch("td_tools.presets.mixin.run") as run, Counters() as counters:
            self.edit(ext, comp.par.Extra, 2.0)
            self.settle(ext)
        self.assertEqual(run.call_args_list, [])
        self.assertEqual(counters.calls, {})
        self.assertFalse(comp.par.Presetmodified.eval())
        with patch("td_tools.presets.mixin.run") as run:
            ext.HandleCustomParsChanged()
        self.assertEqual([call.args[0] for call in run.call_args_list], [DEFERRED_REFRESH])
        self.assertIsNone(ext._preset_capture_names)
        with Counters() as counters:
            self.settle(ext)
        self.assertEqual(counters.calls["_presetSnapshot"], 1)
        # The record is new and the authored parameter list changed with it.
        self.assertModified(comp, ext, "Soft", {(".", "Extra"), SELECTION_KEY})
        self.assertIn("Extra", ext._preset_capture_names)


class ChildNotificationTests(Case):
    def test_twelve_drum_kit_edit_never_snapshots(self) -> None:
        kit, drums, exts = self.kit(12)
        ids = self.save_all(exts)
        kit_ext = exts["kit"]
        self.assertEqual(len(kit_ext._preset_saved_index), 12 * 3 + 1)
        self.assertEqual(kit_ext._preset_capture_names, {"Spread"})
        self.assertEqual(kit_ext._preset_facade_targets["D7gain"], ("child/d7", "Gain"))
        self.assertNotIn((".", "D7gain"), kit_ext._preset_saved_index)
        self.assertEqual(exts["d7"]._preset_parent, (kit, "d7"))
        drum, drum_ext = drums["d7"], exts["d7"]
        with Counters() as counters:
            # Direct edit on the drum: the drum compares one record and tells the kit.
            self.edit(drum_ext, drum.par.Gain, 0.9)
            self.settle(drum_ext, kit_ext)
            self.assertModified(drum, drum_ext, "d7", {(".", "Gain")})
            self.assertModified(kit, kit_ext, "kit", {("child/d7", "Gain")})
            self.assertEqual(kit.par.Presetstatus.eval(), "Modified; 12 bound facades deduplicated")
            self.edit(drum_ext, drum.par.Gain, 0.5)
            self.settle(drum_ext, kit_ext)
            self.assertClean(drum, drum_ext, "d7")
            self.assertClean(kit, kit_ext, "kit")
            # Edit through the kit facade: both callbacks fire; the key lands once.
            prev = kit.par.D7gain.eval()
            kit.par.D7gain.val = 0.8
            self.assertEqual(drum.par.Gain.val, 0.8)
            kit_ext.HandleParValueChange(kit.par.D7gain, prev)
            drum_ext.HandleParValueChange(drum.par.Gain, prev)
            self.assertEqual(kit_ext._preset_notes, {("facade", "D7gain")})
            self.settle(kit_ext, drum_ext, kit_ext)
            self.assertModified(kit, kit_ext, "kit", {("child/d7", "Gain")})
            self.assertModified(drum, drum_ext, "d7", {(".", "Gain")})
            kit.par.D7gain.val = 0.5
            kit_ext.HandleParValueChange(kit.par.D7gain, 0.8)
            drum_ext.HandleParValueChange(drum.par.Gain, 0.8)
            self.settle(kit_ext, drum_ext)
            self.assertClean(kit, kit_ext, "kit")
            self.assertClean(drum, drum_ext, "d7")
        self.assertEqual(counters.calls, {})
        self.assertEqual(ids["kit"], kit_ext.PresetIdentity[0])

    def test_two_level_chain_marks_and_clears_all_three(self) -> None:
        kit, drums, exts = self.kit(1, anim=True)
        self.save_all(exts)
        kit_ext, drum_ext, anim_ext = exts["kit"], exts["kick"], exts["kick/anim"]
        drum, anim = drums["kick"], drum_ext.children["anim"]
        self.assertEqual(kit_ext._preset_facade_targets, {"Kickgain": ("child/kick", "Gain"),
                                                          "Kicktx": ("child/kick/child/anim", "Tx")})
        self.assertEqual(drum_ext._preset_facade_targets, {"Tx": ("child/anim", "Tx")})
        self.assertEqual(anim_ext._preset_parent, (drum, "anim"))
        with Counters() as counters:
            self.edit(anim_ext, anim.par.Ty, 2.0)
            self.settle(anim_ext)
            self.assertModified(anim, anim_ext, "kick anim", {(".", "Ty")})
            self.assertModified(drum, drum_ext, "kick", {("child/anim", "Ty")})
            self.assertModified(kit, kit_ext, "kit", {("child/kick/child/anim", "Ty")})
            self.edit(anim_ext, anim.par.Ty, 0.5)
            self.settle(anim_ext)
            for comp, ext, name in ((anim, anim_ext, "kick anim"), (drum, drum_ext, "kick"), (kit, kit_ext, "kit")):
                self.assertClean(comp, ext, name)
            # Through the kit's two-hop facade: kit, drum (its own facade) and anim callbacks fire.
            kit.par.Kicktx.val = 3.0
            self.assertEqual(anim.par.Tx.val, 3.0)
            kit_ext.HandleParValueChange(kit.par.Kicktx, 0.5)
            drum_ext.HandleParValueChange(drum.par.Tx, 0.5)
            anim_ext.HandleParValueChange(anim.par.Tx, 0.5)
            self.settle(kit_ext, drum_ext, anim_ext)
            self.assertEqual(kit_ext._preset_dirty, {("child/kick/child/anim", "Tx")})
            self.assertEqual(drum_ext._preset_dirty, {("child/anim", "Tx")})
            self.assertEqual(anim_ext._preset_dirty, {(".", "Tx")})
        self.assertEqual(counters.calls, {})

    def test_child_full_compare_reports_a_missing_record_to_the_parent(self) -> None:
        kit, drums, exts = self.kit(1)
        self.save_all(exts)
        kit_ext, drum_ext, drum = exts["kit"], exts["kick"], drums["kick"]
        drum_ext.exclude = {"Label"}
        drum_ext.HandleCustomParsChanged()
        with Counters() as counters:
            self.settle(drum_ext)
        self.assertEqual(counters.calls.get("_presetSnapshot"), 1)
        self.assertModified(drum, drum_ext, "kick", {("", "selection"), (".", "Label")})
        self.assertModified(kit, kit_ext, "kit", {("child/kick", "Label")})
        drum_ext.exclude = set()
        drum_ext.HandleCustomParsChanged()
        self.settle(drum_ext)
        self.assertClean(kit, kit_ext, "kit")
        self.assertClean(drum, drum_ext, "kick")

    def test_reinitialized_child_adopts_its_parent_from_the_cache(self) -> None:
        kit, drums, exts = self.kit(1)
        self.save_all(exts)
        kit_ext, drum = exts["kit"], drums["kick"]
        again = OwnerEXT(drum, self.library, kind="drum")
        self.assertIsNone(again._preset_parent)
        with patch.object(OwnerEXT, "presetChildren", side_effect=AssertionError("hook called")):
            again._presetAdoptParent()
        self.assertEqual(again._preset_parent, (kit, "kick"))
        again._preset_parent = None
        again._preset_parent_searched = False
        again.RefreshPresetStatus()
        self.assertEqual(again._preset_parent, (kit, "kick"))
        with Counters() as counters:
            self.edit(again, drum.par.Gain, 0.9)
            self.settle(again)
        self.assertEqual(counters.calls, {})
        self.assertModified(kit, kit_ext, "kit", {("child/kick", "Gain")})

    def test_stale_registration_is_dropped_without_error(self) -> None:
        kit, drums, exts = self.kit(1)
        self.save_all(exts)
        drum_ext, drum = exts["kick"], drums["kick"]
        other = self.comp("other")
        drum_ext._preset_parent = (other, "kick")
        self.edit(drum_ext, drum.par.Gain, 0.9)
        self.settle(drum_ext)
        self.assertIsNone(drum_ext._preset_parent)
        self.assertFalse(kit.par.Presetmodified.eval())
        drum_ext._preset_parent = (kit, "snare")
        self.edit(drum_ext, drum.par.Gain, 0.8)
        self.settle(drum_ext)
        self.assertIsNone(drum_ext._preset_parent)
        # The kit's next snapshot registers the drum again.
        exts["kit"].RefreshPresetStatus()
        self.assertEqual(drum_ext._preset_parent, (kit, "kick"))

    def test_busy_parent_ignores_child_notifications(self) -> None:
        kit, drums, exts = self.kit(1)
        self.save_all(exts)
        kit_ext, drum_ext, drum = exts["kit"], exts["kick"], drums["kick"]
        kit_ext._preset_busy = True
        self.edit(drum_ext, drum.par.Gain, 0.9)
        self.settle(drum_ext)
        self.assertEqual(kit_ext._preset_dirty, set())
        self.assertFalse(kit.par.Presetmodified.eval())
        kit_ext._preset_busy = False
        kit_ext.RefreshPresetStatus(check_disk=False)
        self.assertModified(kit, kit_ext, "kit", {("child/kick", "Gain")})


class CommandTests(Case):
    def test_save_save_as_and_recall_rebuild_and_empty_the_dirty_set(self) -> None:
        kit, drums, exts = self.kit(2)
        ids = self.save_all(exts)
        kit_ext, drum_ext, drum = exts["kit"], exts["d2"], drums["d2"]
        self.edit(drum_ext, drum.par.Gain, 0.9)
        self.settle(drum_ext)
        self.assertModified(kit, kit_ext, "kit", {("child/d2", "Gain")})
        # Pending (unsettled) notes do not survive a command.
        self.edit(kit_ext, kit.par.Spread, 2.0)
        self.assertEqual(kit_ext._preset_notes, {("own", "Spread")})
        self.assertTrue(kit_ext.SavePreset()["success"])
        self.assertEqual(kit_ext._preset_notes, set())
        self.assertClean(kit, kit_ext, "kit")
        self.assertEqual(kit_ext._preset_saved_meta, (ids["kit"], 2, "kit"))
        self.settle(kit_ext)
        self.assertClean(kit, kit_ext, "kit")
        # Save As moves the identity; the dirty set is rebuilt against the new preset.
        self.edit(kit_ext, kit.par.Spread, 3.0)
        self.settle(kit_ext)
        self.assertModified(kit, kit_ext, "kit", {(".", "Spread")})
        new_id = kit_ext.SavePresetAs("Louder")["preset_id"]
        self.assertClean(kit, kit_ext, "Louder")
        self.assertEqual(kit_ext._preset_saved_meta, (new_id, 1, "Louder"))
        # Recall the first kit preset with edits pending on the kit and a drum.
        self.edit(kit_ext, kit.par.Spread, 4.0)
        self.edit(drum_ext, drum.par.Gain, 0.1)
        result = kit_ext.RecallPreset(ids["kit"])
        self.assertTrue(result["success"], result)
        self.assertClean(kit, kit_ext, "kit")
        self.assertEqual(kit.par.Spread.val, 2.0)
        self.assertEqual(drum.par.Gain.val, 0.9)
        self.assertEqual(kit_ext._preset_notes, set())
        # The kit's recall rewrote the drum's identity (its association at
        # kit save time): the drum's next deferred refresh is a full compare
        # against that identity, and the drum differs from its own preset.
        self.assertTrue(drum_ext._preset_full_pending)
        self.settle(drum_ext)
        self.assertEqual(drum_ext.PresetIdentity, (ids["d2"], 1))
        self.assertModified(drum, drum_ext, "d2", {(".", "Gain")})
        self.settle(kit_ext)
        self.assertClean(kit, kit_ext, "kit")

    def test_recall_invalidates_the_capturable_set_until_it_completes(self) -> None:
        comp, ext = self.drum()
        preset_id = ext.SavePresetAs("Soft")["preset_id"]
        seen = {}
        original = PresetMixin._presetAdvanceRecall

        def spy(self_, pending):
            seen["names"] = self_._preset_capture_names
            return original(self_, pending)

        with patch.object(PresetMixin, "_presetAdvanceRecall", spy):
            self.assertTrue(ext.RecallPreset(preset_id)["success"])
        self.assertIsNone(seen["names"])
        self.assertEqual(ext._preset_capture_names, {"Gain", "Tx", "Label"})
        self.assertClean(comp, ext, "Soft")

    def test_failed_full_compare_invalidates_the_capturable_set(self) -> None:
        comp, ext = self.drum()
        ext.SavePresetAs("Soft")
        with patch.object(OwnerEXT, "presetParameters", side_effect=RuntimeError("rebuilding")):
            result = ext.RefreshPresetStatus(check_disk=False)
        self.assertFalse(result["ready"])
        self.assertIsNone(ext._preset_capture_names)
        self.assertEqual(comp.par.Presetcurrent.eval(), "Soft*")
        with patch("td_tools.presets.mixin.run") as run:
            ext._presetNoteChange(comp.par.Gain)
        self.assertEqual([call.args[0] for call in run.call_args_list], [DEFERRED_REFRESH])
        self.assertTrue(ext._preset_full_pending)
        self.settle(ext)
        self.assertClean(comp, ext, "Soft")


class LibraryTests(Case):
    def test_modified_keys_agrees_with_is_modified(self) -> None:
        kit, drums, exts = self.kit(1)
        ids = self.save_all(exts)
        library = PresetLibrary(self.library)
        kit_ext = exts["kit"]
        snapshot = kit_ext.CapturePreset()
        args = (ids["kit"], snapshot["records"], snapshot["selection"])
        self.assertEqual(library.modified_keys(*args, children=snapshot["children"]), set())
        self.assertFalse(library.is_modified(*args, children=snapshot["children"]))
        records = [{**row, "constant": 0.9} if row["parameter"] == "Gain" else row for row in snapshot["records"]]
        self.assertEqual(library.modified_keys(ids["kit"], records, snapshot["selection"],
                                               children=snapshot["children"]), {("child/kick", "Gain")})
        self.assertTrue(library.is_modified(ids["kit"], records, snapshot["selection"],
                                            children=snapshot["children"]))
        selection = {**snapshot["selection"], "source_path": "/elsewhere", "child/kick.source_path": "/x"}
        self.assertEqual(library.modified_keys(ids["kit"], snapshot["records"], selection,
                                               children=snapshot["children"]), set())
        selection["parameters"] = "Spread Extra"
        self.assertEqual(library.modified_keys(ids["kit"], snapshot["records"], selection,
                                               children=snapshot["children"]), {SELECTION_KEY})
        children = [{**row, "child_preset_id": "other"} for row in snapshot["children"]]
        self.assertEqual(library.modified_keys(*args, children=children), set())
        children = [{**row, "kind": "anim"} for row in snapshot["children"]]
        self.assertEqual(library.modified_keys(*args, children=children), {CHILDREN_KEY})
        self.assertTrue(library.is_modified(*args, children=children))
        missing = [row for row in snapshot["records"] if row["parameter"] != "Label"]
        extra = snapshot["records"] + [{"owner": ".", "parameter": "New", "style": "Float", "mode": "CONSTANT",
                                        "constant": 1, "expression": "", "bind": ""}]
        self.assertEqual(library.modified_keys(ids["kit"], missing, snapshot["selection"],
                                               children=snapshot["children"]), {("child/kick", "Label")})
        self.assertEqual(library.modified_keys(ids["kit"], extra, snapshot["selection"],
                                               children=snapshot["children"]), {(".", "New")})
        # snapshot_differences is the same comparison against a snapshot already read.
        self.assertEqual(snapshot_differences(library.get(ids["kit"]), extra, snapshot["selection"],
                                              children=snapshot["children"]), {(".", "New")})

    def test_value_rounded_by_a_saved_project_is_not_modified(self) -> None:
        # TD writes custom parameter values to a .toe with six significant digits.
        for saved, reopened in ((1 / 3, 0.333333), (0.1 + 0.02, 0.12), (1234567.891, 1234570.0),
                                (-0.0123456789, -0.0123457), (-6.670617894304951, -6.6706199999999995)):
            with self.subTest(saved=saved):
                comp, ext = self.drum()
                comp.par.Gain.val = saved
                self.assertTrue(ext.SavePresetAs(f"P {saved}")["success"])
                comp.par.Gain.val = reopened
                ext.RefreshPresetStatus(check_disk=True)
                self.assertFalse(comp.par.Presetmodified.eval())
                comp.par.Gain.val = reopened + abs(reopened) * 1e-5
                ext.RefreshPresetStatus(check_disk=True)
                self.assertTrue(comp.par.Presetmodified.eval())
        row = {"owner": ".", "parameter": "Gain", "style": "Float", "mode": "CONSTANT",
               "expression": "", "bind": ""}
        differ = lambda now, was: library_module.records_differ({**row, "constant": now}, {**row, "constant": was})
        self.assertTrue(differ(1000.001, 1000.0))   # a small edit is still an edit
        self.assertTrue(differ(1 / 3, 0.333333))    # only the saved side is rounded
        self.assertTrue(differ(1, 1.0000001))       # types still differ
        self.assertTrue(library_module.records_differ(
            {**row, "constant": 0.12, "mode": "EXPRESSION"}, {**row, "constant": 0.1 + 0.02}))

    def test_modified_keys_keeps_scalar_type_distinctions(self) -> None:
        comp, ext = self.drum()
        comp.par.Gain.val = 1.0
        preset_id = ext.SavePresetAs("One")["preset_id"]
        snapshot = ext.CapturePreset()
        for value, expect in ((1, {(".", "Gain")}), (True, {(".", "Gain")}), (1.0, set()), ("1", {(".", "Gain")})):
            records = [{**row, "constant": value} if row["parameter"] == "Gain" else row
                       for row in snapshot["records"]]
            self.assertEqual(ext.PresetLibrary.modified_keys(preset_id, records, snapshot["selection"]),
                             expect, repr(value))
        self.assertEqual(library_module.record_differences(snapshot["records"], snapshot["records"]), set())


if __name__ == "__main__":
    unittest.main()
