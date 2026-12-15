"""Task 0049: presetPrepare (structure before state) and target ParameterAdapter.

The mock ``run()`` is a no-op, so deferred prepare polls are driven explicitly
with ``_presetContinueRecall()``. Live frame timing is the replay script's job
(``verify_0049_presets.py``).
"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from td_tools import BaseEXT, ParTemplate, PresetMixin, SeqTemplate
from td_tools.presets import PresetError, PresetLibrary, TableAdapter, ValidationError
from td_tools.presets.protocol import ParameterAdapter
from td_tools.td_mock import COMP, OP, Par, ParMode


def add_pars(comp: COMP, names: list[str], page: str = "S") -> None:
    target = comp.appendCustomPage(page)
    for name in names:
        ParTemplate(name, par_type="Float", default=0.0, help="Preset test value.").createPar(target)


class Owner(PresetMixin, BaseEXT):
    """Owner whose prepare hook is a per-test callable and records every context."""

    presetKind = "unit"

    def __init__(self, owner: COMP, library: Path, *, kind: str | None = None,
                 children: dict[str, COMP] | None = None, adapters: list | None = None,
                 prepare=None) -> None:
        if kind is not None:
            self.presetKind = kind
        self.children = dict(children or {})
        self.adapters = list(adapters or [])
        self.prepare = prepare
        self.contexts: list[dict] = []
        self.mismatches: list[tuple[dict, dict]] = []
        BaseEXT.__init__(self, owner, par_callback_on=False, defer_ready=False)
        PresetMixin.__init__(self, owner, library_file=str(library))

    def presetChildren(self) -> dict[str, COMP]:
        return dict(self.children)

    def presetAdapters(self) -> list:
        return list(self.adapters)

    def presetPrepare(self, context: dict) -> bool:
        self.contexts.append(context)
        return True if self.prepare is None else self.prepare(self, context)

    def onPresetChildrenMismatch(self, expected, actual) -> None:
        self.mismatches.append((expected, actual))


class PlainOwner(PresetMixin, BaseEXT):
    """Owner that does not override presetPrepare (0.5.1 behaviour)."""

    presetKind = "plain"

    def __init__(self, owner: COMP, library: Path) -> None:
        BaseEXT.__init__(self, owner, par_callback_on=False, defer_ready=False)
        PresetMixin.__init__(self, owner, library_file=str(library))


class RecordingAdapter:
    """Logs every transaction step; ``transactions`` stays empty until a recall builds one."""

    name = "extra"

    def __init__(self, *, fail_on: str | None = None) -> None:
        self.fail_on = fail_on
        self.log: list[str] = []
        self.transactions: list[object] = []

    def capture(self, owner):
        return [{"owner": self.name, "parameter": "Marker", "style": "Str", "mode": "CONSTANT",
                 "constant": "x", "expression": "", "bind": ""}]

    def transaction(self, owner, records, *, source_path=None):
        adapter = self

        class Txn:
            def _step(self, name):
                adapter.log.append(name)
                if adapter.fail_on == name:
                    raise PresetError(f"injected {name} failure")

            def preflight(self): self._step("preflight")
            def begin(self): self._step("begin")
            def ready(self): return True
            def verify(self): self._step("verify")
            def rollback(self): self._step("rollback")
            def commit(self): self._step("commit")
            def release(self): self._step("release")

        txn = Txn()
        self.transactions.append(txn)
        return txn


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


# -- presetPrepare -------------------------------------------------------------


class PrepareSingleOwnerTests(Case):
    def drum(self, prepare=None, adapters=None) -> tuple[COMP, Owner, str]:
        comp = self.comp("drum")
        add_pars(comp, ["Gain"])
        ext = Owner(comp, self.library, kind="drum", prepare=prepare, adapters=adapters)
        comp.par.Gain.val = 0.25
        preset_id = ext.SavePresetAs("A")["preset_id"]
        comp.par.Gain.val = 0.9
        return comp, ext, preset_id

    def test_default_hook_keeps_the_0_5_1_synchronous_result(self) -> None:
        comp = self.comp("plain")
        add_pars(comp, ["Gain"])
        ext = PlainOwner(comp, self.library)
        self.assertTrue(ext.presetPrepare({}))
        comp.par.Gain.val = 0.25
        preset_id = ext.SavePresetAs("A")["preset_id"]
        comp.par.Gain.val = 0.9
        result = ext.RecallPreset(preset_id)
        self.assertEqual(result, {"success": True, "action": "recall", "pending": False,
                                  "preset_id": preset_id, "revision": 1})
        self.assertEqual(comp.par.Gain.val, 0.25)
        self.assertIsNone(ext._preset_pending_recall)
        self.assertFalse(ext._preset_busy)

    def test_ready_on_first_poll_is_synchronous(self) -> None:
        comp, ext, preset_id = self.drum(prepare=lambda ext, ctx: True)
        result = ext.RecallPreset(preset_id)
        self.assertEqual(result, {"success": True, "action": "recall", "pending": False,
                                  "preset_id": preset_id, "revision": 1})
        self.assertEqual(comp.par.Gain.val, 0.25)
        self.assertEqual(len(ext.contexts), 1)
        context = ext.contexts[0]
        self.assertEqual(set(context), {"preset_id", "name", "records", "selection", "children", "frames"})
        self.assertEqual((context["preset_id"], context["name"], context["frames"]), (preset_id, "A", 0))
        self.assertEqual(context["records"], PresetLibrary(self.library).get(preset_id)["records"])
        self.assertEqual(context["selection"]["kind"], "drum")
        self.assertEqual(context["children"], [])
        self.assertFalse(ext._preset_busy)

    def test_deferred_ready_over_several_polls_writes_nothing_until_ready(self) -> None:
        adapter = RecordingAdapter()
        comp, ext, preset_id = self.drum(prepare=lambda ext, ctx: ctx["frames"] >= 3, adapters=[adapter])
        result = ext.RecallPreset(preset_id)
        self.assertEqual(result, {"success": True, "action": "recall", "pending": True, "phase": "prepare",
                                  "preset_id": preset_id, "revision": 1})
        self.assertEqual(comp.par.Presetstatus.eval(), "Preparing A…")
        self.assertTrue(ext._preset_busy)
        self.assertEqual(ext.RefreshPresetStatus(), {"ready": False, "busy": True})
        self.assertEqual(ext.SavePresetAs("other"), {"success": False, "error": "Preset owner is busy"})
        for _ in range(2):
            self.assertEqual(ext._presetContinueRecall()["phase"], "prepare")
            self.assertEqual(comp.par.Gain.val, 0.9)
            self.assertEqual(adapter.transactions, [])
        final = ext._presetContinueRecall()
        self.assertEqual(final, {"success": True, "action": "recall", "pending": False,
                                 "preset_id": preset_id, "revision": 1})
        self.assertEqual([c["frames"] for c in ext.contexts], [0, 1, 2, 3])
        self.assertEqual(comp.par.Gain.val, 0.25)
        self.assertEqual(adapter.log, ["preflight", "begin", "verify", "commit", "release"])
        self.assertFalse(ext._preset_busy)
        self.assertIsNone(ext._preset_pending_recall)
        self.assertEqual(comp.par.Presetstatus.eval(), "Matches saved preset")
        self.assertIsNone(ext._presetContinueRecall())

    def test_hook_is_polled_every_frame_and_starts_work_once(self) -> None:
        class Builder:
            """A well-behaved hook: start the structural work once, then report readiness."""

            def __init__(self) -> None:
                self.calls = 0
                self.starts = 0
                self.done_at: int | None = None

            def __call__(self, ext, context) -> bool:
                self.calls += 1
                if self.done_at is None:
                    self.starts += 1
                    self.done_at = context["frames"] + 2
                return context["frames"] >= self.done_at

        builder = Builder()
        comp, ext, preset_id = self.drum(prepare=builder)
        self.assertTrue(ext.RecallPreset(preset_id)["pending"])
        self.assertTrue(ext._presetContinueRecall()["pending"])
        self.assertFalse(ext._presetContinueRecall()["pending"])
        self.assertEqual((builder.calls, builder.starts), (3, 1))
        self.assertEqual(comp.par.Gain.val, 0.25)

    def test_timeout_fails_before_any_transaction(self) -> None:
        adapter = RecordingAdapter()
        comp, ext, preset_id = self.drum(prepare=lambda ext, ctx: False, adapters=[adapter])
        ext.RECALL_PREPARE_FRAMES = 2
        self.assertTrue(ext.RecallPreset(preset_id)["pending"])
        self.assertTrue(ext._presetContinueRecall()["pending"])
        result = ext._presetContinueRecall()
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "/project1/drum did not finish preparing")
        self.assertEqual(comp.par.Presetstatus.eval(), "recall failed: /project1/drum did not finish preparing")
        self.assertEqual(len(ext.contexts), 3)
        self.assertEqual(adapter.transactions, [])
        self.assertEqual(comp.par.Gain.val, 0.9)
        self.assertFalse(ext._preset_busy)
        self.assertIsNone(ext._preset_pending_recall)
        self.assertTrue(ext.SavePreset()["success"])

    def test_default_timeout_constant(self) -> None:
        self.assertEqual(PresetMixin.RECALL_PREPARE_FRAMES, 1200)
        self.assertEqual(PresetMixin.RECALL_SETTLE_FRAMES, 1200)

    def test_exception_fails_before_any_transaction(self) -> None:
        def boom(ext, context):
            raise RuntimeError("no curve sources")

        adapter = RecordingAdapter()
        comp, ext, preset_id = self.drum(prepare=boom, adapters=[adapter])
        result = ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "/project1/drum: presetPrepare raised RuntimeError: no curve sources")
        self.assertEqual(comp.par.Presetstatus.eval(),
                         "recall failed: /project1/drum: presetPrepare raised RuntimeError: no curve sources")
        self.assertEqual(adapter.transactions, [])
        self.assertEqual(comp.par.Gain.val, 0.9)
        self.assertFalse(ext._preset_busy)

    def test_non_bool_result_fails(self) -> None:
        comp, ext, preset_id = self.drum(prepare=lambda ext, ctx: None)
        result = ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("presetPrepare returned None", result["error"])
        self.assertEqual(comp.par.Gain.val, 0.9)
        self.assertFalse(ext._preset_busy)

    def test_failure_after_deferred_prepare_rolls_back_participants(self) -> None:
        adapter = RecordingAdapter(fail_on="verify")
        comp, ext, preset_id = self.drum(prepare=lambda ext, ctx: ctx["frames"] >= 1, adapters=[adapter])
        self.assertTrue(ext.RecallPreset(preset_id)["pending"])
        result = ext._presetContinueRecall()
        self.assertFalse(result["success"])
        self.assertIn("injected verify failure", result["error"])
        self.assertEqual(adapter.log, ["preflight", "begin", "verify", "rollback"])
        self.assertEqual(comp.par.Gain.val, 0.9)
        self.assertFalse(ext._preset_busy)


class PrepareTreeTests(Case):
    """kit → drum (kick) → anim, with a table adapter on anim."""

    def tree(self, *, kit_prepare=None, drum_prepare=None, anim_prepare=None):
        kit = self.comp("kit")
        kick = self.comp("kick", kit)
        anim = self.comp("anim", kick)
        add_pars(kit, ["Spread"])
        add_pars(kick, ["Gain"])
        add_pars(anim, ["Tx"])
        lut = anim.create("tableDAT", "lut")
        lut.appendRow(["a", "1"])
        self.anim_ext = Owner(anim, self.library, kind="anim", prepare=anim_prepare,
                              adapters=[TableAdapter(["lut"])])
        self.drum_ext = Owner(kick, self.library, kind="drum", children={"anim": anim}, prepare=drum_prepare)
        self.kit_ext = Owner(kit, self.library, kind="kit", children={"kick": kick}, prepare=kit_prepare)
        return kit, kick, anim

    def test_nested_walk_passes_relative_contexts_and_polls_every_owner(self) -> None:
        kit, kick, anim = self.tree(drum_prepare=lambda ext, ctx: ctx["frames"] >= 1)
        anim.par.Tx.val = 2.0
        kit_id = self.kit_ext.SavePresetAs("Kit")["preset_id"]
        anim.par.Tx.val = 0.0
        result = self.kit_ext.RecallPreset(kit_id)
        self.assertEqual(result["phase"], "prepare")
        # No short-circuit: every reachable owner was polled although drum was not ready.
        self.assertEqual([len(e.contexts) for e in (self.kit_ext, self.drum_ext, self.anim_ext)], [1, 1, 1])
        self.assertEqual(anim.par.Tx.val, 0.0)
        self.assertFalse(self.kit_ext._presetContinueRecall()["pending"])
        self.assertEqual([len(e.contexts) for e in (self.kit_ext, self.drum_ext, self.anim_ext)], [2, 2, 2])
        self.assertEqual(anim.par.Tx.val, 2.0)

        kit_ctx, drum_ctx, anim_ctx = (e.contexts[0] for e in (self.kit_ext, self.drum_ext, self.anim_ext))
        for ctx in (kit_ctx, drum_ctx, anim_ctx):
            self.assertEqual((ctx["preset_id"], ctx["name"], ctx["frames"]), (kit_id, "Kit", 0))
        self.assertEqual({r["owner"] for r in kit_ctx["records"]},
                         {".", "child/kick", "child/kick/child/anim", "child/kick/child/anim/tables/lut"})
        self.assertEqual({r["owner"] for r in drum_ctx["records"]},
                         {".", "child/anim", "child/anim/tables/lut"})
        self.assertEqual({(r["owner"], r["parameter"]) for r in anim_ctx["records"]},
                         {(".", "Tx"), ("tables/lut", "rows")})
        self.assertEqual(kit_ctx["selection"]["child/kick/child/anim.kind"], "anim")
        self.assertEqual(drum_ctx["selection"]["kind"], "drum")
        self.assertEqual(drum_ctx["selection"]["source_path"], "/project1/kit/kick")
        self.assertEqual(drum_ctx["selection"]["child/anim.kind"], "anim")
        self.assertNotIn("child/kick.kind", drum_ctx["selection"])
        self.assertEqual(anim_ctx["selection"]["source_path"], "/project1/kit/kick/anim")
        self.assertFalse(any(key.startswith("child/") for key in anim_ctx["selection"]))
        self.assertEqual([(c["child_key"], c["parent_key"]) for c in kit_ctx["children"]],
                         [("kick", ""), ("kick/anim", "kick")])
        self.assertEqual([(c["child_key"], c["parent_key"], c["kind"]) for c in drum_ctx["children"]],
                         [("anim", "", "anim")])
        self.assertEqual(anim_ctx["children"], [])
        self.assertEqual(self.drum_ext.contexts[1]["frames"], 1)

    def test_parent_prepare_creates_a_child_that_is_prepared_in_a_later_poll(self) -> None:
        kit = self.comp("kit")
        add_pars(kit, ["Spread"])
        library = self.library
        kick = self.comp("kick", kit)
        add_pars(kick, ["Gain"])
        snare = self.comp("snare", kit)
        add_pars(snare, ["Gain"])
        drums = {"kick": Owner(kick, library, kind="drum"), "snare": Owner(snare, library, kind="drum")}
        snare_contexts: list[dict] = []

        def kit_prepare(ext, context):
            wanted = {row["child_key"] for row in context["children"] if row["parent_key"] == ""}
            if "snare" in wanted and "snare" not in ext.children:
                comp = ext.ownerComp.create("baseCOMP", "snare")
                add_pars(comp, ["Gain"])
                ext.children["snare"] = comp  # extension initializes a frame later
                return False
            comp = ext.children["snare"]
            if not isinstance(comp.fetch(PresetMixin.PRESET_STORAGE_KEY, None, search=False), PresetMixin):
                drums["snare"] = Owner(comp, library, kind="drum",
                                       prepare=lambda e, c: snare_contexts.append(c) or c["frames"] >= 2)
                return False
            return True

        kit_ext = Owner(kit, library, kind="kit", children={"kick": kick, "snare": snare}, prepare=kit_prepare)
        snare.par.Gain.val = 0.33
        kit_id = kit_ext.SavePresetAs("Kit")["preset_id"]
        kit_ext.children.pop("snare")
        snare.destroy()

        self.assertTrue(kit_ext.RecallPreset(kit_id)["pending"])
        self.assertEqual(snare_contexts, [])  # created, no extension yet: skipped, not fatal
        # The kit's hook initializes the extension, then the same poll walks the new child.
        self.assertTrue(kit_ext._presetContinueRecall()["pending"])
        self.assertEqual([c["frames"] for c in snare_contexts], [1])
        self.assertEqual(kit.op("snare").par.Gain.val, 0.0)
        final = kit_ext._presetContinueRecall()
        self.assertTrue(final["success"], final)
        self.assertFalse(final["pending"])
        self.assertEqual([c["frames"] for c in snare_contexts], [1, 2])
        self.assertEqual({r["owner"] for r in snare_contexts[0]["records"]}, {"."})
        self.assertEqual(kit.op("snare").par.Gain.val, 0.33)
        self.assertEqual(kit_ext.mismatches, [])

    def test_ready_parent_with_a_child_lacking_the_mixin_fails_like_0_5_1(self) -> None:
        kit = self.comp("kit")
        add_pars(kit, ["Spread"])
        kick = self.comp("kick", kit)
        add_pars(kick, ["Gain"])
        Owner(kick, self.library, kind="drum")
        kit_ext = Owner(kit, self.library, kind="kit", children={"kick": kick})
        kit_id = kit_ext.SavePresetAs("Kit")["preset_id"]
        bare = self.comp("bare", kit)
        kit_ext.children["kick"] = bare
        result = kit_ext.RecallPreset(kit_id)
        self.assertFalse(result["success"])
        self.assertIn("has no PresetMixin extension", result["error"])

    def test_child_timeout_names_the_child(self) -> None:
        kit, kick, anim = self.tree(anim_prepare=lambda ext, ctx: False)
        kit_id = self.kit_ext.SavePresetAs("Kit")["preset_id"]
        self.kit_ext.RECALL_PREPARE_FRAMES = 1
        self.assertTrue(self.kit_ext.RecallPreset(kit_id)["pending"])
        result = self.kit_ext._presetContinueRecall()
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "/project1/kit/kick/anim did not finish preparing")
        self.assertEqual(kit.par.Presetstatus.eval(),
                         "recall failed: /project1/kit/kick/anim did not finish preparing")
        self.assertFalse(self.kit_ext._preset_busy)

    def test_child_exception_in_a_deferred_poll_fails_without_writes(self) -> None:
        def drum_prepare(ext, context):
            if context["frames"] == 1:
                raise ValueError("bad membership")
            return False

        kit, kick, anim = self.tree(drum_prepare=drum_prepare)
        kit.par.Spread.val = 1.0
        kit_id = self.kit_ext.SavePresetAs("Kit")["preset_id"]
        kit.par.Spread.val = 5.0
        self.assertTrue(self.kit_ext.RecallPreset(kit_id)["pending"])
        result = self.kit_ext._presetContinueRecall()
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "/project1/kit/kick: presetPrepare raised ValueError: bad membership")
        self.assertTrue(kit.par.Presetstatus.eval().startswith("recall failed: /project1/kit/kick:"))
        self.assertEqual(kit.par.Spread.val, 5.0)
        self.assertFalse(self.kit_ext._preset_busy)

    def test_direct_child_recall_runs_its_own_subtree(self) -> None:
        kit, kick, anim = self.tree()
        anim.par.Tx.val = 4.0
        drum_id = self.drum_ext.SavePresetAs("Drum")["preset_id"]
        anim.par.Tx.val = 0.0
        self.assertTrue(self.drum_ext.RecallPreset(drum_id)["success"])
        self.assertEqual(self.kit_ext.contexts, [])
        self.assertEqual(len(self.drum_ext.contexts), 1)
        self.assertEqual(len(self.anim_ext.contexts), 1)
        drum_ctx = self.drum_ext.contexts[0]
        self.assertEqual({r["owner"] for r in drum_ctx["records"]}, {".", "child/anim", "child/anim/tables/lut"})
        self.assertEqual([(c["child_key"], c["parent_key"]) for c in drum_ctx["children"]], [("anim", "")])
        self.assertEqual({r["owner"] for r in self.anim_ext.contexts[0]["records"]}, {".", "tables/lut"})
        self.assertEqual(anim.par.Tx.val, 4.0)

    def test_mismatch_hook_remains_the_final_check(self) -> None:
        kit, kick, anim = self.tree()
        kit.par.Spread.val = 1.0
        kit_id = self.kit_ext.SavePresetAs("Kit")["preset_id"]
        self.kit_ext.children = {}
        kit.par.Spread.val = 3.0
        result = self.kit_ext.RecallPreset(kit_id)
        self.assertFalse(result["success"])
        self.assertIn("child structure differs", result["error"])
        self.assertEqual(self.kit_ext.mismatches, [({"kick": "drum"}, {})])
        self.assertEqual(len(self.kit_ext.contexts), 1)
        self.assertEqual(self.drum_ext.contexts, [])  # not a current child: not walked
        self.assertEqual(kit.par.Spread.val, 3.0)


# -- ParameterAdapter(target=...) ----------------------------------------------


class FailingAdapter:
    name = "zfail"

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


def builtin_chop(parent: COMP, name: str) -> OP:
    """A CHOP-like operator with built-in (non-custom) parameters only."""
    chop = parent.create("patternCHOP", name)
    chop.par.add("amp", Par("amp", 1.0, style="Float", owner=chop))
    chop.par.add("type", Par("type", "sine", style="Menu", isMenu=True,
                             menuNames=["sine", "ramp", "square"], owner=chop))
    return chop


class TargetAdapterTests(Case):
    def anim(self) -> COMP:
        anim = self.comp("anim")
        add_pars(anim, ["Gain"])
        sources = anim.create("baseCOMP", "curve_sources")
        builtin_chop(sources, "scurve")
        return anim

    def test_builtin_parameters_on_a_sub_operator_capture_recall_and_verify(self) -> None:
        anim = self.anim()
        scurve = anim.op("curve_sources/scurve")
        adapter = ParameterAdapter(["amp", "type"], name="scurve", target="curve_sources/scurve")
        ext = Owner(anim, self.library, kind="anim", adapters=[adapter])
        scurve.par.amp.val = 2.5
        scurve.par.type.val = "ramp"
        preset_id = ext.SavePresetAs("S")["preset_id"]
        records = PresetLibrary(self.library).get(preset_id)["records"]
        self.assertIn({"owner": "scurve", "parameter": "amp", "style": "Float", "mode": "CONSTANT",
                       "constant": 2.5, "expression": "", "bind": ""}, records)
        self.assertIn(("scurve", "type"), {(r["owner"], r["parameter"]) for r in records})
        scurve.par.amp.val = 9.0
        scurve.par.type.val = "square"
        ext.RefreshPresetStatus()
        self.assertTrue(anim.par.Presetmodified.eval())
        self.assertTrue(ext.RecallPreset(preset_id)["success"])
        self.assertEqual((scurve.par.amp.val, scurve.par.type.val), (2.5, "ramp"))
        self.assertFalse(anim.par.Presetmodified.eval())

    def test_target_failure_rolls_back_the_sub_operator(self) -> None:
        anim = self.anim()
        scurve = anim.op("curve_sources/scurve")
        target = ParameterAdapter(["amp"], name="scurve", target="curve_sources/scurve")
        ext = Owner(anim, self.library, kind="anim", adapters=[target, FailingAdapter()])
        preset_id = ext.SavePresetAs("S")["preset_id"]
        scurve.par.amp.val = 7.0
        result = ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("injected verify failure", result["error"])
        self.assertEqual(scurve.par.amp.val, 7.0)

    def test_verify_reads_back_the_target(self) -> None:
        anim = self.anim()
        scurve = anim.op("curve_sources/scurve")
        adapter = ParameterAdapter(["amp"], name="scurve", target="curve_sources/scurve")
        records = adapter.capture(anim)
        transaction = adapter.transaction(anim, [dict(records[0], constant=3.0)])
        transaction.preflight()
        transaction.begin()
        self.assertEqual(scurve.par.amp.val, 3.0)
        transaction.verify()
        scurve.par.amp.val = 4.0
        with self.assertRaises(PresetError):
            transaction.verify()
        transaction.rollback()
        self.assertEqual(scurve.par.amp.val, 1.0)

    def test_custom_parameters_and_sequence_count_on_a_target(self) -> None:
        anim = self.comp("anim")
        add_pars(anim, ["Gain"])
        stepped = anim.create("baseCOMP", "stepped")
        page = stepped.appendCustomPage("Steps")
        ParTemplate("Smooth", par_type="Float", default=0.0, help="x").createPar(page)
        ParTemplate("Go", par_type="Pulse", help="x").createPar(page)
        SeqTemplate("Step", [ParTemplate("Value", par_type="Float", default=0.0, help="x")],
                    help="Steps.", numBlocks=1).createPar(page)
        adapter = ParameterAdapter(None, name="stepped", target="stepped")
        ext = Owner(anim, self.library, kind="anim", adapters=[adapter])
        self.assertEqual([p.name for p in adapter.parameters(anim)], ["Smooth", "Step0value"])
        stepped.par.Step0value.val = 0.1
        one_id = ext.SavePresetAs("One")["preset_id"]
        stepped.seq.Step.numBlocks = 3
        stepped.par.Step2value.val = 0.3
        stepped.par.Smooth.val = 0.5
        three_id = ext.SavePresetAs("Three")["preset_id"]
        counts = [r for r in PresetLibrary(self.library).get(three_id)["records"] if r["style"] == "Sequence"]
        self.assertEqual(counts, [{"owner": "stepped", "parameter": "Step", "style": "Sequence",
                                   "mode": "CONSTANT", "constant": 3, "expression": "", "bind": ""}])
        self.assertTrue(ext.RecallPreset(one_id)["success"])
        self.assertEqual(stepped.seq.Step.numBlocks, 1)
        self.assertEqual((stepped.par.Step0value.val, stepped.par.Smooth.val), (0.1, 0.0))
        self.assertTrue(ext.RecallPreset(three_id)["success"])
        self.assertEqual(stepped.seq.Step.numBlocks, 3)
        self.assertEqual((stepped.par.Step2value.val, stepped.par.Smooth.val), (0.3, 0.5))
        self.assertFalse(anim.par.Presetmodified.eval())

    def test_target_expression_recalls_onto_the_same_owner(self) -> None:
        anim = self.anim()
        scurve = anim.op("curve_sources/scurve")
        adapter = ParameterAdapter(["amp"], name="scurve", target="curve_sources/scurve")
        ext = Owner(anim, self.library, kind="anim", adapters=[adapter])
        scurve.par.amp.expr = "me.digits or 1"
        scurve.par.amp.mode = ParMode.EXPRESSION
        preset_id = ext.SavePresetAs("Expr")["preset_id"]
        scurve.par.amp.expr = ""
        scurve.par.amp.mode = ParMode.CONSTANT
        result = ext.RecallPreset(preset_id)
        self.assertTrue(result["success"], result)
        self.assertEqual((scurve.par.amp.mode, scurve.par.amp.expr), (ParMode.EXPRESSION, "me.digits or 1"))

    def test_target_expression_from_another_owner_needs_its_context(self) -> None:
        first = self.anim()
        second_root = self.comp("other")
        second = self.comp("anim", second_root)
        add_pars(second, ["Gain"])
        builtin_chop(second.create("baseCOMP", "curve_sources"), "scurve")
        make = lambda: ParameterAdapter(["amp"], name="scurve", target="curve_sources/scurve")
        first_ext = Owner(first, self.library, kind="anim", adapters=[make()])
        second_ext = Owner(second, self.library, kind="anim", adapters=[make()])
        first.op("curve_sources/scurve").par.amp.expr = "me.digits"
        first.op("curve_sources/scurve").par.amp.mode = ParMode.EXPRESSION
        preset_id = first_ext.SavePresetAs("Expr")["preset_id"]
        second_ext.RefreshPresetStatus()
        result = second_ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("original context", result["error"])

    def test_target_under_a_child_round_trips(self) -> None:
        kit = self.comp("kit")
        add_pars(kit, ["Spread"])
        anim = self.comp("anim", kit)
        add_pars(anim, ["Gain"])
        scurve = builtin_chop(anim.create("baseCOMP", "curve_sources"), "scurve")
        Owner(anim, self.library, kind="anim",
              adapters=[ParameterAdapter(["amp"], name="scurve", target="curve_sources/scurve")])
        kit_ext = Owner(kit, self.library, kind="kit", children={"anim": anim})
        scurve.par.amp.val = 6.0
        kit_id = kit_ext.SavePresetAs("Kit")["preset_id"]
        self.assertIn(("child/anim/scurve", "amp"),
                      {(r["owner"], r["parameter"]) for r in PresetLibrary(self.library).get(kit_id)["records"]})
        scurve.par.amp.val = 0.0
        self.assertTrue(kit_ext.RecallPreset(kit_id)["success"])
        self.assertEqual(scurve.par.amp.val, 6.0)

    def test_missing_target_fails_capture_and_recall_before_writes(self) -> None:
        anim = self.anim()
        adapter = ParameterAdapter(["amp"], name="scurve", target="curve_sources/scurve")
        with self.assertRaises(PresetError):
            ParameterAdapter(["amp"], name="x", target="curve_sources/nope").capture(anim)
        records = adapter.capture(anim)
        with self.assertRaises(PresetError):
            adapter.transaction(self.comp("empty"), records).preflight()
        ext = Owner(anim, self.library, kind="anim", adapters=[adapter])
        anim.par.Gain.val = 0.2
        preset_id = ext.SavePresetAs("S")["preset_id"]
        anim.par.Gain.val = 0.8
        anim.op("curve_sources/scurve").destroy()
        result = ext.RecallPreset(preset_id)
        self.assertFalse(result["success"])
        self.assertIn("has no target operator curve_sources/scurve", result["error"])
        self.assertEqual(anim.par.Gain.val, 0.8)
        ext.RefreshPresetStatus()
        self.assertIn("has no target operator", anim.par.Presetstatus.eval())

    def test_target_requires_its_own_name_and_a_relative_path(self) -> None:
        with self.assertRaises(ValidationError):
            ParameterAdapter(["amp"], target="curve_sources/scurve")
        with self.assertRaises(ValidationError):
            ParameterAdapter(["amp"], name=".", target="curve_sources/scurve")
        with self.assertRaises(ValidationError):
            ParameterAdapter(["amp"], name="scurve", target="/project1/anim/curve_sources/scurve")
        with self.assertRaises(ValidationError):
            ParameterAdapter(["amp"], name="scurve", target="")
        self.assertIsNone(ParameterAdapter(["amp"]).target)


class SlashTableNameTests(Case):
    def test_table_names_with_slashes_round_trip(self) -> None:
        kit = self.comp("kit")
        add_pars(kit, ["Spread"])
        anim = self.comp("anim", kit)
        add_pars(anim, ["Gain"])
        x_custom = anim.create("baseCOMP", "curve_sources").create("baseCOMP", "x_custom")
        keys = x_custom.create("tableDAT", "keys")
        keys.appendRow(["t", "v"])
        keys.appendRow(["0", "0.5"])
        adapter = TableAdapter(["curve_sources/x_custom/keys"])
        anim_ext = Owner(anim, self.library, kind="anim", adapters=[adapter])
        kit_ext = Owner(kit, self.library, kind="kit", children={"anim": anim})
        anim_id = anim_ext.SavePresetAs("Anim")["preset_id"]
        kit_id = kit_ext.SavePresetAs("Kit")["preset_id"]
        record = next(r for r in PresetLibrary(self.library).get(anim_id)["records"] if r["style"] == "Table")
        self.assertEqual(record["owner"], "tables/curve_sources/x_custom/keys")
        self.assertEqual(json.loads(record["constant"]), [["t", "v"], ["0", "0.5"]])
        self.assertIn("child/anim/tables/curve_sources/x_custom/keys",
                      {r["owner"] for r in PresetLibrary(self.library).get(kit_id)["records"]})
        for preset_id, ext in ((anim_id, anim_ext), (kit_id, kit_ext)):
            keys.clear()
            keys.appendRow(["changed"])
            self.assertTrue(ext.RecallPreset(preset_id)["success"])
            self.assertEqual([[c.val for c in row] for row in keys.rows()], [["t", "v"], ["0", "0.5"]])


if __name__ == "__main__":
    unittest.main()
