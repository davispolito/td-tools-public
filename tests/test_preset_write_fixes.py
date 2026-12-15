"""Task 0050: clamp flags on built-in parameters and rollback through binds.

TD lets Python set ``clampMin``/``clampMax`` on custom parameters only, and a
bound parameter's authored state lives on its master. Mock-runtime coverage;
the live replay is ``verify_0050_presets.py``.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from td_tools import BaseEXT, ParTemplate, PresetMixin, SeqTemplate
from td_tools.presets import PresetError, PresetLibrary
from td_tools.presets.protocol import ParameterAdapter, ParameterTransaction, parameter_record, sequence_record
from td_tools.td_mock import COMP, OP, Par, ParMode, tdError

MODES = ["grid", "row", "free"]


class Owner(PresetMixin, BaseEXT):
    presetKind = "unit"

    def __init__(self, owner: COMP, library: Path, *, kind: str | None = None,
                 children: dict[str, COMP] | None = None, adapters: list | None = None) -> None:
        if kind is not None:
            self.presetKind = kind
        self.children = dict(children or {})
        self.adapters = list(adapters or [])
        BaseEXT.__init__(self, owner, par_callback_on=False, defer_ready=False)
        PresetMixin.__init__(self, owner, library_file=str(library))

    def presetChildren(self) -> dict[str, COMP]:
        return dict(self.children)

    def presetAdapters(self) -> list:
        return list(self.adapters)


class ArmedFailure:
    """Adapter whose transaction fails ``verify`` while ``armed``; ``probe`` runs first."""

    name = "zfail"

    def __init__(self) -> None:
        self.armed = False
        self.probe = None
        self.seen: list = []

    def capture(self, owner):
        return [{"owner": self.name, "parameter": "Marker", "style": "Str", "mode": "CONSTANT",
                 "constant": "x", "expression": "", "bind": ""}]

    def transaction(self, owner, records, *, source_path=None):
        adapter = self

        class Txn:
            def preflight(self): pass
            def begin(self): pass
            def ready(self): return True

            def verify(self):
                if adapter.probe is not None:
                    adapter.seen.append(adapter.probe())
                if adapter.armed:
                    raise PresetError("injected verify failure")

            def rollback(self): pass
            def commit(self): pass
            def release(self): pass

        return Txn()


class ClampingPar(Par):
    """A Par whose constant setter clamps like TD's native numeric setter.

    ``refuse`` in its ``__dict__`` makes every constant assignment raise.
    """

    def __setattr__(self, name, value):
        if name == "val" and self.__dict__.get("refuse"):
            raise tdError("refused")
        if name == "val" and self.__dict__.get("_constructed") and self.mode is not ParMode.BIND \
                and isinstance(value, (int, float)) and not isinstance(value, bool):
            if self.clampMin and self.min is not None and value < self.min:
                value = type(value)(self.min)
            if self.clampMax and self.max is not None and value > self.max:
                value = type(value)(self.max)
        super().__setattr__(name, value)


class LoggedPar(Par):
    """A Par that logs every constant assignment after construction."""

    def __setattr__(self, name, value):
        if name == "val" and self.__dict__.get("_constructed"):
            self.__dict__.setdefault("writes", []).append(value)
        super().__setattr__(name, value)


def scurve_chop(parent: COMP, name: str = "scurve") -> OP:
    """An S Curve CHOP stand-in: built-in parameters with TD's clamp flags."""
    chop = parent.create("scurveCHOP", name)
    for par in (
        ClampingPar("length", 100, style="Int", min=1, max=1, clampMin=True, owner=chop),
        ClampingPar("append", 0, style="Int", min=0, max=1, clampMin=True, owner=chop),
        ClampingPar("steepness", 1.0, style="Float", min=0, max=1, owner=chop),
        ClampingPar("fromrange1", 0.0, style="Float", min=0, max=1, owner=chop),
    ):
        chop.par.add(par.name, par)
    return chop


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # A project folder, so identity lives in <temp>/config.state.yaml (task 0052).
        folder = patch("td_tools.td_mock.project.folder", self.temp.name, create=True)
        folder.start()
        self.addCleanup(folder.stop)
        self.library = Path(self.temp.name) / "lib.json"
        self.root = COMP("project1")

    def comp(self, name: str, parent: COMP | None = None) -> COMP:
        return (parent or self.root).create("baseCOMP", name)


class MockClampModelTests(Case):
    def test_clamp_flags_are_readable_everywhere_but_settable_on_custom_parameters_only(self) -> None:
        builtin = Par("append", 0, style="Int", min=0, clampMin=True)
        self.assertFalse(builtin.isCustom)
        self.assertTrue(builtin.clampMin)
        for flag, value in (("clampMin", False), ("clampMax", False), ("clampMax", True)):
            with self.assertRaisesRegex(tdError, "Custom parameter expected"):
                setattr(builtin, flag, value)
        self.assertTrue(builtin.clampMin)
        comp = self.comp("owner")
        page = comp.appendCustomPage("S")
        gain = ParTemplate("Gain", par_type="Float", default=0.5, min=0.0, max=1.0, clampMax=True,
                           help="x").createPar(page)
        SeqTemplate("Step", [ParTemplate("Value", par_type="Float", default=0.0, clampMin=True, help="x")],
                    help="Steps.", numBlocks=2).createPar(page)
        self.assertTrue(gain.isCustom)
        gain.clampMax = False
        self.assertFalse(gain.clampMax)
        self.assertTrue(comp.par.Step1value.isCustom)
        comp.par.Step1value.clampMin = False


class BuiltinTargetTests(Case):
    def anim(self, adapters=()) -> tuple[COMP, OP, Owner, ArmedFailure]:
        anim = self.comp("anim")
        page = anim.appendCustomPage("S")
        ParTemplate("Gain", par_type="Float", default=0.0, help="x").createPar(page)
        scurve = scurve_chop(anim.create("baseCOMP", "curve_sources"))
        failure = ArmedFailure()
        target = ParameterAdapter(["length", "append", "steepness", "fromrange1"],
                                  name="scurve", target="curve_sources/scurve")
        ext = Owner(anim, self.library, kind="anim", adapters=[target, *adapters, failure])
        return anim, scurve, ext, failure

    def flags(self, chop: OP) -> dict[str, tuple[bool, bool]]:
        return {name: (chop.par[name].clampMin, chop.par[name].clampMax)
                for name in ("length", "append", "steepness", "fromrange1")}

    def values(self, chop: OP) -> tuple:
        return tuple(chop.par[name].val for name in ("length", "append", "steepness", "fromrange1"))

    def test_target_adapter_over_builtin_numeric_parameters_recalls(self) -> None:
        anim, scurve, ext, _failure = self.anim()
        flags = self.flags(scurve)
        scurve.par.length.val = 64
        scurve.par.append.val = 3
        scurve.par.steepness.val = 0.4
        scurve.par.fromrange1.val = 0.2
        preset_id = ext.SavePresetAs("Curve")["preset_id"]
        records = {r["parameter"]: r for r in PresetLibrary(self.library).get(preset_id)["records"]
                   if r["owner"] == "scurve"}
        self.assertEqual(records["append"]["constant"], 3)
        scurve.par.length.val = 10
        scurve.par.append.val = 0
        scurve.par.steepness.val = 1.5
        scurve.par.fromrange1.val = 0.9
        result = ext.RecallPreset(preset_id)
        self.assertTrue(result["success"], result)
        self.assertEqual(self.values(scurve), (64, 3, 0.4, 0.2))
        self.assertEqual(self.flags(scurve), flags)
        self.assertFalse(anim.par.Presetmodified.eval())

    def test_builtin_target_rolls_back_when_a_later_transaction_fails(self) -> None:
        anim, scurve, ext, failure = self.anim()
        flags = self.flags(scurve)
        scurve.par.append.val = 5
        scurve.par.steepness.val = 0.3
        preset_id = ext.SavePresetAs("Curve")["preset_id"]
        scurve.par.append.val = 2
        scurve.par.steepness.val = 0.8
        anim.par.Gain.val = 0.6
        failure.armed = True
        failure.probe = lambda: self.values(scurve)
        result = ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("injected verify failure", result["error"])
        self.assertEqual(failure.seen, [(100, 5, 0.3, 0.0)])  # written before the failure
        self.assertEqual(self.values(scurve), (100, 2, 0.8, 0.0))
        self.assertEqual(anim.par.Gain.val, 0.6)
        self.assertEqual(self.flags(scurve), flags)
        self.assertNotIn("rollback failed", anim.par.Presetstatus.eval())

    def test_builtin_clamped_value_is_written_with_its_clamp_in_place(self) -> None:
        anim, scurve, ext, _failure = self.anim()
        transaction = ParameterAdapter(["append"], name="scurve", target="curve_sources/scurve").transaction(
            anim, [{"owner": "scurve", "parameter": "append", "style": "Int", "mode": "CONSTANT",
                    "constant": 7, "expression": "", "bind": ""}])
        transaction.preflight()
        transaction.begin()
        self.assertEqual(scurve.par.append.val, 7)
        self.assertTrue(scurve.par.append.clampMin)
        transaction.verify()
        transaction.rollback()
        self.assertEqual(scurve.par.append.val, 0)


class CustomClampTests(Case):
    def owner(self) -> tuple[COMP, ClampingPar]:
        comp = self.comp("owner")
        comp.appendCustomPage("S")
        gain = ClampingPar("Gain", 0.5, style="Float", min=0.0, max=1.0, clampMin=True, clampMax=True,
                           owner=comp, isCustom=True)
        comp._register_par(gain)
        return comp, gain

    def test_custom_clamps_are_still_lifted_around_the_raw_assignment(self) -> None:
        comp, gain = self.owner()
        gain.val = 1.7
        self.assertEqual(gain.val, 1.0)  # the stand-in clamps like TD
        record = {"owner": ".", "parameter": "Gain", "style": "Float", "mode": "CONSTANT",
                  "constant": 1.7, "expression": "", "bind": ""}
        transaction = ParameterTransaction(comp, [record])
        transaction.preflight()
        transaction.begin()
        self.assertEqual(gain.val, 1.7)
        self.assertEqual((gain.clampMin, gain.clampMax), (True, True))
        transaction.verify()
        transaction.rollback()
        self.assertEqual(gain.val, 1.0)
        self.assertEqual((gain.clampMin, gain.clampMax), (True, True))

    def test_custom_clamps_are_restored_when_the_write_fails(self) -> None:
        comp, gain = self.owner()
        gain.__dict__["refuse"] = True
        record = {"owner": ".", "parameter": "Gain", "style": "Float", "mode": "CONSTANT",
                  "constant": 0.2, "expression": "", "bind": ""}
        with self.assertRaisesRegex(tdError, "refused"):
            ParameterTransaction(comp, [record]).begin()
        self.assertEqual((gain.clampMin, gain.clampMax), (True, True))


class BindRollbackTests(Case):
    def unit(self, master_type=Par):
        """A unit owner whose ``Layoutmode``/``Spread`` facades bind onto an undeclared COMP."""
        unit = self.comp("unit")
        lookup = self.comp("keyboard_lookup", unit)
        voice = self.comp("voice", unit)
        page = unit.appendCustomPage("S")
        ParTemplate("Gain", par_type="Float", default=0.0, help="x").createPar(page)
        ParTemplate("Layoutmode", par_type="Menu", default="grid", menuNames=MODES, menuLabels=MODES,
                    help="x").createPar(page)
        ParTemplate("Spread", par_type="Float", default=0.0, help="x").createPar(page)
        lookup.appendCustomPage("L")
        mode = master_type("Mode", "grid", style="Menu", isMenu=True, menuNames=list(MODES),
                           owner=lookup, isCustom=True)
        spread = master_type("Spread", 0.0, style="Float", owner=lookup, isCustom=True)
        for par in (mode, spread):
            lookup._register_par(par)
        for facade, master, expr in ((unit.par.Layoutmode, mode, "op('keyboard_lookup').par.Mode"),
                                     (unit.par.Spread, spread, "op('keyboard_lookup').par.Spread")):
            facade.bindExpr = expr
            facade.bindMaster = master
            facade.mode = ParMode.BIND
        voice_page = voice.appendCustomPage("V")
        ParTemplate("Level", par_type="Float", default=0.0, help="x").createPar(voice_page)
        failure = ArmedFailure()
        voice_ext = Owner(voice, self.library, kind="voice", adapters=[failure])
        unit_ext = Owner(unit, self.library, kind="unit", children={"voice": voice})
        return unit, lookup, voice, unit_ext, voice_ext, failure

    def test_journal_holds_the_bound_value_only_for_bound_parameters(self) -> None:
        unit, lookup, _voice, _unit_ext, _voice_ext, _failure = self.unit()
        lookup.par.Mode.val = "row"
        from td_tools.presets.protocol import _journal
        self.assertEqual(_journal(unit.par.Layoutmode)["bound"], "row")
        self.assertEqual(_journal(unit.par.Layoutmode)["val"], "grid")  # stale local constant
        self.assertNotIn("bound", _journal(unit.par.Gain))

    def test_rollback_reverts_a_master_the_recall_wrote_through_a_bind(self) -> None:
        unit, lookup, voice, unit_ext, _voice_ext, failure = self.unit()
        lookup.par.Mode.val = "row"
        lookup.par.Spread.val = 0.25
        unit.par.Gain.val = 0.1
        voice.par.Level.val = 0.3
        preset_id = unit_ext.SavePresetAs("Row")["preset_id"]
        records = {r["parameter"]: r for r in PresetLibrary(self.library).get(preset_id)["records"]
                   if r["owner"] == "."}
        self.assertEqual((records["Layoutmode"]["mode"], records["Layoutmode"]["constant"]), ("BIND", "row"))
        lookup.par.Mode.val = "free"
        lookup.par.Spread.val = 0.75
        unit.par.Gain.val = 0.9
        voice.par.Level.val = 0.8
        failure.armed = True
        failure.probe = lambda: (lookup.par.Mode.val, lookup.par.Spread.val, voice.par.Level.val)
        result = unit_ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("injected verify failure", result["error"])
        self.assertEqual(failure.seen, [("row", 0.25, 0.3)])  # the recall did write through the binds
        self.assertEqual((lookup.par.Mode.val, lookup.par.Spread.val), ("free", 0.75))
        self.assertEqual((unit.par.Gain.val, voice.par.Level.val), (0.9, 0.8))
        for facade, expr in ((unit.par.Layoutmode, "op('keyboard_lookup').par.Mode"),
                             (unit.par.Spread, "op('keyboard_lookup').par.Spread")):
            self.assertEqual((facade.mode, facade.bindExpr), (ParMode.BIND, expr))
        self.assertEqual((unit.par.Layoutmode.val, unit.par.Spread.val), ("grid", 0.0))
        self.assertEqual(unit.par.Layoutmode.eval(), "free")
        self.assertNotIn("rollback failed", unit.par.Presetstatus.eval())
        failure.armed = False
        self.assertTrue(unit_ext.RecallPreset(preset_id)["success"])
        self.assertEqual((lookup.par.Mode.val, lookup.par.Spread.val), ("row", 0.25))

    def test_rollback_leaves_an_unchanged_master_unwritten(self) -> None:
        unit, lookup, _voice, unit_ext, _voice_ext, failure = self.unit(master_type=LoggedPar)
        lookup.par.Mode.val = "row"
        preset_id = unit_ext.SavePresetAs("Row")["preset_id"]
        lookup.par.Spread.writes = []
        lookup.par.Mode.writes = []
        failure.armed = True
        self.assertFalse(unit_ext.RecallPreset(preset_id)["success"])
        # Since 0.6.2 (task 0054) a bound facade that already reads the saved
        # value writes nothing (0.5.3 pushed it once); rollback found the
        # masters unchanged and wrote nothing either.
        self.assertEqual(lookup.par.Mode.writes, [])
        self.assertEqual(lookup.par.Spread.writes, [])
        self.assertEqual(lookup.par.Mode.val, "row")
        lookup.par.Mode.val = "free"
        lookup.par.Mode.writes = []
        self.assertFalse(unit_ext.RecallPreset(preset_id)["success"])
        # A master that differs is written once and restored once.
        self.assertEqual(lookup.par.Mode.writes, ["row", "free"])
        self.assertEqual(lookup.par.Mode.val, "free")

    def test_constant_record_onto_a_bound_facade_writes_the_master_and_keeps_the_bind(self) -> None:
        # 0.5.3 switched the facade to constant mode (cutting its bind); since
        # 0.6.2 (task 0054) the value goes to the master and the bind stays.
        unit, lookup, _voice, _unit_ext, _voice_ext, _failure = self.unit(master_type=LoggedPar)
        lookup.par.Mode.val = "free"
        lookup.par.Mode.writes = []
        record = {"owner": ".", "parameter": "Layoutmode", "style": "Menu", "mode": "CONSTANT",
                  "constant": "row", "expression": "", "bind": ""}
        transaction = ParameterTransaction(unit, [record])
        transaction.preflight()
        transaction.begin()
        self.assertEqual(unit.par.Layoutmode.mode, ParMode.BIND)
        self.assertEqual(unit.par.Layoutmode.bindExpr, "op('keyboard_lookup').par.Mode")
        self.assertEqual(lookup.par.Mode.val, "row")
        transaction.verify()
        transaction.rollback()
        self.assertEqual(unit.par.Layoutmode.mode, ParMode.BIND)
        self.assertEqual(unit.par.Layoutmode.eval(), "free")
        self.assertEqual(lookup.par.Mode.writes, ["row", "free"])

    def test_direct_transaction_rollback_pushes_the_journaled_bound_value(self) -> None:
        unit, lookup, _voice, _unit_ext, _voice_ext, _failure = self.unit()
        lookup.par.Spread.val = 0.4
        record = dict(parameter_record(unit.par.Spread), constant=0.9)
        transaction = ParameterTransaction(unit, [record])
        transaction.preflight()
        transaction.begin()
        self.assertEqual(lookup.par.Spread.val, 0.9)
        transaction.verify()
        transaction.rollback()
        self.assertEqual(lookup.par.Spread.val, 0.4)
        self.assertEqual(unit.par.Spread.mode, ParMode.BIND)

    def sequence_root(self):
        unit, lookup, voice, extension, voice_ext, failure = self.unit()
        page = lookup.appendCustomPage("Items")
        item = ParTemplate("Value", par_type="Float", default=0, help="Bound sequence member.")
        SeqTemplate("Item", [item], numBlocks=2, help="Bound sequence values.").createPar(page)
        root = lookup.seq.Item[1].par.Value
        facade = unit.par.Spread
        facade.bindExpr = "op('keyboard_lookup').seq.Item[1].par.Value"
        facade.bindMaster = root
        facade.mode = ParMode.BIND
        return lookup, unit, extension, failure, root, facade

    def test_recall_reports_rollback_conflict_and_preserves_replacement(self):
        lookup, unit, extension, failure, root, facade = self.sequence_root()
        root.val = 0.9
        unit.par.Gain.val = 0.8
        selected = extension.SavePresetAs("Saved")["preset_id"]
        root.val = 0.2
        unit.par.Gain.val = 0.1

        def replace():
            lookup.seq.Item.numBlocks = 1
            root.valid = False
            lookup.seq.Item.numBlocks = 2
            replacement = lookup.seq.Item[1].par.Value
            replacement.val = 0.9
            facade.bindMaster = replacement
            return replacement

        failure.probe = replace
        failure.armed = True
        result = extension.RecallPreset(selected)
        self.assertFalse(result["success"])
        self.assertIn("rollback failed", result["error"])
        self.assertIn("replaced", unit.par.Presetstatus.eval())
        self.assertEqual(lookup.seq.Item[1].par.Value.val, 0.9)
        self.assertEqual(unit.par.Gain.val, 0.1)
        self.assertEqual(facade.mode, ParMode.BIND)

    def test_direct_rollback_reports_replaced_row_without_writing_it(self):
        lookup, _unit, _extension, _failure, root, _facade = self.sequence_root()
        root.val = 0.2
        transaction = ParameterTransaction(lookup, [dict(parameter_record(root), constant=0.9)])
        transaction.preflight()
        transaction.begin()
        lookup.seq.Item.numBlocks = 1
        root.valid = False
        lookup.seq.Item.numBlocks = 2
        replacement = lookup.seq.Item[1].par.Value
        replacement.val = 0.9
        with self.assertRaisesRegex(PresetError, "retired or replaced"):
            transaction.rollback()
        self.assertEqual(replacement.val, 0.9)

    def test_rollback_does_not_remove_an_edited_row_created_during_recall(self):
        lookup, _unit, _extension, _failure, _root, _facade = self.sequence_root()
        sequence = lookup.seq.Item
        transaction = ParameterTransaction(lookup, [dict(sequence_record(sequence), constant=3)])
        transaction.preflight()
        transaction.begin()
        sequence[2].par.Value.val = 0.9
        with self.assertRaisesRegex(PresetError, "added row parameter"):
            transaction.rollback()
        self.assertEqual(sequence.numBlocks, 3)
        self.assertEqual(sequence[2].par.Value.val, 0.9)


if __name__ == "__main__":
    unittest.main()
