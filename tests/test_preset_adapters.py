"""Task 0048: nested adapter owners, sequence counts, table DATs, facade dedup.

Mock-runtime coverage of the 0.5.1 preset additions. Live timing and native
sequence/table behavior are the fixture's job (``verify_0048_presets.py``).
"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from td_tools import BaseEXT, ParTemplate, PresetMixin, SeqTemplate
from td_tools.presets import PresetError, PresetLibrary, TableAdapter
from td_tools.presets.protocol import ParameterAdapter, owner_matches, relative_owner
from td_tools.td_mock import COMP, DAT, ParMode


class OwnerEXT(PresetMixin, BaseEXT):
    """Generic owner: kind, children and adapters are set per test."""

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


class NestedAdapter:
    """Adapter whose records use owners nested under its name."""

    name = "curves"

    def __init__(self) -> None:
        self.seen: list[list[dict]] = []
        self.values = {"curves/time/0": "a", "curves/vel": "b"}

    def capture(self, owner):
        return [{"owner": key, "parameter": "shape", "style": "Str", "mode": "CONSTANT",
                 "constant": value, "expression": "", "bind": ""} for key, value in self.values.items()]

    def transaction(self, owner, records, *, source_path=None):
        adapter = self
        records = list(records)
        adapter.seen.append(records)

        class Txn:
            def preflight(self): pass
            def begin(self):
                for row in records:
                    adapter.values[row["owner"]] = row["constant"]
            def ready(self): return True
            def verify(self): pass
            def rollback(self): pass
            def commit(self): pass
            def release(self): pass

        return Txn()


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


class NestedOwnerTests(Case):
    def test_owner_matching_and_relative_rewrite(self) -> None:
        self.assertTrue(owner_matches("curves", "curves"))
        self.assertTrue(owner_matches("curves/time/0", "curves"))
        self.assertFalse(owner_matches("curvesx", "curves"))
        self.assertEqual(relative_owner("child/kick/curves/time/0", "child/kick/curves", "curves"),
                         "curves/time/0")
        self.assertEqual(relative_owner("child/kick", "child/kick", "."), ".")
        self.assertEqual(relative_owner("child/kick/x", "child/kick", "."), "x")

    def test_nested_adapter_records_round_trip_at_root_and_under_a_child(self) -> None:
        kit = self.comp("kit")
        drum = self.comp("kick", kit)
        page = drum.appendCustomPage("S")
        ParTemplate("Gain", par_type="Float", default=0.5, help="x").createPar(page)
        ParTemplate("Spread", par_type="Float", default=1.0, help="x").createPar(kit.appendCustomPage("K"))
        drum_adapter = NestedAdapter()
        drum_ext = OwnerEXT(drum, self.library, kind="drum", adapters=[drum_adapter])
        kit_adapter = NestedAdapter()
        kit_ext = OwnerEXT(kit, self.library, kind="kit", children={"kick": drum}, adapters=[kit_adapter])
        preset_id = kit_ext.SavePresetAs("Kit")["preset_id"]
        saved = PresetLibrary(self.library).get(preset_id)
        owners = {r["owner"] for r in saved["records"]}
        self.assertEqual(owners, {".", "curves/time/0", "curves/vel", "child/kick",
                                  "child/kick/curves/time/0", "child/kick/curves/vel"})
        kit_adapter.values = {"curves/time/0": "x", "curves/vel": "y"}
        drum_adapter.values = {"curves/time/0": "x", "curves/vel": "y"}
        self.assertTrue(kit_ext.RecallPreset(preset_id)["success"])
        self.assertEqual(kit_adapter.values, {"curves/time/0": "a", "curves/vel": "b"})
        self.assertEqual(drum_adapter.values, {"curves/time/0": "a", "curves/vel": "b"})
        self.assertEqual({r["owner"] for r in drum_adapter.seen[-1]}, {"curves/time/0", "curves/vel"})
        self.assertFalse(kit.par.Presetmodified.eval())


def build_sequence_owner(comp: COMP) -> None:
    page = comp.appendCustomPage("Seq")
    ParTemplate("Gain", par_type="Float", default=0.5, help="x").createPar(page)
    SeqTemplate("Block", [ParTemplate("Amount", par_type="Float", default=0.0, help="x"),
                          ParTemplate("Name", par_type="Str", default="", help="x")],
                help="Blocks.", numBlocks=1).createPar(page)


class SequenceCountTests(Case):
    def test_capture_emits_one_count_record_per_sequence(self) -> None:
        comp = self.comp("seq")
        build_sequence_owner(comp)
        ext = OwnerEXT(comp, self.library)
        names = [p.name for p in ext.presetParameters()]
        self.assertNotIn("Block", names)
        self.assertIn("Block0amount", names)
        records = ext.CapturePreset()["records"]
        counts = [r for r in records if r["style"] == "Sequence"]
        self.assertEqual(counts, [{"owner": ".", "parameter": "Block", "style": "Sequence",
                                   "mode": "CONSTANT", "constant": 1, "expression": "", "bind": ""}])

    def test_recall_grows_and_shrinks_before_writing_block_parameters(self) -> None:
        comp = self.comp("seq")
        build_sequence_owner(comp)
        ext = OwnerEXT(comp, self.library)
        comp.par.Block0amount.val = 0.1
        one_id = ext.SavePresetAs("One")["preset_id"]
        comp.seq.Block.numBlocks = 3
        comp.par.Block1amount.val = 0.2
        comp.par.Block2amount.val = 0.3
        comp.par.Block2name.val = "third"
        ext.HandleCustomParsChanged()
        three_id = ext.SavePresetAs("Three")["preset_id"]
        saved = PresetLibrary(self.library).get(three_id)
        self.assertEqual(next(r for r in saved["records"] if r["style"] == "Sequence")["constant"], 3)
        self.assertIn("Block2name", {r["parameter"] for r in saved["records"]})

        result = ext.RecallPreset(one_id)
        self.assertTrue(result["success"], result)
        self.assertEqual(comp.seq.Block.numBlocks, 1)
        self.assertEqual(comp.par.Block0amount.val, 0.1)
        self.assertFalse(comp.par.Presetmodified.eval())

        result = ext.RecallPreset(three_id)
        self.assertTrue(result["success"], result)
        self.assertEqual(comp.seq.Block.numBlocks, 3)
        self.assertEqual(comp.par.Block2amount.val, 0.3)
        self.assertEqual(comp.par.Block2name.val, "third")
        self.assertFalse(comp.par.Presetmodified.eval())

    def test_count_change_marks_modified(self) -> None:
        comp = self.comp("seq")
        build_sequence_owner(comp)
        ext = OwnerEXT(comp, self.library)
        ext.SavePresetAs("One")
        comp.seq.Block.numBlocks = 2
        ext.RefreshPresetStatus()
        self.assertTrue(comp.par.Presetmodified.eval())

    def test_rollback_restores_count_and_removed_block_values(self) -> None:
        comp = self.comp("seq")
        build_sequence_owner(comp)
        failing = FailingAdapter()
        ext = OwnerEXT(comp, self.library, adapters=[failing])
        one_id = ext.SavePresetAs("One")["preset_id"]
        comp.seq.Block.numBlocks = 3
        comp.par.Block2amount.val = 0.9
        comp.par.Block2name.val = "keep"
        result = ext.RecallPreset(one_id)
        self.assertFalse(result["success"])
        self.assertEqual(comp.seq.Block.numBlocks, 3)
        self.assertEqual(comp.par.Block2amount.val, 0.9)
        self.assertEqual(comp.par.Block2name.val, "keep")

    def test_rollback_after_grow_shrinks_back(self) -> None:
        comp = self.comp("seq")
        build_sequence_owner(comp)
        failing = FailingAdapter()
        ext = OwnerEXT(comp, self.library, adapters=[failing])
        comp.seq.Block.numBlocks = 3
        ext.HandleCustomParsChanged()
        three_id = ext.SavePresetAs("Three")["preset_id"]
        comp.seq.Block.numBlocks = 1
        comp.par.Block0amount.val = 0.42
        result = ext.RecallPreset(three_id)
        self.assertFalse(result["success"])
        self.assertEqual(comp.seq.Block.numBlocks, 1)
        self.assertEqual(comp.par.Block0amount.val, 0.42)

    def test_preflight_rejects_block_beyond_count_and_bad_count(self) -> None:
        comp = self.comp("seq")
        build_sequence_owner(comp)
        adapter = ParameterAdapter(None)
        records = adapter.capture(comp)
        bad = [dict(r, constant=0) if r["style"] == "Sequence" else r for r in records]
        with self.assertRaises(PresetError):
            adapter.transaction(comp, bad).preflight()
        extra = records + [{"owner": ".", "parameter": "Block4amount", "style": "Float", "mode": "CONSTANT",
                            "constant": 1.0, "expression": "", "bind": ""}]
        with self.assertRaises(PresetError):
            adapter.transaction(comp, extra).preflight()


class FailingAdapter:
    name = "extra"

    def capture(self, owner):
        return [{"owner": self.name, "parameter": "Marker", "style": "Str", "mode": "CONSTANT",
                 "constant": "x", "expression": "", "bind": ""}]

    def transaction(self, owner, records, *, source_path=None):
        class Txn:
            def preflight(self): pass
            def begin(self): pass
            def ready(self): return True
            def verify(self): raise PresetError("injected verify failure")
            def rollback(self): pass
            def commit(self): pass
            def release(self): pass
        return Txn()


class TableAdapterTests(Case):
    def table(self, comp: COMP, name: str, rows: list[list[str]]) -> DAT:
        dat = comp.create("tableDAT", name)
        for row in rows:
            dat.appendRow(row)
        return dat

    def test_capture_recall_verify_and_rollback(self) -> None:
        comp = self.comp("owner")
        page = comp.appendCustomPage("S")
        ParTemplate("Gain", par_type="Float", default=0.5, help="x").createPar(page)
        lut = self.table(comp, "lut", [["key", "value"], ["a", "1"]])
        adapter = TableAdapter(["lut"])
        ext = OwnerEXT(comp, self.library, adapters=[adapter])
        preset_id = ext.SavePresetAs("Tables")["preset_id"]
        saved = PresetLibrary(self.library).get(preset_id)
        record = next(r for r in saved["records"] if r["owner"] == "tables/lut")
        self.assertEqual(record["parameter"], "rows")
        self.assertEqual(record["style"], "Table")
        self.assertEqual(json.loads(record["constant"]), [["key", "value"], ["a", "1"]])
        lut.clear()
        lut.appendRow(["key", "value"])
        lut.appendRow(["b", "2"])
        lut.appendRow(["c", "3"])
        ext.RefreshPresetStatus()
        self.assertTrue(comp.par.Presetmodified.eval())
        self.assertTrue(ext.RecallPreset(preset_id)["success"])
        self.assertEqual([[c.val for c in row] for row in lut.rows()], [["key", "value"], ["a", "1"]])
        self.assertFalse(comp.par.Presetmodified.eval())

    def test_table_rollback_when_another_participant_fails(self) -> None:
        comp = self.comp("owner")
        comp.appendCustomPage("S")
        lut = self.table(comp, "lut", [["a"]])
        ext = OwnerEXT(comp, self.library, adapters=[TableAdapter(["lut"]), FailingAdapter()])
        preset_id = ext.SavePresetAs("Tables")["preset_id"]
        lut.clear()
        lut.appendRow(["changed"])
        result = ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertEqual([[c.val for c in row] for row in lut.rows()], [["changed"]])

    def test_missing_table_fails_capture_and_preflight_before_writes(self) -> None:
        comp = self.comp("owner")
        adapter = TableAdapter(["lut"])
        with self.assertRaises(PresetError):
            adapter.capture(comp)
        other = self.comp("other")
        lut = self.table(other, "lut", [["a"]])
        records = adapter.capture(other)
        with self.assertRaises(PresetError):
            adapter.transaction(comp, records).preflight()
        bad = [dict(records[0], constant="not json")]
        with self.assertRaises(PresetError):
            adapter.transaction(other, bad).preflight()
        self.assertEqual([[c.val for c in row] for row in lut.rows()], [["a"]])

    def test_adapter_name_validation(self) -> None:
        with self.assertRaises(Exception):
            TableAdapter([])
        with self.assertRaises(Exception):
            TableAdapter(["lut"], name="a/b")


class FacadeDedupTests(Case):
    def chain(self):
        kit = self.comp("kit")
        drum = self.comp("kick", kit)
        anim = self.comp("anim", drum)
        for comp, names in ((anim, ["Tx", "Ty"]), (drum, ["Tx", "Gain"]), (kit, ["Kicktx", "Spread"])):
            page = comp.appendCustomPage("S")
            for name in names:
                ParTemplate(name, par_type="Float", default=0.0, help="x").createPar(page)
        # drum.Tx binds to anim.Tx; kit.Kicktx binds to drum.Tx (two-level chain).
        drum.par.Tx.mode = ParMode.BIND
        drum.par.Tx.bindExpr = "op('anim').par.Tx"
        drum.par.Tx.bindMaster = anim.par.Tx
        kit.par.Kicktx.mode = ParMode.BIND
        kit.par.Kicktx.bindExpr = "op('kick').par.Tx"
        kit.par.Kicktx.bindMaster = drum.par.Tx
        anim_ext = OwnerEXT(anim, self.library, kind="anim")
        drum_ext = OwnerEXT(drum, self.library, kind="drum", children={"anim": anim})
        kit_ext = OwnerEXT(kit, self.library, kind="kit", children={"kick": drum})
        return kit, drum, anim, kit_ext, drum_ext, anim_ext

    def test_facades_onto_captured_child_parameters_are_deduplicated(self) -> None:
        kit, drum, anim, kit_ext, drum_ext, anim_ext = self.chain()
        snapshot = kit_ext.CapturePreset()
        by_owner = {}
        for row in snapshot["records"]:
            by_owner.setdefault(row["owner"], set()).add(row["parameter"])
        self.assertEqual(by_owner["."], {"Spread"})
        self.assertEqual(by_owner["child/kick"], {"Gain"})
        self.assertEqual(by_owner["child/kick/child/anim"], {"Tx", "Ty"})
        self.assertEqual(snapshot["selection"]["deduplicated"], "Kicktx")
        self.assertEqual(snapshot["selection"]["child/kick.deduplicated"], "Tx")
        kit_ext.RefreshPresetStatus()
        self.assertIn("1 bound facades deduplicated", kit.par.Presetstatus.eval())

    def test_kit_bind_onto_drum_tx_is_deduplicated_even_though_drum_tx_is_a_facade(self) -> None:
        # kit.Kicktx → drum.Tx (itself a facade onto anim.Tx). The state is captured once, on anim.
        kit, drum, anim, kit_ext, drum_ext, anim_ext = self.chain()
        anim.par.Tx.val = 3.0
        preset_id = kit_ext.SavePresetAs("Kit")["preset_id"]
        anim.par.Tx.val = 0.0
        self.assertTrue(kit_ext.RecallPreset(preset_id)["success"])
        self.assertEqual(anim.par.Tx.val, 3.0)

    def test_facade_whose_master_is_not_captured_stays_in(self) -> None:
        kit, drum, anim, kit_ext, drum_ext, anim_ext = self.chain()
        # Drum alone: anim is its child and captures Tx → drum.Tx deduplicated.
        self.assertEqual({r["parameter"] for r in drum_ext.CapturePreset()["records"] if r["owner"] == "."},
                         {"Gain"})
        # Drum without the child declared: the facade is the only carrier → kept.
        drum_ext.children = {}
        own = {r["parameter"] for r in drum_ext.CapturePreset()["records"] if r["owner"] == "."}
        self.assertEqual(own, {"Gain", "Tx"})
        self.assertEqual(drum_ext._preset_deduplicated, [])
        # Child declared but it excludes Tx from its own capture → facade kept.
        drum_ext.children = {"anim": anim}
        anim_ext.presetParameters = lambda: [anim.par.Ty]
        own = {r["parameter"] for r in drum_ext.CapturePreset()["records"] if r["owner"] == "."}
        self.assertEqual(own, {"Gain", "Tx"})

    def test_kept_facade_records_the_bound_value_and_recall_pushes_to_master(self) -> None:
        kit, drum, anim, kit_ext, drum_ext, anim_ext = self.chain()
        drum_ext.children = {}
        anim.par.Tx.val = 1.5
        self.assertEqual(drum.par.Tx.val, 0.0)  # local constant is stale, as in TD
        preset_id = drum_ext.SavePresetAs("Facade")["preset_id"]
        record = next(r for r in PresetLibrary(self.library).get(preset_id)["records"]
                      if r["parameter"] == "Tx")
        self.assertEqual(record["mode"], "BIND")
        self.assertEqual(record["constant"], 1.5)
        anim.par.Tx.val = 0.0
        self.assertTrue(drum_ext.RecallPreset(preset_id)["success"])
        self.assertEqual(anim.par.Tx.eval(), 1.5)
        self.assertEqual(drum.par.Tx.mode, ParMode.BIND)
        self.assertFalse(drum.par.Presetmodified.eval())

    def test_bind_onto_undeclared_comp_is_kept_and_saves(self) -> None:
        kit, drum, anim, kit_ext, drum_ext, anim_ext = self.chain()
        other = self.comp("other")
        page = other.appendCustomPage("S")
        ParTemplate("Level", par_type="Float", default=0.0, help="x").createPar(page)
        kit.par.Spread.mode = ParMode.BIND
        kit.par.Spread.bindMaster = other.par.Level
        result = kit_ext.SavePresetAs("Kit")
        self.assertTrue(result["success"], result)
        saved = PresetLibrary(self.library).get(result["preset_id"])
        spread = next(r for r in saved["records"] if r["owner"] == "." and r["parameter"] == "Spread")
        self.assertEqual(spread["mode"], "BIND")

    def test_dedup_never_evaluates_parameters(self) -> None:
        kit, drum, anim, kit_ext, drum_ext, anim_ext = self.chain()

        def boom():
            raise AssertionError("evaluated")

        kit.par.Kicktx.eval = boom
        snapshot = kit_ext.CapturePreset()
        self.assertEqual(snapshot["selection"]["deduplicated"], "Kicktx")


if __name__ == "__main__":
    unittest.main()
