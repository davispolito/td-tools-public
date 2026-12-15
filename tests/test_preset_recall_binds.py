"""Task 0054: recall writes through binds, owner-relative operator references, write hook.

Mock-runtime coverage of presets 0.6.2. The mock models what the task's TD
probes showed: an operator assigned to an OP parameter is stored as path text,
writing through a bind switches an expression master to constant mode, and a
bound parameter reads its master. The live replay is ``verify_0054_presets.py``.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from td_tools import BaseEXT, ParTemplate, PresetMixin, SeqTemplate
from td_tools.presets import PresetError, PresetLibrary
from td_tools.presets.protocol import (OP_STYLES, ParameterAdapter, ParameterTransaction, bind_root,
                                       is_op_reference, parameter_record, reference_path,
                                       resolve_reference)
from td_tools.td_mock import COMP, OP, Par, ParMode

FACADE_BIND = "parent().par.Kickshape"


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


class Owner(PresetMixin, BaseEXT):
    """Generic owner: kind, children, adapters and an optional write hook per test."""

    presetKind = "drum"

    def __init__(self, owner: COMP, library: Path, *, kind: str | None = None,
                 children: dict[str, COMP] | None = None, adapters: list | None = None,
                 hook=None) -> None:
        if kind is not None:
            self.presetKind = kind
        self.children = dict(children or {})
        # Every owner gets an (unarmed) failure adapter, so presets of all owners
        # carry its record and a later failure can be forced on any of them.
        self.adapters = list(adapters) if adapters is not None else [ArmedFailure()]
        self.hook = hook
        self.hook_calls: list[tuple] = []
        BaseEXT.__init__(self, owner, par_callback_on=False, defer_ready=False)
        PresetMixin.__init__(self, owner, library_file=str(library))

    def presetChildren(self) -> dict[str, COMP]:
        return dict(self.children)

    def presetAdapters(self) -> list:
        return list(self.adapters)

    def presetWriteParameter(self, par, value, record):
        self.hook_calls.append((par.name, value, dict(record)))
        if self.hook is not None:
            return self.hook(par, value, record)
        return super().presetWriteParameter(par, value, record)


def build_drum(parent: COMP, name: str) -> COMP:
    """A drum COMP: Gain, a CHOP-reference Usershape, and anim/{scurve_vel,scurve_alt}."""
    drum = parent.create("baseCOMP", name)
    page = drum.appendCustomPage("Drum")
    ParTemplate("Gain", par_type="Float", default=0.5, help="Level.").createPar(page)
    ParTemplate("Usershape", par_type="CHOP", default="", help="Curve source.").createPar(page)
    anim = drum.create("baseCOMP", "anim")
    anim.create("constantCHOP", "scurve_vel")
    anim.create("constantCHOP", "scurve_alt")
    return drum


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        folder = patch("td_tools.td_mock.project.folder", self.temp.name, create=True)
        folder.start()
        self.addCleanup(folder.stop)
        self.library = Path(self.temp.name) / "lib.json"
        self.root = COMP("project1")

    def solo(self, **options) -> tuple[COMP, Owner]:
        """A standalone drum whose Usershape names its own anim/scurve_alt."""
        drum = build_drum(self.root, "drum_solo")
        drum.par.Usershape.val = drum.op("anim/scurve_alt")
        return drum, Owner(drum, self.library, **options)

    def kit(self, *, facade_mode: str = "CONSTANT", master_type=Par, kick_options=None):
        """Volumes shape: the kit facade is the master; the kick's Usershape binds up to it."""
        kit = self.root.create("baseCOMP", "kit")
        kit.appendCustomPage("Kit")
        facade = master_type("Kickshape", "", style="CHOP", owner=kit, isCustom=True)
        kit._register_par(facade)
        kick = build_drum(kit, "kick")
        facade.val = kick.op("anim/scurve_vel")
        if facade_mode == "EXPRESSION":
            facade.expr = "me.op('kick/anim/scurve_vel')"
            facade.mode = ParMode.EXPRESSION
        usershape = kick.par.Usershape
        usershape.bindExpr = FACADE_BIND
        usershape.bindMaster = facade
        usershape.mode = ParMode.BIND
        failure = ArmedFailure()
        options = dict(kick_options or {})
        options.setdefault("adapters", [failure])
        kick_ext = Owner(kick, self.library, **options)
        kit_ext = Owner(kit, self.library, kind="kit", children={"kick": kick})
        return kit, kick, kit_ext, kick_ext, failure

    @staticmethod
    def records(library: Path, preset_id: str) -> dict[tuple[str, str], dict]:
        return {(r["owner"], r["parameter"]): r for r in PresetLibrary(library).get(preset_id)["records"]}


class MockReferenceModelTests(Case):
    """The mock behaves like the task's TD probes (TD 2025.33230)."""

    def test_op_parameter_text_eval_and_mode_switch(self) -> None:
        drum = build_drum(self.root, "drum")
        page = drum.appendCustomPage("Families")
        for append, style in (("appendOP", "OP"), ("appendPOP", "POP"), ("appendOBJ", "Object"),
                              ("appendPanelCOMP", "PanelCOMP")):
            par = getattr(page, append)("Ref" + style.lower())
            self.assertEqual((par.style, par.isOP), (style, True))
        usershape = drum.par.Usershape
        usershape.val = drum.op("anim/scurve_vel")
        self.assertEqual(usershape.val, "./anim/scurve_vel")
        self.assertIs(usershape.eval(), drum.op("anim/scurve_vel"))
        usershape.val = "drum/anim/scurve_alt"  # bare text resolves from the drum's network
        self.assertIs(usershape.eval(), drum.op("anim/scurve_alt"))
        self.assertIs(self.root.op("/project1/drum/anim"), drum.op("anim"))
        self.assertIs(drum.op(".."), self.root)
        self.assertIsNone(drum.op("/elsewhere/drum"))
        drum.par.Gain.expr = "0.25"
        drum.par.Gain.mode = ParMode.EXPRESSION
        drum.par.Gain.val = 0.7
        self.assertEqual((drum.par.Gain.mode, drum.par.Gain.expr), (ParMode.CONSTANT, "0.25"))


class OperatorReferenceCaptureTests(Case):
    def test_reference_styles_and_paths(self) -> None:
        self.assertTrue({"OP", "COMP", "CHOP", "TOP", "SOP", "DAT", "MAT", "POP", "Object",
                         "PanelCOMP"} <= OP_STYLES)
        drum, _ext = self.solo()
        self.assertTrue(is_op_reference(drum.par.Usershape))
        self.assertFalse(is_op_reference(drum.par.Gain))
        shared = self.root.create("baseCOMP", "shared")
        lut = shared.create("tableDAT", "lut")
        self.assertEqual(reference_path(drum.op("anim/scurve_vel"), drum), "anim/scurve_vel")
        self.assertEqual(reference_path(lut, drum), "../shared/lut")
        self.assertEqual(reference_path(drum, drum), ".")
        self.assertIs(resolve_reference("../shared/lut", drum), lut)
        self.assertIs(resolve_reference(lut.path, drum), lut)
        self.assertIs(resolve_reference(".", drum), drum)
        self.assertIsNone(resolve_reference("", drum))
        self.assertIsNone(resolve_reference("anim/missing", drum))

    def test_capture_is_owner_relative_in_constant_and_bind_mode(self) -> None:
        drum, ext = self.solo()
        self.assertEqual(drum.par.Usershape.val, "./anim/scurve_alt")  # TD-style stored text
        records = {r["parameter"]: r for r in ext.CapturePreset()["records"]}
        self.assertEqual(records["Usershape"]["constant"], "anim/scurve_alt")
        self.assertEqual(records["Usershape"]["mode"], "CONSTANT")
        _kit, _kick, kit_ext, kick_ext, _failure = self.kit()
        bound = {r["parameter"]: r for r in kick_ext.CapturePreset()["records"]}["Usershape"]
        # 0.6.1 recorded str(op) here: the absolute path.
        self.assertEqual((bound["mode"], bound["constant"], bound["bind"]),
                         ("BIND", "anim/scurve_vel", FACADE_BIND))
        kit_records = {r["parameter"]: r for r in kit_ext.CapturePreset()["records"] if r["owner"] == "."}
        self.assertEqual(kit_records["Kickshape"]["constant"], "kick/anim/scurve_vel")

    def test_empty_sibling_and_dangling_references(self) -> None:
        drum, _ext = self.solo()
        drum.par.Usershape.val = ""
        self.assertEqual(parameter_record(drum.par.Usershape)["constant"], "")
        shared = self.root.create("baseCOMP", "shared")
        drum.par.Usershape.val = shared.create("tableDAT", "lut")
        self.assertEqual(parameter_record(drum.par.Usershape, reference_owner=drum)["constant"],
                         "../shared/lut")
        drum.par.Usershape.val = "nowhere/x"
        self.assertEqual(parameter_record(drum.par.Usershape)["constant"], "nowhere/x")

    def test_expression_mode_keeps_raw_text(self) -> None:
        drum, _ext = self.solo()
        drum.par.Usershape.expr = "me.op('anim/scurve_vel')"
        drum.par.Usershape.mode = ParMode.EXPRESSION
        record = parameter_record(drum.par.Usershape, reference_owner=drum)
        self.assertEqual((record["mode"], record["constant"], record["expression"]),
                         ("EXPRESSION", "./anim/scurve_alt", "me.op('anim/scurve_vel')"))


class OperatorReferenceRecallTests(Case):
    def test_recall_on_another_owner_resolves_to_that_owners_operator(self) -> None:
        solo, solo_ext = self.solo()
        preset_id = solo_ext.SavePresetAs("Alt")["preset_id"]
        other = build_drum(self.root, "drum_other")
        other_ext = Owner(other, self.library)
        result = other_ext.RecallPreset(preset_id)
        self.assertTrue(result["success"], result)
        self.assertIs(other.par.Usershape.eval(), other.op("anim/scurve_alt"))
        self.assertIs(solo.par.Usershape.eval(), solo.op("anim/scurve_alt"))
        self.assertEqual(other.par.Usershape.mode, ParMode.CONSTANT)
        self.assertFalse(other.par.Presetmodified.eval())

    def test_unresolved_path_fails_preflight_naming_parameter_and_path(self) -> None:
        solo, solo_ext = self.solo()
        preset_id = solo_ext.SavePresetAs("Alt")["preset_id"]
        bare = self.root.create("baseCOMP", "bare")
        page = bare.appendCustomPage("Drum")
        ParTemplate("Gain", par_type="Float", default=0.5, help="Level.").createPar(page)
        ParTemplate("Usershape", par_type="CHOP", default="", help="Curve source.").createPar(page)
        bare_ext = Owner(bare, self.library)
        bare.par.Gain.val = 0.9
        result = bare_ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("Usershape", result["error"])
        self.assertIn("'anim/scurve_alt' does not resolve from /project1/bare", result["error"])
        self.assertEqual(bare.par.Gain.val, 0.9)

    def test_old_absolute_record_still_recalls(self) -> None:
        solo, solo_ext = self.solo()
        preset_id = solo_ext.SavePresetAs("Alt")["preset_id"]
        library = PresetLibrary(self.library)
        saved = library.get(preset_id)
        legacy = [dict(r, constant="/project1/drum_solo/anim/scurve_vel") if r["parameter"] == "Usershape"
                  else r for r in saved["records"]]
        library.save(preset_id, 1, legacy, saved["selection"])
        other = build_drum(self.root, "drum_other")
        other_ext = Owner(other, self.library)
        self.assertTrue(other_ext.RecallPreset(preset_id)["success"])
        # The absolute path resolves as-is (the operator it names).
        self.assertIs(other.par.Usershape.eval(), solo.op("anim/scurve_vel"))

    def test_sequence_block_references_are_owner_relative_and_roll_back(self) -> None:
        def owner(name: str) -> COMP:
            comp = self.root.create("baseCOMP", name)
            page = comp.appendCustomPage("Seq")
            SeqTemplate("Src", [ParTemplate("Ref", par_type="CHOP", default="", help="x")],
                        help="Sources.", numBlocks=1).createPar(page)
            sources = comp.create("baseCOMP", "sources")
            for chop in ("a", "b"):
                sources.create("constantCHOP", chop)
            return comp

        first, second = owner("first"), owner("second")
        first.seq.Src.numBlocks = 2
        first.par.Src0ref.val = first.op("sources/a")
        first.par.Src1ref.val = first.op("sources/b")
        records = ParameterAdapter(None).capture(first)
        refs = {r["parameter"]: r["constant"] for r in records if r["style"] == "CHOP"}
        self.assertEqual(refs, {"Src0ref": "sources/a", "Src1ref": "sources/b"})
        second.par.Src0ref.val = second.op("sources/b")
        transaction = ParameterAdapter(None).transaction(second, records, source_path=first.path)
        transaction.preflight()
        transaction.begin()
        self.assertEqual(second.seq.Src.numBlocks, 2)
        self.assertIs(second.par.Src0ref.eval(), second.op("sources/a"))
        self.assertIs(second.par.Src1ref.eval(), second.op("sources/b"))
        transaction.verify()
        transaction.rollback()
        self.assertEqual(second.seq.Src.numBlocks, 1)
        self.assertEqual(second.par.Src0ref.val, "./sources/b")

    def test_target_adapter_references_are_relative_to_the_owner(self) -> None:
        def owner(name: str) -> tuple[COMP, OP]:
            comp = self.root.create("baseCOMP", name)
            comp.appendCustomPage("S")
            sources = comp.create("baseCOMP", "curve_sources")
            sources.create("constantCHOP", "src_a")
            sources.create("constantCHOP", "src_b")
            select = sources.create("selectCHOP", "select1")
            select.par.add("chop", Par("chop", "", style="CHOP", owner=select))
            return comp, select

        first, first_select = owner("first")
        second, second_select = owner("second")
        first_select.par.chop.val = first.op("curve_sources/src_b")
        adapter = ParameterAdapter(["chop"], name="select", target="curve_sources/select1")
        records = adapter.capture(first)
        self.assertEqual(records[0]["constant"], "curve_sources/src_b")
        transaction = adapter.transaction(second, records, source_path=first.path)
        transaction.preflight()
        transaction.begin()
        self.assertIs(second_select.par.chop.eval(), second.op("curve_sources/src_b"))
        transaction.verify()


class RecallThroughBindTests(Case):
    def test_constant_record_onto_bound_receiver_updates_master_and_keeps_bind(self) -> None:
        solo, solo_ext = self.solo()
        solo.par.Gain.val = 0.3
        preset_id = solo_ext.SavePresetAs("Alt")["preset_id"]
        kit, kick, _kit_ext, kick_ext, _failure = self.kit()
        result = kick_ext.RecallPreset(preset_id)
        self.assertTrue(result["success"], result)
        usershape = kick.par.Usershape
        self.assertEqual((usershape.mode, usershape.bindExpr), (ParMode.BIND, FACADE_BIND))
        self.assertIs(usershape.bindMaster, kit.par.Kickshape)
        # The kit facade now names the receiving drum's own operator, not the solo drum's.
        self.assertIs(kit.par.Kickshape.eval(), kick.op("anim/scurve_alt"))
        self.assertEqual(kit.par.Kickshape.val, "./kick/anim/scurve_alt")
        self.assertIs(usershape.eval(), kick.op("anim/scurve_alt"))
        self.assertEqual(kick.par.Gain.val, 0.3)
        self.assertIs(solo.par.Usershape.eval(), solo.op("anim/scurve_alt"))

    def test_forced_failure_rolls_back_the_master(self) -> None:
        _solo, solo_ext = self.solo()
        preset_id = solo_ext.SavePresetAs("Alt")["preset_id"]
        kit, kick, _kit_ext, kick_ext, failure = self.kit()
        failure.armed = True
        failure.probe = lambda: kit.par.Kickshape.eval()
        result = kick_ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("injected verify failure", result["error"])
        self.assertEqual(failure.seen, [kick.op("anim/scurve_alt")])  # written before the failure
        self.assertIs(kit.par.Kickshape.eval(), kick.op("anim/scurve_vel"))
        self.assertEqual(kit.par.Kickshape.val, "./kick/anim/scurve_vel")
        self.assertEqual((kick.par.Usershape.mode, kick.par.Usershape.bindExpr), (ParMode.BIND, FACADE_BIND))
        self.assertNotIn("rollback failed", kick.par.Presetstatus.eval())

    def test_expression_master_is_restored_by_rollback_and_left_alone_when_equal(self) -> None:
        _solo, solo_ext = self.solo()
        alt_id = solo_ext.SavePresetAs("Alt")["preset_id"]
        kit, kick, _kit_ext, kick_ext, failure = self.kit(facade_mode="EXPRESSION")
        facade = kit.par.Kickshape
        failure.armed = True
        failure.probe = lambda: (facade.mode, facade.eval())
        self.assertFalse(kick_ext.RecallPreset(alt_id)["success"])
        # The write switched the expression master to constant (as TD does); rollback restored it.
        self.assertEqual(failure.seen, [(ParMode.CONSTANT, kick.op("anim/scurve_alt"))])
        self.assertEqual((facade.mode, facade.expr), (ParMode.EXPRESSION, "me.op('kick/anim/scurve_vel')"))
        self.assertEqual(facade.val, "./kick/anim/scurve_vel")
        # A recall whose value the master already yields writes nothing to it.
        failure.armed = False
        failure.probe = None
        solo = self.root.op("drum_solo")
        solo.par.Usershape.val = solo.op("anim/scurve_vel")
        vel_id = solo_ext.SavePresetAs("Vel")["preset_id"]
        self.assertTrue(kick_ext.RecallPreset(vel_id)["success"])
        self.assertEqual((facade.mode, facade.expr), (ParMode.EXPRESSION, "me.op('kick/anim/scurve_vel')"))

    def test_two_hop_chain_writes_the_root_and_keeps_both_binds(self) -> None:
        kit, kick, _kit_ext, _kick_ext, _failure = self.kit()
        anim = kick.op("anim")
        anim.appendCustomPage("A")
        inner = Par("Usershape", "", style="CHOP", owner=anim, isCustom=True)
        anim._register_par(inner)
        inner.bindExpr = "parent().par.Usershape"
        inner.bindMaster = kick.par.Usershape
        inner.mode = ParMode.BIND
        self.assertIs(bind_root(inner), kit.par.Kickshape)
        record = {"owner": ".", "parameter": "Usershape", "style": "CHOP", "mode": "CONSTANT",
                  "constant": "../anim/scurve_alt", "expression": "", "bind": ""}
        transaction = ParameterTransaction(anim, [record])
        transaction.preflight()
        transaction.begin()
        self.assertEqual(kit.par.Kickshape.val, "./kick/anim/scurve_alt")
        self.assertEqual((inner.mode, kick.par.Usershape.mode), (ParMode.BIND, ParMode.BIND))
        transaction.verify()
        transaction.rollback()
        self.assertEqual(kit.par.Kickshape.val, "./kick/anim/scurve_vel")

    def test_expression_record_onto_bound_receiver(self) -> None:
        kit, kick, _kit_ext, _kick_ext, _failure = self.kit(facade_mode="EXPRESSION")
        expr = {"owner": ".", "parameter": "Usershape", "style": "CHOP", "mode": "EXPRESSION",
                "constant": "", "expression": "me.op('anim/scurve_alt')", "bind": ""}
        transaction = ParameterTransaction(kick, [expr], source_path=kick.path)
        with self.assertRaisesRegex(PresetError, "Usershape: an expression cannot be written through a bind"):
            transaction.preflight()
        # The bind root already holds the same expression text: accepted, nothing written.
        same = dict(expr, expression="me.op('kick/anim/scurve_vel')")
        transaction = ParameterTransaction(kick, [same], source_path="/elsewhere")
        transaction.preflight()
        transaction.begin()
        transaction.verify()
        self.assertEqual((kick.par.Usershape.mode, kick.par.Usershape.bindExpr), (ParMode.BIND, FACADE_BIND))
        self.assertEqual(kit.par.Kickshape.mode, ParMode.EXPRESSION)

    def test_expression_record_failure_through_recall_writes_nothing(self) -> None:
        kit, kick, _kit_ext, kick_ext, _failure = self.kit()
        library = PresetLibrary(self.library)
        records = [r for r in kick_ext.CapturePreset()["records"]]
        records = [dict(r, mode="EXPRESSION", expression="me.op('anim/scurve_alt')", bind="", constant="")
                   if r["parameter"] == "Usershape" else dict(r, constant=0.9) if r["parameter"] == "Gain"
                   else r for r in records]
        preset_id = library.save_as("Expr", "drum", records, {"kind": "drum", "source_path": kick.path})
        result = kick_ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("Usershape: an expression cannot be written through a bind", result["error"])
        self.assertEqual(kick.par.Gain.val, 0.5)
        self.assertEqual(kit.par.Kickshape.val, "./kick/anim/scurve_vel")

    def test_bind_record_cross_owner_becomes_constant_same_owner_restores_bind(self) -> None:
        _kit, kick, _kit_ext, kick_ext, _failure = self.kit()
        kick.par.Usershape.bindMaster.val = kick.op("anim/scurve_alt")
        preset_id = kick_ext.SavePresetAs("Bound")["preset_id"]
        record = self.records(self.library, preset_id)[(".", "Usershape")]
        self.assertEqual((record["mode"], record["constant"]), ("BIND", "anim/scurve_alt"))
        other = build_drum(self.root, "drum_other")
        other_ext = Owner(other, self.library)
        result = other_ext.RecallPreset(preset_id)
        self.assertTrue(result["success"], result)
        usershape = other.par.Usershape
        # Never transplanted: no bind text, constant mode, the value resolved on this owner.
        self.assertEqual((usershape.mode, usershape.bindExpr), (ParMode.CONSTANT, ""))
        self.assertIs(usershape.eval(), other.op("anim/scurve_alt"))
        self.assertTrue(other.par.Presetmodified.eval())  # mode differs from the saved bind
        # Same owner, receiver unbound since: the bind is restored as recorded.
        facade = kick.par.Usershape.bindMaster
        kick.par.Usershape.mode = ParMode.CONSTANT
        kick.par.Usershape.bindExpr = ""
        facade.val = kick.op("anim/scurve_vel")
        result = kick_ext.RecallPreset(preset_id)
        self.assertTrue(result["success"], result)
        self.assertEqual((kick.par.Usershape.mode, kick.par.Usershape.bindExpr), (ParMode.BIND, FACADE_BIND))
        self.assertIs(facade.eval(), kick.op("anim/scurve_alt"))
        self.assertFalse(kick.par.Presetmodified.eval())

    def test_bind_record_from_another_owner_onto_bound_receiver_writes_through(self) -> None:
        # 0.6.1 failed preflight here unless the receiver held the same bind text.
        kit, kick, _kit_ext, kick_ext, _failure = self.kit()
        other = self.root.create("baseCOMP", "other")
        page = other.appendCustomPage("S")
        ParTemplate("Gain", par_type="Float", default=0.0, help="x").createPar(page)
        master = Par("Level", 0.0, style="Float", owner=other, isCustom=True)
        other._register_par(master)
        kick.par.Gain.mode = ParMode.BIND
        kick.par.Gain.bindExpr = "op('/project1/other').par.Level"
        kick.par.Gain.bindMaster = master
        record = {"owner": ".", "parameter": "Gain", "style": "Float", "mode": "BIND", "constant": 0.75,
                  "expression": "", "bind": "parent().par.Somewhere"}
        transaction = ParameterTransaction(kick, [record], source_path="/project1/drum_solo")
        transaction.preflight()
        transaction.begin()
        transaction.verify()
        self.assertEqual(master.val, 0.75)
        self.assertEqual(kick.par.Gain.bindExpr, "op('/project1/other').par.Level")

    def test_verify_reads_back_through_the_bind(self) -> None:
        _solo, solo_ext = self.solo()
        preset_id = solo_ext.SavePresetAs("Alt")["preset_id"]
        kit, kick, _kit_ext, kick_ext, _failure = self.kit(
            kick_options={"hook": lambda par, value, record: par.name == "Usershape"})
        result = kick_ext.RecallPreset(preset_id)
        # The hook claimed the write but wrote nothing: readback through the bind fails.
        self.assertFalse(result["success"])
        self.assertIn("Usershape did not read back the recalled value through its bind", result["error"])
        self.assertIs(kit.par.Kickshape.eval(), kick.op("anim/scurve_vel"))

    def test_kit_recall_keeps_facade_expression_and_round_trips(self) -> None:
        kit, kick, kit_ext, _kick_ext, _failure = self.kit(facade_mode="EXPRESSION")
        preset_id = kit_ext.SavePresetAs("Kit")["preset_id"]
        records = self.records(self.library, preset_id)
        self.assertEqual(records[(".", "Kickshape")]["mode"], "EXPRESSION")
        self.assertEqual(records[("child/kick", "Usershape")]["constant"], "anim/scurve_vel")
        kick.par.Gain.val = 0.1
        result = kit_ext.RecallPreset(preset_id)
        self.assertTrue(result["success"], result)
        self.assertEqual((kit.par.Kickshape.mode, kit.par.Kickshape.expr),
                         (ParMode.EXPRESSION, "me.op('kick/anim/scurve_vel')"))
        self.assertEqual(kick.par.Usershape.mode, ParMode.BIND)
        self.assertFalse(kit.par.Presetmodified.eval())


class WriteHookTests(Case):
    def test_default_hook_is_false_and_sees_every_parameter_once(self) -> None:
        solo, solo_ext = self.solo()
        solo.par.Gain.val = 0.3
        preset_id = solo_ext.SavePresetAs("Alt")["preset_id"]
        other = build_drum(self.root, "drum_other")
        other_ext = Owner(other, self.library)
        self.assertIs(PresetMixin.presetWriteParameter(other_ext, other.par.Gain, 0.3, {}), False)
        self.assertTrue(other_ext.RecallPreset(preset_id)["success"])
        calls = {name: (value, record) for name, value, record in other_ext.hook_calls}
        self.assertEqual(sorted(name for name, _value, _record in other_ext.hook_calls), ["Gain", "Usershape"])
        self.assertEqual(calls["Gain"][0], 0.3)
        # The decoded value: the operator resolved on the receiving owner.
        self.assertIs(calls["Usershape"][0], other.op("anim/scurve_alt"))
        self.assertEqual(calls["Usershape"][1]["constant"], "anim/scurve_alt")
        self.assertEqual(other.par.Gain.val, 0.3)

    def test_true_skips_the_default_write_and_verify_still_applies(self) -> None:
        solo, solo_ext = self.solo()
        solo.par.Gain.val = 0.3
        preset_id = solo_ext.SavePresetAs("Alt")["preset_id"]
        other = build_drum(self.root, "drum_other")
        written: list = []

        def hook(par, value, record):
            if par.name != "Gain":
                return False
            written.append(value)
            par.val = value  # the owner's own write
            return True

        other_ext = Owner(other, self.library, hook=hook)
        self.assertTrue(other_ext.RecallPreset(preset_id)["success"])
        self.assertEqual(written, [0.3])
        self.assertEqual(other.par.Gain.val, 0.3)
        # Claiming the write without writing fails readback and rolls back.
        other.par.Gain.val = 0.8
        other_ext.hook = lambda par, value, record: True
        result = other_ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("did not read back", result["error"])
        self.assertEqual(other.par.Gain.val, 0.8)

    def test_hook_writing_an_expression_root_is_rolled_back(self) -> None:
        """Volumes: the kit facade stays an OP-valued expression; the hook re-points it."""
        def hook(par, value, record):
            root = bind_root(par)
            if par.name != "Usershape" or root is None:
                return False
            path = reference_path(value, root.owner)
            root.expr = f"me.op({path!r})"
            root.val = value  # the mock does not evaluate expressions
            root.mode = ParMode.EXPRESSION
            return True

        _solo, solo_ext = self.solo()
        preset_id = solo_ext.SavePresetAs("Alt")["preset_id"]
        kit, kick, _kit_ext, kick_ext, failure = self.kit(facade_mode="EXPRESSION",
                                                           kick_options={"hook": hook})
        facade = kit.par.Kickshape
        failure.armed = True
        failure.probe = lambda: (facade.mode, facade.expr)
        self.assertFalse(kick_ext.RecallPreset(preset_id)["success"])
        self.assertEqual(failure.seen, [(ParMode.EXPRESSION, "me.op('kick/anim/scurve_alt')")])
        self.assertEqual((facade.mode, facade.expr, facade.val),
                         (ParMode.EXPRESSION, "me.op('kick/anim/scurve_vel')", "./kick/anim/scurve_vel"))
        failure.armed = False
        self.assertTrue(kick_ext.RecallPreset(preset_id)["success"])
        self.assertEqual((facade.mode, facade.expr), (ParMode.EXPRESSION, "me.op('kick/anim/scurve_alt')"))
        self.assertEqual(kick.par.Usershape.mode, ParMode.BIND)

    def test_hook_must_return_a_bool(self) -> None:
        _solo, solo_ext = self.solo()
        preset_id = solo_ext.SavePresetAs("Alt")["preset_id"]
        other = build_drum(self.root, "drum_other")
        other.par.Gain.val = 0.8
        other_ext = Owner(other, self.library, hook=lambda par, value, record: None)
        result = other_ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("presetWriteParameter returned None; return True or False", result["error"])
        self.assertEqual(other.par.Gain.val, 0.8)

    def test_hook_reaches_target_adapter_writes(self) -> None:
        comp = self.root.create("baseCOMP", "owner")
        comp.appendCustomPage("S")
        sources = comp.create("baseCOMP", "curve_sources")
        chop = sources.create("constantCHOP", "c")
        chop.par.add("value0", Par("value0", 0.0, style="Float", owner=chop))
        adapter = ParameterAdapter(["value0"], name="c", target="curve_sources/c")
        ext = Owner(comp, self.library, kind="anim", adapters=[adapter])
        chop.par.value0.val = 2.5
        preset_id = ext.SavePresetAs("C")["preset_id"]
        chop.par.value0.val = 0.0
        self.assertTrue(ext.RecallPreset(preset_id)["success"])
        self.assertIn(("value0", 2.5), [(name, value) for name, value, _record in ext.hook_calls])
        self.assertEqual(chop.par.value0.val, 2.5)


if __name__ == "__main__":
    unittest.main()
