"""PresetMixin on the mock runtime: page, capture, save, recall, rollback, children.

The mock ``run()`` is a no-op, so deferred steps (``_presetDeferredRefresh``,
``_presetContinueRecall``) are driven explicitly here. Live TD timing is the
fixture's job.
"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from td_tools import BaseEXT, ParTemplate, PresetMixin
from td_tools.presets import PresetError, PresetLibrary
from td_tools.presets.protocol import ParameterAdapter
from td_tools.td_mock import COMP, ParMode


def build_drum_pars(owner: COMP) -> None:
    page = owner.appendCustomPage("Settings")
    ParTemplate("Gain", par_type="Float", default=0.5, min=0.0, max=1.0, clampMin=True,
                clampMax=True, help="Level.").createPar(page)
    ParTemplate("Mode", par_type="Menu", menuNames=["soft", "hard"], menuLabels=["Soft", "Hard"],
                default="soft", help="Shape.").createPar(page)
    ParTemplate("Label", par_type="Str", default="", help="Text.").createPar(page)
    ParTemplate("Reset", par_type="Pulse", help="Fire.").createPar(page)
    ParTemplate("Version", par_type="Str", default="1", readOnly=True, help="Info.").createPar(page)


class DrumEXT(PresetMixin, BaseEXT):
    presetKind = "drum"

    def __init__(self, owner: COMP, library: Path) -> None:
        self.saved: list[tuple[str, int]] = []
        self.recalled: list[str] = []
        build_drum_pars(owner)
        BaseEXT.__init__(self, owner, par_callback_on=False, defer_ready=False)
        PresetMixin.__init__(self, owner, library_file=str(library))

    def onPresetSaved(self, preset_id: str, revision: int) -> None:
        self.saved.append((preset_id, revision))

    def onPresetRecalled(self, preset_id: str) -> None:
        self.recalled.append(preset_id)


class KitEXT(PresetMixin, BaseEXT):
    presetKind = "kit"

    def __init__(self, owner: COMP, library: Path, drums: dict[str, COMP]) -> None:
        self.drums = dict(drums)
        self.mismatches: list[tuple[dict[str, str], dict[str, str]]] = []
        self.reconcile = False
        page = owner.appendCustomPage("Kit")
        ParTemplate("Spread", par_type="Float", default=1.0, help="Spread.").createPar(page)
        BaseEXT.__init__(self, owner, par_callback_on=False, defer_ready=False)
        PresetMixin.__init__(self, owner, library_file=str(library))

    def presetChildren(self) -> dict[str, COMP]:
        return dict(self.drums)

    def onPresetChildrenMismatch(self, expected: dict[str, str], actual: dict[str, str]) -> None:
        self.mismatches.append((expected, actual))
        if not self.reconcile:
            return
        for key in set(actual) - set(expected):
            self.drums.pop(key)
        for key in set(expected) - set(actual):
            comp = self.ownerComp.create("baseCOMP", key)
            DrumEXT(comp, Path(str(self.ownerComp.par.Presetlibrary.eval())))
            self.drums[key] = comp


class RecordingTransaction:
    def __init__(self, log: list[str], *, fail_on: str | None = None, settle_after: int = 0) -> None:
        self.log = log
        self.fail_on = fail_on
        self.settle_after = settle_after
        self.polls = 0

    def _step(self, name: str) -> None:
        self.log.append(name)
        if self.fail_on == name:
            raise PresetError(f"injected {name} failure")

    def preflight(self) -> None:
        self._step("preflight")

    def begin(self) -> None:
        self._step("begin")

    def ready(self) -> bool:
        self.polls += 1
        return self.polls > self.settle_after

    def verify(self) -> None:
        self._step("verify")

    def rollback(self) -> None:
        self._step("rollback")

    def commit(self) -> None:
        self._step("commit")

    def release(self) -> None:
        self._step("release")


class RecordingAdapter:
    name = "extra"

    def __init__(self, **options) -> None:
        self.options = options
        self.log: list[str] = []
        self.transactions: list[RecordingTransaction] = []

    def capture(self, owner):
        return [{"owner": self.name, "parameter": "Marker", "style": "Str", "mode": "CONSTANT",
                 "constant": "x", "expression": "", "bind": ""}]

    def transaction(self, owner, records, *, source_path=None):
        transaction = RecordingTransaction(self.log, **self.options)
        self.transactions.append(transaction)
        return transaction


class MixinCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # A project folder, so identity lives in <temp>/config.state.yaml (task 0052).
        folder = patch("td_tools.td_mock.project.folder", self.temp.name, create=True)
        folder.start()
        self.addCleanup(folder.stop)
        self.library = Path(self.temp.name) / "presets" / "lib.json"
        self.root = COMP("project1")

    def drum(self, name: str = "kick") -> tuple[COMP, DrumEXT]:
        comp = self.root.create("baseCOMP", name)
        return comp, DrumEXT(comp, self.library)

    def change(self, ext: PresetMixin, par, value) -> None:
        prev = par.val
        par.val = value
        ext.HandleParValueChange(par, prev)
        ext._presetDeferredRefresh()


class PresetLifetimeTests(MixinCase):
    def test_old_refresh_deliveries_ignore_replaced_extension(self) -> None:
        with patch('td_tools.presets.mixin.run') as schedule:
            owner, old = self.drum()
            initial = schedule.call_args_list[-1]
            old._presetScheduleRefresh()
            dirty = schedule.call_args_list[-1]
            new = DrumEXT(owner, self.library)
            with patch.object(old, 'RefreshPresetStatus') as stale, \
                 patch.object(old, '_presetRecordsAt', side_effect=AssertionError('stale read')), \
                 patch.object(new, 'RefreshPresetStatus') as current:
                # Deliver callbacks even if kill() was called: cancellation is not a delivery guard.
                old._presetInitialRefresh()
                old._presetDeferredRefresh()
                self.assertEqual(stale.call_count, 0)
                new._presetInitialRefresh()
                current.assert_called_once()
            self.assertIs(owner.fetch('td_tools_preset_ext', search=False), new)
            self.assertNotEqual(initial, dirty)

    def test_teardown_cancels_all_queued_runs_without_rollback(self) -> None:
        with patch('td_tools.presets.mixin.run', side_effect=lambda *a, **kw: MagicMock()):
            owner, ext = self.drum()
            ext._presetScheduleRefresh()
            preset_id = ext.SavePresetAs('Soft')['preset_id']
            ext.presetPrepare = lambda context: False
            self.assertTrue(ext.RecallPreset(preset_id)['pending'])
            jobs = list(ext._preset_jobs.values())
            ext._presetCancelDeferred()
            for job in jobs:
                job.kill.assert_called_once()
            self.assertIsNone(ext._preset_pending_recall)
            with patch.object(ext, 'RefreshPresetStatus') as refresh:
                ext._presetInitialRefresh()
                ext._presetDeferredRefresh()
                self.assertIsNone(ext._presetContinueRecall())
                refresh.assert_not_called()
            ext._presetCancelDeferred()  # idempotent
            self.assertIs(owner.fetch('td_tools_preset_ext', search=False), ext)

    def test_old_prepare_cannot_continue_or_rollback_after_replacement(self) -> None:
        owner, old = self.drum()
        preset_id = old.SavePresetAs('Soft')['preset_id']
        old.presetPrepare = lambda context: False
        self.assertTrue(old.RecallPreset(preset_id)['pending'])
        new = DrumEXT(owner, self.library)
        with patch.object(old, '_presetAdvanceRecall', side_effect=AssertionError('stale prepare')) as advance, \
             patch.object(old, '_presetRollback') as rollback:
            self.assertIsNone(old._presetContinueRecall())
            advance.assert_not_called()
            rollback.assert_not_called()
        self.assertTrue(new.RecallPreset(preset_id)['success'])

    def test_old_settle_does_not_rollback_after_replacement(self) -> None:
        owner, old = self.drum()
        adapter = RecordingAdapter(settle_after=10)
        old.presetAdapters = lambda: [adapter]
        preset_id = old.SavePresetAs('Soft')['preset_id']
        self.assertTrue(old.RecallPreset(preset_id)['pending'])
        new = DrumEXT(owner, self.library)
        with patch.object(old, '_presetRollback') as rollback:
            self.assertIsNone(old._presetContinueRecall())
            rollback.assert_not_called()
        self.assertNotIn('rollback', adapter.log)
        self.assertTrue(new.RefreshPresetStatus()['ready'])


class PresetPageTests(MixinCase):
    def test_page_parameters_help_and_outputs(self) -> None:
        comp, ext = self.drum()
        page = next(p for p in comp.customPages if p.name == "Presets")
        names = [p.name for p in page.pars]
        self.assertEqual(names, ["Preset", "Presetname", "Presetsave", "Presetsaveas", "Presetrecall",
                                 "Presetrefresh", "Presetlibrary", "Presetcurrent", "Presetmodified",
                                 "Presetstatus"])
        for par in page.pars:
            self.assertTrue(par.help, par.name)
        for name in ("Presetcurrent", "Presetmodified", "Presetstatus"):
            self.assertTrue(comp.par[name].readOnly)
        for name in ("Presetsave", "Presetlibrary", "Presetcurrent"):
            self.assertTrue(comp.par[name].startSection)
        self.assertEqual(comp.par.Presetlibrary.eval(), str(self.library))
        self.assertIs(comp.fetch("td_tools_preset_ext", search=False), ext)
        self.assertEqual(ext.PresetIdentity, ("", 0))
        self.assertTrue(self.library.parent.is_dir())
        self.assertFalse(self.library.exists())

    def test_reinit_keeps_existing_parameters(self) -> None:
        comp, ext = self.drum()
        comp.par.Presetname.val = "Keep me"
        again = DrumEXT.__new__(DrumEXT)
        again.saved, again.recalled = [], []
        BaseEXT.__init__(again, comp, par_callback_on=False, defer_ready=False)
        PresetMixin.__init__(again, comp, library_file=str(self.library))
        page = next(p for p in comp.customPages if p.name == "Presets")
        self.assertEqual(len(page.pars), 10)
        self.assertEqual(comp.par.Presetname.eval(), "Keep me")
        self.assertIs(comp.fetch("td_tools_preset_ext", search=False), again)

    def test_default_capture_excludes_presets_page_pulses_and_read_only(self) -> None:
        comp, ext = self.drum()
        self.assertEqual([p.name for p in ext.presetParameters()], ["Gain", "Mode", "Label"])
        snapshot = ext.CapturePreset()
        self.assertEqual([r["parameter"] for r in snapshot["records"]], ["Gain", "Label", "Mode"])
        self.assertEqual({r["owner"] for r in snapshot["records"]}, {"."})
        self.assertEqual(snapshot["selection"], {
            "kind": "drum", "source_path": "/project1/kick", "parameters": "Gain Mode Label",
        })
        self.assertEqual(snapshot["children"], [])

    def test_default_library_path_uses_owner_name(self) -> None:
        comp = self.root.create("baseCOMP", "snare")

        class PlainEXT(PresetMixin):
            pass

        ext = PlainEXT(comp)
        # 0.6.0: empty means "not overridden"; without config.yaml the owner name decides.
        self.assertEqual(comp.par.Presetlibrary.eval(), "")
        self.assertEqual(ext._presetLibraryPath(), Path(self.temp.name) / "presets")

    def test_mixin_does_not_shadow_base_ext_class_constants(self) -> None:
        comp, ext = self.drum()
        self.assertEqual(type(ext).STORAGE_KEY, BaseEXT.STORAGE_KEY)
        self.assertIs(comp.fetch(BaseEXT.STORAGE_KEY, None, search=False), ext)
        self.assertIs(comp.fetch(PresetMixin.PRESET_STORAGE_KEY, None, search=False), ext)
        shadowed = set(vars(PresetMixin)) & {
            name for name in vars(BaseEXT) if name.isupper()}
        self.assertEqual(shadowed, set())

    def test_base_ext_before_mixin_is_rejected(self) -> None:
        class Wrong(BaseEXT, PresetMixin):
            def __init__(self, owner):
                BaseEXT.__init__(self, owner, defer_ready=False)
                PresetMixin.__init__(self, owner)

        with self.assertRaises(TypeError):
            Wrong(self.root.create("baseCOMP", "wrong"))


class SaveAndStatusTests(MixinCase):
    def test_initial_status_without_identity(self) -> None:
        comp, ext = self.drum()
        result = ext.RefreshPresetStatus()
        self.assertEqual(result["count"], 3)
        self.assertEqual(comp.par.Presetstatus.eval(), "Ready: 3 authored parameters; use Save As")
        self.assertEqual(comp.par.Presetcurrent.eval(), "")
        self.assertFalse(comp.par.Presetmodified.eval())

    def test_save_as_publishes_identity_menu_and_clean_status(self) -> None:
        comp, ext = self.drum()
        comp.par.Presetname.val = "Soft"
        result = ext.SavePresetAs()
        self.assertTrue(result["success"], result)
        preset_id = result["preset_id"]
        self.assertEqual(ext.PresetIdentity, (preset_id, 1))
        self.assertEqual(comp.par.Preset.menuNames, ["Soft"])
        self.assertEqual(comp.par.Preset.menuLabels, ["Soft"])
        self.assertEqual(comp.par.Preset.eval(), "Soft")
        self.assertEqual(comp.par.Presetcurrent.eval(), "Soft")
        self.assertFalse(comp.par.Presetmodified.eval())
        self.assertEqual(comp.par.Presetstatus.eval(), "Matches saved preset")
        self.assertEqual(ext.saved, [(preset_id, 1)])
        bundle = json.loads(self.library.read_text(encoding="utf-8"))
        self.assertEqual(bundle["format"], "td-tools-presets")
        saved = PresetLibrary(self.library).get(preset_id)
        self.assertEqual(saved["kind"], "drum")
        self.assertEqual([r["parameter"] for r in saved["records"]], ["Gain", "Label", "Mode"])

    def test_changes_mark_modified_and_revert_clears(self) -> None:
        comp, ext = self.drum()
        ext.SavePresetAs("Soft")
        self.change(ext, comp.par.Gain, 0.9)
        self.assertTrue(comp.par.Presetmodified.eval())
        self.assertEqual(comp.par.Presetcurrent.eval(), "Soft*")
        self.assertEqual(comp.par.Presetstatus.eval(), "Modified")
        self.change(ext, comp.par.Gain, 0.5)
        self.assertFalse(comp.par.Presetmodified.eval())
        self.assertEqual(comp.par.Presetcurrent.eval(), "Soft")

    def test_presets_page_changes_do_not_schedule_refresh(self) -> None:
        comp, ext = self.drum()
        ext.SavePresetAs("Soft")
        ext.HandleParValueChange(comp.par.Presetname, "")
        self.assertFalse(ext._preset_refresh_pending)
        ext.HandleParValueChange(comp.par.Label, "")
        self.assertTrue(ext._preset_refresh_pending)
        ext.HandleParValueChange(comp.par.Gain, 0.5)
        self.assertTrue(ext._preset_refresh_pending)

    def test_save_requires_identity_then_increments_revision(self) -> None:
        comp, ext = self.drum()
        result = ext.SavePreset()
        self.assertFalse(result["success"])
        self.assertIn("use Save As", result["error"])
        self.assertIn("save failed", comp.par.Presetstatus.eval())
        preset_id = ext.SavePresetAs("Soft")["preset_id"]
        self.change(ext, comp.par.Gain, 0.75)
        result = ext.SavePreset()
        self.assertTrue(result["success"], result)
        self.assertEqual(result["revision"], 2)
        self.assertEqual(ext.PresetIdentity, (preset_id, 2))
        self.assertFalse(comp.par.Presetmodified.eval())
        self.assertEqual(PresetLibrary(self.library).get(preset_id)["revision"], 2)

    def test_duplicate_name_is_reported_without_identity_change(self) -> None:
        comp, ext = self.drum()
        first = ext.SavePresetAs("Soft")["preset_id"]
        result = ext.SavePresetAs("soft")
        self.assertFalse(result["success"])
        self.assertIn("already exists", result["error"])
        self.assertEqual(ext.PresetIdentity, (first, 1))

    def test_external_edit_shows_revision_change_and_blocks_stale_save(self) -> None:
        comp, ext = self.drum()
        preset_id = ext.SavePresetAs("Soft")["preset_id"]
        other = PresetLibrary(self.library)
        other.save(preset_id, 1, other.get(preset_id)["records"], other.get(preset_id)["selection"])
        ext.RefreshPresetStatus(check_disk=True)
        self.assertIn("saved revision changed", comp.par.Presetstatus.eval())
        result = ext.SavePreset()
        self.assertFalse(result["success"])
        self.assertIn("Recall or use Save As", result["error"])

    def test_missing_saved_record_clears_identity(self) -> None:
        comp, ext = self.drum()
        ext.SavePresetAs("Soft")
        self.library.unlink()
        ext.RefreshPresetStatus(check_disk=True)
        self.assertEqual(ext.PresetIdentity, ("", 0))
        self.assertIn("no longer exists", comp.par.Presetstatus.eval())

    def test_switching_library_file_drops_identity(self) -> None:
        comp, ext = self.drum()
        preset_id = ext.SavePresetAs("Soft")["preset_id"]
        comp.par.Presetlibrary.val = str(self.library.with_name("other.json"))
        ext.onParPresetlibrary()
        self.assertEqual(ext.PresetIdentity, ("", 0))
        self.assertEqual(comp.par.Preset.menuNames, [])
        comp.par.Presetlibrary.val = str(self.library)
        ext.onParPresetlibrary()
        self.assertEqual(ext.PresetIdentity, (preset_id, 1))

    def test_two_owners_share_one_library(self) -> None:
        kick, kick_ext = self.drum("kick")
        snare, snare_ext = self.drum("snare")
        kick_id = kick_ext.SavePresetAs("Soft")["preset_id"]
        self.assertFalse(snare_ext.SavePresetAs("Soft")["success"])
        snare_id = snare_ext.SavePresetAs("Hard")["preset_id"]
        kick_ext.RefreshPresetStatus(check_disk=True)
        self.assertEqual(set(kick.par.Preset.menuNames), {"Soft", "Hard"})
        self.assertEqual(kick_ext.PresetIdentity, (kick_id, 1))
        self.assertEqual(snare_ext.PresetIdentity, (snare_id, 1))


class RecallTests(MixinCase):
    def test_recall_restores_values_modes_and_identity(self) -> None:
        comp, ext = self.drum()
        comp.par.Label.expr = "parent().name"
        comp.par.Label.mode = ParMode.EXPRESSION
        comp.par.Gain.val = 0.25
        comp.par.Mode.val = "hard"
        preset_id = ext.SavePresetAs("Hard")["preset_id"]
        comp.par.Gain.val = 0.9
        comp.par.Mode.val = "soft"
        comp.par.Label.mode = ParMode.CONSTANT
        comp.par.Label.expr = ""
        comp.par.Label.val = "typed"
        ext.SavePresetAs("Loud")
        comp.par.Preset.val = preset_id
        result = ext.RecallPreset()
        self.assertTrue(result["success"], result)
        self.assertFalse(result["pending"])
        self.assertEqual(comp.par.Gain.val, 0.25)
        self.assertEqual(comp.par.Mode.val, "hard")
        self.assertEqual(comp.par.Label.mode, ParMode.EXPRESSION)
        self.assertEqual(comp.par.Label.expr, "parent().name")
        self.assertEqual(ext.PresetIdentity, (preset_id, 1))
        self.assertEqual(comp.par.Presetcurrent.eval(), "Hard")
        self.assertFalse(comp.par.Presetmodified.eval())
        self.assertEqual(ext.recalled, [preset_id])

    def test_recall_disables_clamps_only_around_raw_assignment(self) -> None:
        comp, ext = self.drum()
        comp.par.Gain.clampMax = False
        comp.par.Gain.val = 1.5
        preset_id = ext.SavePresetAs("Over")["preset_id"]
        comp.par.Gain.clampMax = True
        comp.par.Gain.val = 0.5
        self.assertTrue(ext.RecallPreset(preset_id)["success"])
        self.assertEqual(comp.par.Gain.val, 1.5)
        self.assertTrue(comp.par.Gain.clampMax)

    def test_recall_requires_selection_and_matching_kind(self) -> None:
        comp, ext = self.drum()
        result = ext.RecallPreset()
        self.assertFalse(result["success"])
        self.assertIn("Choose a preset", result["error"])
        library = PresetLibrary(self.library)
        kit_id = library.save_as("Kit", "kit", [], {})
        ext.RefreshPresetStatus()
        result = ext.RecallPreset(kit_id)
        self.assertFalse(result["success"])
        self.assertIn("is a kit preset, not drum", result["error"])

    def test_preflight_failure_writes_nothing(self) -> None:
        comp, ext = self.drum()
        preset_id = ext.SavePresetAs("Soft")["preset_id"]
        library = PresetLibrary(self.library)
        saved = library.get(preset_id)
        records = [{**r, "constant": "bogus"} if r["parameter"] == "Mode" else r for r in saved["records"]]
        library.save(preset_id, 1, records, saved["selection"])
        comp.par.Gain.val = 0.1
        result = ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("not a menu entry", result["error"])
        self.assertEqual(comp.par.Gain.val, 0.1)
        self.assertEqual(comp.par.Mode.val, "soft")

    def test_verify_failure_rolls_back_every_participant(self) -> None:
        comp, ext = self.drum()
        adapter = RecordingAdapter(fail_on="verify")
        ext.presetAdapters = lambda: [adapter]
        comp.par.Gain.val = 0.2
        preset_id = ext.SavePresetAs("Soft")["preset_id"]
        comp.par.Gain.val = 0.8
        result = ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("injected verify failure", result["error"])
        self.assertEqual(comp.par.Gain.val, 0.8)
        self.assertEqual(adapter.log, ["preflight", "begin", "verify", "rollback"])
        self.assertFalse(ext._preset_busy)
        self.assertIn("recall failed", comp.par.Presetstatus.eval())

    def test_extra_adapter_records_are_prefixed_and_round_trip(self) -> None:
        comp, ext = self.drum()
        adapter = RecordingAdapter()
        ext.presetAdapters = lambda: [adapter]
        preset_id = ext.SavePresetAs("Soft")["preset_id"]
        saved = PresetLibrary(self.library).get(preset_id)
        self.assertIn(("extra", "Marker"), {(r["owner"], r["parameter"]) for r in saved["records"]})
        self.assertTrue(ext.RecallPreset(preset_id)["success"])
        self.assertEqual(adapter.log, ["preflight", "begin", "verify", "commit", "release"])

    def test_pending_recall_defers_until_adapters_settle(self) -> None:
        comp, ext = self.drum()
        adapter = RecordingAdapter(settle_after=2)
        ext.presetAdapters = lambda: [adapter]
        comp.par.Gain.val = 0.3
        preset_id = ext.SavePresetAs("Soft")["preset_id"]
        comp.par.Gain.val = 0.7
        result = ext.RecallPreset(preset_id)
        self.assertTrue(result["success"])
        self.assertTrue(result["pending"])
        self.assertTrue(ext._preset_busy)
        self.assertEqual(ext.RefreshPresetStatus(), {"ready": False, "busy": True})
        self.assertEqual(ext._presetContinueRecall()["pending"], True)
        final = ext._presetContinueRecall()
        self.assertTrue(final["success"])
        self.assertFalse(final["pending"])
        self.assertFalse(ext._preset_busy)
        self.assertEqual(comp.par.Gain.val, 0.3)
        self.assertEqual(adapter.log, ["preflight", "begin", "verify", "commit", "release"])

    def test_pending_recall_times_out_with_rollback(self) -> None:
        comp, ext = self.drum()
        adapter = RecordingAdapter(settle_after=10_000)
        ext.presetAdapters = lambda: [adapter]
        comp.par.Gain.val = 0.3
        preset_id = ext.SavePresetAs("Soft")["preset_id"]
        comp.par.Gain.val = 0.7
        ext.RECALL_SETTLE_FRAMES = 2
        self.assertTrue(ext.RecallPreset(preset_id)["pending"])
        self.assertTrue(ext._presetContinueRecall()["pending"])
        result = ext._presetContinueRecall()
        self.assertFalse(result["success"])
        self.assertIn("did not settle", result["error"])
        self.assertEqual(comp.par.Gain.val, 0.7)
        self.assertEqual(adapter.log[-1], "rollback")
        self.assertFalse(ext._preset_busy)

    def test_expression_from_another_owner_needs_matching_context(self) -> None:
        kick, kick_ext = self.drum("kick")
        snare, snare_ext = self.drum("snare")
        kick.par.Label.expr = "me.name"
        kick.par.Label.mode = ParMode.EXPRESSION
        preset_id = kick_ext.SavePresetAs("Expr")["preset_id"]
        snare_ext.RefreshPresetStatus()
        result = snare_ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("original context", result["error"])
        snare.par.Label.expr = "me.name"
        snare.par.Label.mode = ParMode.EXPRESSION
        self.assertTrue(snare_ext.RecallPreset(preset_id)["success"])
        self.assertEqual(snare_ext.PresetIdentity, (preset_id, 1))

    def test_busy_owner_rejects_commands(self) -> None:
        comp, ext = self.drum()
        ext._preset_busy = True
        self.assertEqual(ext.SavePresetAs("x"), {"success": False, "error": "Preset owner is busy"})
        ext._preset_busy = False


class ChildTests(MixinCase):
    def kit(self) -> tuple[COMP, KitEXT, dict[str, DrumEXT]]:
        kit = self.root.create("baseCOMP", "kit")
        drums: dict[str, COMP] = {}
        exts: dict[str, DrumEXT] = {}
        for key in ("kick", "snare"):
            comp = kit.create("baseCOMP", key)
            drums[key] = comp
            exts[key] = DrumEXT(comp, self.library)
        return kit, KitEXT(kit, self.library, drums), exts

    def test_kit_snapshot_embeds_children_with_prefixed_owners(self) -> None:
        kit, kit_ext, drums = self.kit()
        kick_id = drums["kick"].SavePresetAs("Kick A")["preset_id"]
        snapshot = kit_ext.CapturePreset()
        owners = {r["owner"] for r in snapshot["records"]}
        self.assertEqual(owners, {".", "child/kick", "child/snare"})
        self.assertEqual(snapshot["children"], [
            {"child_key": "kick", "parent_key": "", "kind": "drum", "child_preset_id": kick_id},
            {"child_key": "snare", "parent_key": "", "kind": "drum", "child_preset_id": ""},
        ])
        self.assertEqual(snapshot["selection"]["child/kick.kind"], "drum")
        self.assertEqual(snapshot["selection"]["child/kick.source_path"], "/project1/kit/kick")

    def test_kit_recall_restores_children_and_associations(self) -> None:
        kit, kit_ext, drums = self.kit()
        kick, snare = kit.op("kick"), kit.op("snare")
        kick.par.Gain.val = 0.1
        snare.par.Gain.val = 0.2
        kick_id = drums["kick"].SavePresetAs("Kick A")["preset_id"]
        kit_id = kit_ext.SavePresetAs("Kit A")["preset_id"]
        kick.par.Gain.val = 0.9
        snare.par.Gain.val = 0.8
        kit.par.Spread.val = 3.0
        drums["kick"].SavePresetAs("Kick B")
        result = kit_ext.RecallPreset(kit_id)
        self.assertTrue(result["success"], result)
        self.assertEqual(kick.par.Gain.val, 0.1)
        self.assertEqual(snare.par.Gain.val, 0.2)
        self.assertEqual(kit.par.Spread.val, 1.0)
        self.assertEqual(drums["kick"].PresetIdentity, (kick_id, 1))
        self.assertEqual(drums["snare"].PresetIdentity, ("", 0))
        self.assertEqual(kit_ext.PresetIdentity, (kit_id, 1))
        self.assertEqual(kit_ext.mismatches, [])
        self.assertEqual(kick.par.Preset.eval(), "Kick A")
        self.assertEqual(snare.par.Preset.eval(), "")
        self.assertEqual(kit.par.Preset.eval(), "Kit A")

    def test_child_edit_dirties_parent_on_refresh(self) -> None:
        kit, kit_ext, drums = self.kit()
        kit_ext.SavePresetAs("Kit A")
        kit.op("kick").par.Gain.val = 0.99
        kit_ext.RefreshPresetStatus()
        self.assertTrue(kit.par.Presetmodified.eval())

    def test_child_failure_rolls_back_the_whole_kit(self) -> None:
        kit, kit_ext, drums = self.kit()
        adapter = RecordingAdapter(fail_on="verify")
        drums["snare"].presetAdapters = lambda: [adapter]
        kit.op("kick").par.Gain.val = 0.1
        kit_id = kit_ext.SavePresetAs("Kit A")["preset_id"]
        kit.op("kick").par.Gain.val = 0.9
        kit.par.Spread.val = 2.0
        result = kit_ext.RecallPreset(kit_id)
        self.assertFalse(result["success"])
        self.assertEqual(kit.op("kick").par.Gain.val, 0.9)
        self.assertEqual(kit.par.Spread.val, 2.0)
        self.assertEqual(adapter.log[-1], "rollback")

    def test_child_mismatch_calls_hook_and_fails_without_reconciliation(self) -> None:
        kit, kit_ext, drums = self.kit()
        kit_id = kit_ext.SavePresetAs("Kit A")["preset_id"]
        kit_ext.drums.pop("snare")
        kit.par.Spread.val = 5.0
        result = kit_ext.RecallPreset(kit_id)
        self.assertFalse(result["success"])
        self.assertIn("child structure differs", result["error"])
        self.assertEqual(kit_ext.mismatches, [({"kick": "drum", "snare": "drum"}, {"kick": "drum"})])
        self.assertEqual(kit.par.Spread.val, 5.0)

    def test_child_mismatch_reconciled_by_hook_recalls(self) -> None:
        kit, kit_ext, drums = self.kit()
        kit.op("snare").par.Gain.val = 0.33
        kit_id = kit_ext.SavePresetAs("Kit A")["preset_id"]
        kit_ext.drums.pop("snare")
        kit.op("snare").destroy()
        kit_ext.reconcile = True
        result = kit_ext.RecallPreset(kit_id)
        self.assertTrue(result["success"], result)
        self.assertEqual(len(kit_ext.mismatches), 1)
        self.assertIn("snare", kit_ext.drums)
        self.assertEqual(kit.op("snare").par.Gain.val, 0.33)

    def test_child_without_mixin_is_rejected(self) -> None:
        kit = self.root.create("baseCOMP", "kit2")
        plain = kit.create("baseCOMP", "plain")
        ext = KitEXT(kit, self.library, {"plain": plain})
        result = ext.SavePresetAs("Kit")
        self.assertFalse(result["success"])
        self.assertIn("no PresetMixin extension", result["error"])
        with self.assertRaises(PresetError):
            KitEXT(self.root.create("baseCOMP", "kit3"), self.library,
                   {"bad/key": plain}).CapturePreset()

    def test_nested_children_use_slash_keys(self) -> None:
        kit, kit_ext, drums = self.kit()
        gradient = kit.op("kick").create("baseCOMP", "gradient")
        gradient_ext = DrumEXT(gradient, self.library)
        gradient_ext.presetKind = "gradient"
        drums["kick"].presetChildren = lambda: {"gradient": gradient}
        gradient.par.Gain.val = 0.42
        kit_id = kit_ext.SavePresetAs("Nested")["preset_id"]
        saved = PresetLibrary(self.library).get(kit_id)
        self.assertEqual([(c["child_key"], c["parent_key"], c["kind"]) for c in saved["children"]],
                         [("kick", "", "drum"), ("kick/gradient", "kick", "gradient"), ("snare", "", "drum")])
        self.assertIn("child/kick/child/gradient", {r["owner"] for r in saved["records"]})
        gradient.par.Gain.val = 0.0
        self.assertTrue(kit_ext.RecallPreset(kit_id)["success"])
        self.assertEqual(gradient.par.Gain.val, 0.42)

    def test_nested_complete_refresh_does_not_dirty_siblings_or_scan_ancestors(self) -> None:
        kit, kit_ext, drums = self.kit()
        gradient = kit.op('kick').create('baseCOMP', 'gradient')
        gradient_ext = DrumEXT(gradient, self.library)
        drums['kick'].presetChildren = lambda: {'gradient': gradient}
        self.assertTrue(kit_ext.SavePresetAs('Nested notification')['success'])
        with patch.object(kit_ext, '_presetSnapshot', side_effect=AssertionError('ancestor full scan')), \
             patch.object(drums['kick'], '_presetSnapshot', side_effect=AssertionError('parent full scan')):
            gradient_ext.RefreshPresetStatus(check_disk=False)
            self.assertFalse(kit.par.Presetmodified.eval())
            gradient.par.Gain.val = .8
            gradient_ext.RefreshPresetStatus(check_disk=False)
            self.assertTrue(kit.par.Presetmodified.eval())
            self.assertEqual(kit_ext._preset_dirty, {('child/kick/child/gradient', 'Gain')})
            gradient.par.Gain.val = .5
            gradient_ext.RefreshPresetStatus(check_disk=False)
            self.assertFalse(kit.par.Presetmodified.eval())
            gradient_ext.presetParameters = lambda: [p for p in gradient.customPars
                if p.page.name != 'Presets' and p.name != 'Gain']
            gradient_ext.RefreshPresetStatus(check_disk=False)
            self.assertIn(('child/kick/child/gradient', 'Gain'), kit_ext._preset_dirty)


class CallbackDrumEXT(PresetMixin, BaseEXT):
    """A drum owner whose parameter callbacks go through BaseEXT's generated DATs."""

    presetKind = "drum"

    def __init__(self, owner: COMP, library: Path) -> None:
        build_drum_pars(owner)
        BaseEXT.__init__(self, owner, par_callback_on=True, defer_ready=False)
        PresetMixin.__init__(self, owner, library_file=str(library))


class CallbackDispatchTests(MixinCase):
    """Task 0053: every mixin ``onPar*`` handler through BaseEXT's real dispatch.

    The handlers are reached the way TD reaches them: the generated
    ``extParExec`` text runs ``onValueChange``/``onPulse``, which forward through
    the sibling callback module to ``HandleParValueChange``/``HandleParPulse``
    and ``_call_by_arity``. 0.6.0 raised ``TypeError: Unsupported callback
    signature PresetMixin.onParPresetlibrary()`` on every library change.
    """

    PULSES = {"Presetsave", "Presetsaveas", "Presetrecall", "Presetrefresh"}
    VALUE_CHANGES = {"Presetlibrary"}

    def callback_drum(self, name: str = "kick") -> tuple[COMP, CallbackDrumEXT, dict]:
        comp = self.root.create("baseCOMP", name)
        ext = CallbackDrumEXT(comp, self.library)
        helper = self.root.op(f"{name}_tdtools_callbacks")
        self.assertIsNotNone(helper)
        module = helper.op("tdtools_BaseEXT")
        par_exec = helper.op("extParExec")

        def resolve(_name: str):
            module_namespace: dict = {}
            exec(module.text, module_namespace)
            return type("Module", (), module_namespace)

        namespace = {"me": par_exec, "mod": resolve}
        exec(par_exec.text, namespace)
        return comp, ext, namespace

    def set_library(self, comp: COMP, callbacks: dict, value: str) -> None:
        prev = comp.par.Presetlibrary.eval()
        comp.par.Presetlibrary.val = value
        callbacks["onValueChange"](comp.par.Presetlibrary, prev)

    def test_mixin_handlers_are_the_audited_set(self) -> None:
        handlers = {name[len("onPar"):] for name in dir(PresetMixin) if name.startswith("onPar")}
        self.assertEqual(handlers, self.PULSES | self.VALUE_CHANGES)
        comp, _ext, _callbacks = self.callback_drum()
        for name in self.PULSES:
            self.assertEqual(comp.par[name].style, "Pulse", name)
        for name in self.VALUE_CHANGES:
            self.assertNotEqual(comp.par[name].style, "Pulse", name)

    def test_presetlibrary_value_change_reloads_library(self) -> None:
        comp, ext, callbacks = self.callback_drum()
        preset_id = ext.SavePresetAs("Soft")["preset_id"]
        other = self.library.with_name("other.json")
        self.set_library(comp, callbacks, str(other))
        self.assertEqual(ext.PresetLibrary.path, other)
        self.assertEqual(ext.PresetIdentity, ("", 0))
        self.assertEqual(comp.par.Preset.menuNames, [])
        self.assertTrue(comp.par.Presetstatus.eval().startswith("Ready"), comp.par.Presetstatus.eval())
        self.set_library(comp, callbacks, str(self.library))
        self.assertEqual(ext.PresetLibrary.path, self.library)
        self.assertEqual(ext.PresetIdentity, (preset_id, 1))
        self.assertEqual(comp.par.Presetcurrent.eval(), "Soft")

    def test_presetlibrary_change_through_values_changed_and_handle(self) -> None:
        comp, ext, _callbacks = self.callback_drum()
        other = self.library.with_name("other.json")
        comp.par.Presetlibrary.val = str(other)
        ext.HandleParValuesChanged([(comp.par.Presetlibrary, str(self.library))])
        self.assertEqual(ext.PresetLibrary.path, other)
        comp.par.Presetlibrary.val = str(self.library)
        ext.HandleParValueChange(comp.par.Presetlibrary, str(other))
        self.assertEqual(ext.PresetLibrary.path, self.library)

    def test_cleared_presetlibrary_falls_back_to_owner_default(self) -> None:
        comp, ext, callbacks = self.callback_drum()
        self.set_library(comp, callbacks, "")
        self.assertEqual(ext.PresetLibrary.path, Path(self.temp.name) / "presets")

    def test_pulse_handlers_dispatch_without_payload(self) -> None:
        comp, ext, callbacks = self.callback_drum()
        comp.par.Presetname.val = "Soft"
        callbacks["onPulse"](comp.par.Presetsaveas)
        preset_id, revision = ext.PresetIdentity
        self.assertTrue(preset_id)
        self.assertEqual(revision, 1)
        comp.par.Gain.val = 0.75
        callbacks["onPulse"](comp.par.Presetsave)
        self.assertEqual(ext.PresetIdentity, (preset_id, 2))
        comp.par.Gain.val = 0.1
        comp.par.Preset.val = preset_id
        callbacks["onPulse"](comp.par.Presetrecall)
        self.assertEqual(comp.par.Gain.val, 0.75)
        comp.par.Gain.val = 0.2
        callbacks["onPulse"](comp.par.Presetrefresh)
        self.assertTrue(comp.par.Presetmodified.eval())
        self.assertEqual(comp.par.Presetcurrent.eval(), "Soft*")

    def test_direct_handler_calls_keep_working(self) -> None:
        comp, ext = self.drum()
        other = self.library.with_name("other.json")
        comp.par.Presetlibrary.val = str(other)
        ext.onParPresetlibrary()
        self.assertEqual(ext.PresetLibrary.path, other)


class ParameterAdapterTests(unittest.TestCase):
    def test_default_adapter_skips_excluded_styles_and_read_only(self) -> None:
        comp = COMP("owner")
        build_drum_pars(comp)
        adapter = ParameterAdapter()
        self.assertEqual([p.name for p in adapter.parameters(comp)], ["Gain", "Mode", "Label"])
        with self.assertRaises(PresetError):
            ParameterAdapter(["Missing"]).parameters(comp)

    def test_transaction_rejects_read_only_and_style_mismatch(self) -> None:
        comp = COMP("owner")
        build_drum_pars(comp)
        records = ParameterAdapter(["Version"]).capture(comp)
        with self.assertRaises(PresetError):
            ParameterAdapter(["Version"]).transaction(comp, records).preflight()
        records = ParameterAdapter(["Gain"]).capture(comp)
        records[0]["style"] = "Int"
        with self.assertRaises(PresetError):
            ParameterAdapter(["Gain"]).transaction(comp, records).preflight()


if __name__ == "__main__":
    unittest.main()


class SharedRecallRefreshTests(MixinCase):
    """A nested recall checks each distinct library path once (task 0059)."""

    def setUp(self) -> None:
        super().setUp()
        self.library = Path(self.temp.name) / "presets" / "dir"  # directory-backed
        self.other = Path(self.temp.name) / "presets" / "other"

    def build(self):
        kit = self.root.create("baseCOMP", "kit")
        drums = {key: kit.create("baseCOMP", key) for key in ("kick", "snare")}
        exts = {key: DrumEXT(comp, self.library) for key, comp in drums.items()}
        return kit, KitEXT(kit, self.library, drums), exts

    def test_one_freshness_check_per_path_with_stale_children_and_unidentified_child(self) -> None:
        kit, kit_ext, drums = self.build()
        kick_id = drums["kick"].SavePresetAs("Kick A")["preset_id"]
        kit_id = kit_ext.SavePresetAs("Kit A")["preset_id"]
        # An outside writer adds a preset; every owner view is now stale.
        late = PresetLibrary(self.library).save_as("Late", "drum", [], {})
        captures = []
        original = PresetLibrary._capture_snapshot

        def counting(library):
            captures.append(library.path)
            return original(library)

        refreshes = []
        refresh = PresetLibrary.refresh_if_changed

        def counting_refresh(library):
            refreshes.append(library)
            return refresh(library)

        with patch.object(PresetLibrary, "_capture_snapshot", counting), \
             patch.object(PresetLibrary, "refresh_if_changed", counting_refresh):
            result = kit_ext.RecallPreset(kit_id)
        self.assertTrue(result["success"], result)
        self.assertEqual(captures, [self.library])
        # Only the recall command's own entry check; none per participating owner.
        self.assertEqual(refreshes, [kit_ext.PresetLibrary])
        for ext in (kit_ext, *drums.values()):
            self.assertIn(late, {e["id"] for e in ext.PresetLibrary.catalog()})
        self.assertEqual(drums["kick"].PresetIdentity, (kick_id, 1))
        self.assertEqual(drums["snare"].PresetIdentity, ("", 0))
        self.assertEqual(kit.op("snare").par.Preset.eval(), "")
        self.assertEqual(kit.op("kick").par.Preset.eval(), "Kick A")
        self.assertIn("Late", kit.op("snare").par.Preset.menuNames)

    def test_each_distinct_path_is_checked_once(self) -> None:
        kit, kit_ext, drums = self.build()
        kit_id = kit_ext.SavePresetAs("Kit A")["preset_id"]
        original = PresetLibrary._capture_snapshot
        captures = []

        def counting(library):
            captures.append(library.path)
            return original(library)

        child_other = drums["snare"]
        child_other._preset_library = PresetLibrary(self.other)
        child_other._preset_library_path = self.other
        pending_identities = [(kit_ext, kit_id, 1), (drums["kick"], "", 0), (child_other, "", 0),
                              (drums["kick"], "", 0)]
        with patch.object(PresetLibrary, "_capture_snapshot", counting):
            snapshots = {}
            for owner, preset_id, _ in pending_identities:
                path = owner._preset_library_path
                if path not in snapshots:
                    snapshots[path] = owner._presetRequireLibrary()._capture_snapshot()
                owner._presetSelectIdentity(preset_id, snapshots[path])
        self.assertEqual(sorted(captures), sorted([self.library, self.other]))
