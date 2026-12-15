"""Task 0051: saveable owner storage and rollback of a partially begun transaction.

TD pickles a COMP's storage as one blob on save. An extension instance pickles,
but its class lives in a DAT module that is not importable while a file loads,
so TD drops every key without a startup value (``td_mock.saved_storage`` models
this). A transaction whose ``begin()`` raises after writing part of its state is
rolled back with the others. Mock-runtime coverage; the live replay is
``verify_0051_presets.py``.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from td_tools import BaseEXT, NoNodeMixin, ParTemplate, PresetMixin, SeqTemplate
from td_tools.config import apply_config
from td_tools.presets import PresetError, PresetLibrary, TableAdapter
from td_tools.presets.protocol import ParameterTransaction, TableTransaction
from td_tools.td_mock import COMP, DAT, Par, ParMode, saved_storage, tdError

IDENTITY = PresetMixin.IDENTITY_KEY


class Owner(PresetMixin, BaseEXT):
    presetKind = "unit"

    def __init__(self, owner: COMP, library: Path, *, adapters: list | None = None) -> None:
        self.adapters = list(adapters or [])
        BaseEXT.__init__(self, owner, par_callback_on=False, defer_ready=False)
        PresetMixin.__init__(self, owner, library_file=str(library))

    def presetAdapters(self) -> list:
        return list(self.adapters)


class PresetOnly(PresetMixin):
    """A PresetMixin owner without BaseEXT: only the preset key holds the instance."""

    presetKind = "bare"

    def __init__(self, owner: COMP, library: Path) -> None:
        PresetMixin.__init__(self, owner, library_file=str(library))


class NoNodeOwner(NoNodeMixin):
    def __init__(self, owner: COMP) -> None:
        NoNodeMixin.__init__(self, owner)


class ProjectObject:
    """Stands in for an object whose class is defined in an extension DAT."""


class NumericPar(Par):
    """A Par that rejects non-numeric constants like TD's numeric setter.

    TD: ``Cannot cast value to a numeric object.  Set .expr member instead.``
    """

    def __setattr__(self, name, value):
        if name == "val" and self.__dict__.get("_constructed") and self.mode is not ParMode.BIND \
                and isinstance(value, str):
            raise tdError(f"Cannot cast value to a numeric object.  Set .expr member instead. Value:{value!r}")
        super().__setattr__(name, value)


class LockedPar(Par):
    """A Par that refuses every constant write once ``locked`` is set."""

    def __setattr__(self, name, value):
        if name == "val" and self.__dict__.get("locked"):
            raise tdError("The parameter is locked")
        super().__setattr__(name, value)


class NotEditableDAT(DAT):
    """A DAT TD will not edit (a Null DAT, say): ``clear``/``appendRow`` raise."""

    def clear(self):
        raise tdError("The operator is not editable.")

    def appendRow(self, values):
        raise tdError("The operator is not editable.")


class OnceFailingTable(DAT):
    """A table DAT whose next ``appendRow`` raises once ``fail_next`` is set."""

    def __init__(self, name: str = "dat") -> None:
        super().__init__(name)
        self.fail_next = False

    def appendRow(self, values):
        if self.fail_next:
            self.fail_next = False
            raise tdError("injected appendRow failure")
        return super().appendRow(values)


class WritingTransaction:
    """Third-party transaction that writes, then raises inside ``begin()``.

    Its rollback restores only what it journaled, as the protocol now asks.
    """

    def __init__(self, store: dict, records: list, *, fail_after: int | None) -> None:
        self.store = store
        self.records = records
        self.fail_after = fail_after
        self.journal: list[tuple[str, object]] = []
        self.rollbacks = 0

    def preflight(self): pass

    def begin(self):
        for index, row in enumerate(self.records):
            if self.fail_after is not None and index == self.fail_after:
                raise PresetError("injected begin failure")
            key = row["owner"]
            self.journal.append((key, self.store.get(key)))
            self.store[key] = row["constant"]

    def ready(self): return True
    def verify(self): pass

    def rollback(self):
        self.rollbacks += 1
        for key, value in reversed(self.journal):
            self.store[key] = value
        self.journal = []

    def commit(self): pass
    def release(self): self.journal = []


class StoreAdapter:
    """Adapter over a plain dict; ``fail_after`` makes its begin() raise partway."""

    name = "store"

    def __init__(self) -> None:
        self.store = {"store/a": "a0", "store/b": "b0", "store/c": "c0"}
        self.fail_after: int | None = None
        self.transactions: list[WritingTransaction] = []

    def capture(self, owner):
        return [{"owner": key, "parameter": "value", "style": "Str", "mode": "CONSTANT",
                 "constant": value, "expression": "", "bind": ""} for key, value in self.store.items()]

    def transaction(self, owner, records, *, source_path=None):
        transaction = WritingTransaction(self.store, list(records), fail_after=self.fail_after)
        self.transactions.append(transaction)
        return transaction


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.library = Path(self.temp.name) / "lib.json"
        self.root = COMP("project1")

    def comp(self, name: str, parent: COMP | None = None) -> COMP:
        return (parent or self.root).create("baseCOMP", name)


class StorageModelTests(Case):
    """The mock's save/reload model of TD storage (task 0051 live probes)."""

    def test_plain_values_round_trip_as_copies_and_operators_as_references(self) -> None:
        comp = self.comp("plain")
        other = self.comp("other")
        identity = {"id": "abc", "revision": 2, "library": "/tmp/lib.json"}
        comp.store("identity", identity)
        comp.store("refs", {"op": other, "items": [1, 2.5, "x", None, True]})
        saved = saved_storage(comp)
        self.assertEqual(saved["identity"], identity)
        self.assertIsNot(saved["identity"], identity)
        self.assertIs(saved["refs"]["op"], other)
        self.assertEqual(saved["refs"]["items"], [1, 2.5, "x", None, True])
        self.assertEqual(comp.savedStorage(), saved)

    def test_a_project_class_instance_without_startup_value_drops_every_other_key(self) -> None:
        comp = self.comp("holder")
        comp.store("identity", {"id": "abc"})
        comp.store("startup_backed", "session")
        comp.storeStartupValue("startup_backed", "fresh")
        comp.store("ext_obj", ProjectObject())
        # Live: holder.tox reloaded at another path with no storage at all;
        # keys with a startup value come back regardless.
        self.assertEqual(saved_storage(comp), {"startup_backed": "fresh"})

    def test_a_startup_value_keeps_the_other_keys(self) -> None:
        comp = self.comp("holder")
        comp.store("identity", {"id": "abc"})
        comp.store("ext_obj", ProjectObject())
        comp.storeStartupValue("ext_obj", None)
        self.assertEqual(saved_storage(comp), {"identity": {"id": "abc"}, "ext_obj": None})

    def test_an_unpicklable_value_drops_the_blob_and_a_startup_only_key_still_loads(self) -> None:
        comp = self.comp("holder")
        comp.store("identity", {"id": "abc"})
        comp.store("callback", lambda: None)
        comp.storeStartupValue("counter", 0)
        self.assertEqual(saved_storage(comp), {"counter": 0})


class OwnerStorageTests(Case):
    """Every td-tools storing site leaves its owner's storage saveable."""

    def owner(self) -> tuple[COMP, Owner]:
        comp = self.comp("owner")
        ParTemplate("Gain", par_type="Float", default=0.0, help="x").createPar(comp.appendCustomPage("S"))
        return comp, Owner(comp, self.library)

    def test_preset_owner_keeps_identity_and_unrelated_keys_through_save_and_reload(self) -> None:
        comp, ext = self.owner()
        comp.par.Gain.val = 0.4
        preset_id = ext.SavePresetAs("Warm")["preset_id"]
        comp.store("_tdn_rel_path", "project1/owner.tdn")
        comp.store("editor_state", {"open": True})
        self.assertIsNone(comp.storage_startup[PresetMixin.PRESET_STORAGE_KEY])
        saved = saved_storage(comp)
        self.assertEqual(saved[IDENTITY]["id"], preset_id)
        self.assertEqual(saved["_tdn_rel_path"], "project1/owner.tdn")
        self.assertEqual(saved["editor_state"], {"open": True})
        self.assertIsNone(saved[PresetMixin.PRESET_STORAGE_KEY])
        self.assertIsNone(saved[BaseEXT.STORAGE_KEY])
        # Reopen: storage comes back first, then the extension initializes again.
        comp.storage = saved
        reloaded = Owner(comp, self.library)
        self.assertEqual(reloaded.PresetIdentity, (preset_id, 1))
        self.assertIs(comp.fetch(PresetMixin.PRESET_STORAGE_KEY), reloaded)
        reloaded.RefreshPresetStatus()
        self.assertEqual(comp.par.Presetcurrent.eval(), "Warm")

    def test_preset_mixin_registers_its_startup_value_without_base_ext(self) -> None:
        comp = self.comp("bare")
        ext = PresetOnly(comp, self.library)
        preset_id = ext.SavePresetAs("Only")["preset_id"]
        comp.store("unrelated", 7)
        saved = saved_storage(comp)
        self.assertEqual(saved[IDENTITY]["id"], preset_id)
        self.assertEqual(saved["unrelated"], 7)
        self.assertIsNone(saved[PresetMixin.PRESET_STORAGE_KEY])

    def test_base_ext_and_nonode_owners_keep_unrelated_keys(self) -> None:
        for build in (lambda c: BaseEXT(c, par_callback_on=False, defer_ready=False), NoNodeOwner):
            with self.subTest(build=build):
                comp = self.comp("owner_" + str(id(build)))
                build(comp)
                comp.store("unrelated", "kept")
                self.assertEqual(saved_storage(comp)["unrelated"], "kept")

    def test_config_vars_on_the_root_are_plain_data(self) -> None:
        root = COMP("/")
        apply_config({"vars": {"mode": "dev", "ports": [9000, 9001], "show": {"name": "x"}}},
                     op_fn=lambda path: root if path == "/" else None, project=object(), ui=object())
        self.assertEqual(saved_storage(root),
                         {"mode": "dev", "ports": [9000, 9001], "show": {"name": "x"}})


class PartialBeginTests(Case):
    """A begin() that raises after writing part of its state leaves nothing written."""

    def numeric_owner(self, adapters=()) -> tuple[COMP, Owner]:
        comp = self.comp("owner")
        comp.appendCustomPage("S")
        for name, value in (("Alpha", 0.1), ("Beta", 0.2), ("Gamma", 0.3), ("Delta", 0.4)):
            comp._register_par(NumericPar(name, value, style="Float", owner=comp, isCustom=True))
        return comp, Owner(comp, self.library, adapters=list(adapters))

    def values(self, comp: COMP) -> tuple:
        return tuple(comp.par[name].val for name in ("Alpha", "Beta", "Gamma", "Delta"))

    def broken_preset(self, comp: COMP, ext: Owner, *, bad: str = "Gamma") -> str:
        """A preset whose ``bad`` record carries a string constant TD cannot write."""
        snapshot = ext.CapturePreset()
        records = [dict(row, constant="not-a-number") if row["owner"] == "." and row["parameter"] == bad
                   else row for row in snapshot["records"]]
        return PresetLibrary(self.library).save_as("Broken", "unit", records, snapshot["selection"])

    def test_parameter_transaction_failing_partway_through_begin_is_rolled_back(self) -> None:
        comp, ext = self.numeric_owner()
        comp.par.Alpha.val, comp.par.Beta.val, comp.par.Gamma.val, comp.par.Delta.val = 0.9, 0.8, 0.7, 0.6
        preset_id = self.broken_preset(comp, ext)
        comp.par.Alpha.val, comp.par.Beta.val, comp.par.Gamma.val, comp.par.Delta.val = 0.1, 0.2, 0.3, 0.4
        comp.par.Beta.expr = "me.par.Alpha * 2"
        comp.par.Beta.mode = ParMode.EXPRESSION
        result = ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("Cannot cast value to a numeric object", result["error"])
        # Records are written in name order: Alpha, Beta and Delta were written
        # before Gamma raised (0.5.3 left them so).
        self.assertEqual(self.values(comp), (0.1, 0.2, 0.3, 0.4))
        self.assertEqual((comp.par.Beta.mode, comp.par.Beta.expr), (ParMode.EXPRESSION, "me.par.Alpha * 2"))
        self.assertEqual(comp.par.Alpha.mode, ParMode.CONSTANT)
        self.assertNotIn("rollback failed", comp.par.Presetstatus.eval())
        self.assertFalse(ext._preset_busy)

    def test_earlier_transactions_and_the_partial_one_roll_back_in_reverse_order(self) -> None:
        store = StoreAdapter()
        comp, ext = self.numeric_owner(adapters=[store])
        comp.par.Alpha.val = 0.9
        store.store.update({"store/a": "a1", "store/b": "b1", "store/c": "c1"})
        preset_id = ext.SavePresetAs("Full")["preset_id"]
        comp.par.Alpha.val = 0.1
        store.store.update({"store/a": "a0", "store/b": "b0", "store/c": "c0"})
        store.fail_after = 2
        result = ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("injected begin failure", result["error"])
        self.assertEqual(comp.par.Alpha.val, 0.1)  # the earlier ParameterTransaction
        self.assertEqual(store.store, {"store/a": "a0", "store/b": "b0", "store/c": "c0"})
        self.assertEqual(store.transactions[-1].rollbacks, 1)
        store.fail_after = None
        self.assertTrue(ext.RecallPreset(preset_id)["success"])
        self.assertEqual((comp.par.Alpha.val, store.store["store/c"]), (0.9, "c1"))

    def test_custom_transaction_failing_before_any_write_is_rolled_back_harmlessly(self) -> None:
        store = StoreAdapter()
        comp, ext = self.numeric_owner(adapters=[store])
        preset_id = ext.SavePresetAs("Full")["preset_id"]
        comp.par.Delta.val = 0.5
        store.fail_after = 0
        result = ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertEqual(store.transactions[-1].rollbacks, 1)
        self.assertEqual(store.store, {"store/a": "a0", "store/b": "b0", "store/c": "c0"})
        self.assertEqual(comp.par.Delta.val, 0.5)

    def test_table_transaction_failing_on_its_second_table_restores_the_first(self) -> None:
        comp = self.comp("owner")
        tables = {}
        for name, factory in (("lut", DAT), ("map", OnceFailingTable)):
            dat = factory(name)
            dat._parent = comp
            comp.children[name] = dat
            for row in (["key", "value"], [name, "1"]):
                dat.appendRow(row)
            tables[name] = dat
        ext = Owner(comp, self.library, adapters=[TableAdapter(["lut", "map"])])
        for dat in tables.values():
            dat.appendRow(["saved", "2"])
        preset_id = ext.SavePresetAs("Tables")["preset_id"]
        for dat in tables.values():
            dat.clear()
            dat.appendRow(["current"])
        before = {name: [[cell.val for cell in row] for row in dat.rows()] for name, dat in tables.items()}
        tables["map"].fail_next = True
        result = ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("injected appendRow failure", result["error"])
        self.assertEqual({name: [[cell.val for cell in row] for row in dat.rows()]
                          for name, dat in tables.items()}, before)
        self.assertNotIn("rollback failed", comp.par.Presetstatus.eval())

    def test_parameter_rollback_continues_past_an_entry_that_fails_again(self) -> None:
        comp = self.comp("owner")
        comp.appendCustomPage("S")
        alpha = Par("Alpha", 0.1, style="Float", owner=comp, isCustom=True)
        beta = LockedPar("Beta", 0.2, style="Float", owner=comp, isCustom=True)
        for par in (alpha, beta):
            comp._register_par(par)
        ext = Owner(comp, self.library)
        alpha.val, beta.val = 0.9, 0.8
        preset_id = ext.SavePresetAs("Locked")["preset_id"]
        alpha.val, beta.val = 0.1, 0.2
        beta.__dict__["locked"] = True
        result = ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("locked", result["error"])
        self.assertEqual((alpha.val, beta.val), (0.1, 0.2))
        self.assertEqual(beta.mode, ParMode.CONSTANT)

    def test_table_rollback_restores_the_first_table_when_the_second_is_not_editable(self) -> None:
        comp = self.comp("owner")
        lut = comp.create("tableDAT", "lut")
        lut.appendRow(["current"])
        locked = NotEditableDAT("map")
        locked._parent = comp
        comp.children["map"] = locked
        DAT.appendRow(locked, ["fed", "by", "input"])
        ext = Owner(comp, self.library, adapters=[TableAdapter(["lut", "map"])])
        snapshot = ext.CapturePreset()
        records = [dict(row, constant='[["recalled"]]') if row["owner"] == "tables/lut" else row
                   for row in snapshot["records"]]
        preset_id = PresetLibrary(self.library).save_as("Tables", "unit", records, snapshot["selection"])
        result = ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("not editable", result["error"])
        self.assertEqual([[c.val for c in r] for r in lut.rows()], [["current"]])
        self.assertEqual([[c.val for c in r] for r in locked.rows()], [["fed", "by", "input"]])

    def test_sequence_count_and_block_values_roll_back_when_a_block_write_fails(self) -> None:
        comp = self.comp("seq")
        page = comp.appendCustomPage("Seq")
        ParTemplate("Gain", par_type="Float", default=0.5, help="x").createPar(page)
        SeqTemplate("Block", [ParTemplate("Name", par_type="Str", default="", help="x")],
                    help="Blocks.", numBlocks=1).createPar(page)
        comp.appendCustomPage("Late")
        comp._register_par(NumericPar("Zeta", 0.0, style="Float", owner=comp, isCustom=True))
        ext = Owner(comp, self.library)
        comp.seq.Block.numBlocks = 3
        comp.par.Block2name.val = "third"
        ext.HandleCustomParsChanged()
        snapshot = ext.CapturePreset()
        records = [dict(row, constant="bad") if row["parameter"] == "Zeta" else row
                   for row in snapshot["records"]]
        preset_id = PresetLibrary(self.library).save_as("Three", "unit", records, snapshot["selection"])
        comp.seq.Block.numBlocks = 1
        comp.par.Block0name.val = "only"
        result = ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertEqual(comp.seq.Block.numBlocks, 1)
        self.assertEqual(comp.par.Block0name.val, "only")
        self.assertEqual(comp.par.Zeta.val, 0.0)

    def test_direct_parameter_transaction_rollback_after_a_raising_begin(self) -> None:
        comp, _ext = self.numeric_owner()
        rows = [{"owner": ".", "parameter": name, "style": "Float", "mode": "CONSTANT",
                 "constant": value, "expression": "", "bind": ""}
                for name, value in (("Alpha", 0.9), ("Beta", 0.8), ("Gamma", "bad"))]
        transaction = ParameterTransaction(comp, rows)
        transaction.preflight()
        with self.assertRaises(tdError):
            transaction.begin()
        self.assertEqual(self.values(comp)[:2], (0.9, 0.8))  # begin() itself leaves the writes
        transaction.rollback()
        self.assertEqual(self.values(comp), (0.1, 0.2, 0.3, 0.4))

    def test_direct_table_transaction_rollback_after_a_raising_begin(self) -> None:
        comp = self.comp("owner")
        lut = comp.create("tableDAT", "lut")
        lut.appendRow(["old"])
        rows = [{"owner": "tables/lut", "parameter": "rows", "style": "Table", "mode": "CONSTANT",
                 "constant": '[["new"]]', "expression": "", "bind": ""},
                {"owner": "tables/zz", "parameter": "rows", "style": "Table", "mode": "CONSTANT",
                 "constant": '[["x"]]', "expression": "", "bind": ""}]
        transaction = TableTransaction(comp, rows)
        with self.assertRaises(PresetError):
            transaction.begin()  # no preflight: the missing table raises after lut was written
        self.assertEqual([[c.val for c in r] for r in lut.rows()], [["new"]])
        transaction.rollback()
        self.assertEqual([[c.val for c in r] for r in lut.rows()], [["old"]])


if __name__ == "__main__":
    unittest.main()
