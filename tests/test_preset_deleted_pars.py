"""Task 0055: a deleted Par in a batched value-change list.

When a sequence row is removed, TouchDesigner can deliver a values-changed
batch that still holds the removed row's Par; every attribute read on it raises
``tdError: Invalid Par object.`` (task 0054 probe). 0.6.2's ``_presetNoteChange``
read ``par.page`` on every entry and let that error escape after the live
callbacks had run; a deleted Par first in the batch also left the "modified"
refresh unscheduled. A removed row is a real change, so it schedules the refresh.

The mock ``run()`` is patched to record what the mixin schedules.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from td_tools import BaseEXT, ParTemplate, PresetMixin
from td_tools.td_mock import COMP, tdError


DEFERRED_REFRESH = "args[0]._presetDeferredRefresh()"
ENTRY_POINTS = ("HandleParValuesChanged", "HandleParGroupValuesChanged", "HandleSeqValuesChanged")


class DeletedPar:
    """A native Par whose parameter was destroyed: every attribute read raises."""

    def __init__(self, error: Exception | None = None) -> None:
        self._error = error if error is not None else tdError("Invalid Par object.")

    def __getattr__(self, name: str):
        raise self._error


class GuardedDrumEXT(PresetMixin, BaseEXT):
    """A drum owner whose BaseEXT dispatch skips deleted Pars.

    Volumes' extensions do this in ``_should_include_callback``; upstream
    BaseEXT reads ``par.page`` itself. Skipping every ``DeletedPar`` keeps
    BaseEXT out of these tests so they observe the mixin alone.
    """

    presetKind = "drum"

    def __init__(self, owner: COMP, library: Path) -> None:
        page = owner.appendCustomPage("Settings")
        ParTemplate("Gain", par_type="Float", default=0.5, help="Level.").createPar(page)
        ParTemplate("Label", par_type="Str", default="", help="Text.").createPar(page)
        BaseEXT.__init__(self, owner, par_callback_on=False, defer_ready=False)
        PresetMixin.__init__(self, owner, library_file=str(library))

    def _should_include_callback(self, par) -> bool:
        if isinstance(par, DeletedPar):
            return False
        return super()._should_include_callback(par)


class DeletedParChangeTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = patch("td_tools.td_mock.project.folder", temp.name, create=True)
        folder.start()
        self.addCleanup(folder.stop)
        self.library = Path(temp.name) / "presets" / "lib.json"
        self.root = COMP("project1")

    def drum(self, name: str) -> tuple[COMP, GuardedDrumEXT]:
        comp = self.root.create("baseCOMP", name)
        ext = GuardedDrumEXT(comp, self.library)
        # Preset names are unique per kind within one library.
        self.assertTrue(ext.SavePresetAs(name)["success"])
        self.assertFalse(ext._preset_refresh_pending)
        return comp, ext

    def deliver(self, ext: GuardedDrumEXT, entry: str, changes: list) -> list[str]:
        """Call one batched entry point; return the scripts it scheduled."""
        with patch("td_tools.presets.mixin.run") as run:
            getattr(ext, entry)(changes)
        return [call.args[0] for call in run.call_args_list]

    def test_deleted_par_alone_schedules_one_refresh(self) -> None:
        for index, entry in enumerate(ENTRY_POINTS):
            with self.subTest(entry=entry):
                comp, ext = self.drum(f"alone{index}")
                comp.par.Gain.val = 0.9
                self.assertEqual(self.deliver(ext, entry, [(DeletedPar(), None)]), [DEFERRED_REFRESH])
                self.assertTrue(ext._preset_refresh_pending)
                ext._presetDeferredRefresh()
                self.assertTrue(comp.par.Presetmodified.eval())
                self.assertEqual(comp.par.Presetcurrent.eval(), f"alone{index}*")

    def test_deleted_par_first_in_batch_schedules_one_refresh(self) -> None:
        for index, entry in enumerate(ENTRY_POINTS):
            with self.subTest(entry=entry):
                comp, ext = self.drum(f"first{index}")
                changes = [(DeletedPar(), None), (comp.par.Gain, 0.5), (comp.par.Label, "")]
                self.assertEqual(self.deliver(ext, entry, changes), [DEFERRED_REFRESH])
                self.assertTrue(ext._preset_refresh_pending)

    def test_deleted_par_among_live_pars_schedules_one_refresh(self) -> None:
        for index, entry in enumerate(ENTRY_POINTS):
            with self.subTest(entry=entry):
                comp, ext = self.drum(f"among{index}")
                changes = [(comp.par.Gain, 0.5), (DeletedPar(), None), (comp.par.Label, "")]
                self.assertEqual(self.deliver(ext, entry, changes), [DEFERRED_REFRESH])
                self.assertTrue(ext._preset_refresh_pending)

    def test_single_value_change_tolerates_a_deleted_par(self) -> None:
        _comp, ext = self.drum("single")
        with patch("td_tools.presets.mixin.run") as run:
            ext.HandleParValueChange(DeletedPar(), None)
        self.assertEqual([call.args[0] for call in run.call_args_list], [DEFERRED_REFRESH])

    def test_live_presets_page_par_is_still_ignored(self) -> None:
        for index, entry in enumerate(ENTRY_POINTS):
            with self.subTest(entry=entry):
                comp, ext = self.drum(f"page{index}")
                self.assertEqual(comp.par.Presetname.page.name, PresetMixin.PRESET_PAGE)
                self.assertEqual(self.deliver(ext, entry, [(comp.par.Presetname, "")]), [])
                self.assertFalse(ext._preset_refresh_pending)

    def test_other_errors_propagate(self) -> None:
        errors = (RuntimeError("boom"), tdError("Custom parameter expected"))
        for index, entry in enumerate(ENTRY_POINTS):
            for number, error in enumerate(errors):
                with self.subTest(entry=entry, error=repr(error)):
                    _comp, ext = self.drum(f"error{index}_{number}")
                    with self.assertRaises(type(error)) as raised:
                        self.deliver(ext, entry, [(DeletedPar(error), None)])
                    self.assertIs(raised.exception, error)
                    self.assertFalse(ext._preset_refresh_pending)


if __name__ == "__main__":
    unittest.main()
