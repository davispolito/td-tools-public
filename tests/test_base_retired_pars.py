"""BaseEXT callback entry rejects retired parameters before any native read (task 0110).

A retired ``Par`` models what TouchDesigner hands a callback after its sequence
block (or COMP) was removed: ``valid`` is False, or reading it raises
``tdError``, and every other native attribute raises ``tdError('Invalid Par
object.')``. ``RetirablePar`` wraps a real mock Par so a batch can be queued
while valid and retired afterwards, exactly like a queued ``changes`` list.

These tests prove the Python contract against the mock. They cannot prove how
real TouchDesigner behaves for an invalid ``Par``.
"""

import unittest

from td_tools.base import BaseEXT
from td_tools.parhelper import ParTemplate, SeqTemplate
from td_tools.sequence import SyncSequenceFromNames
from td_tools.td_mock import COMP, tdError


class RetirablePar:
    """Proxy for a mock Par that can be retired after it was queued.

    Retired behaviour: ``valid`` returns False (``valid_raises=False``) or
    raises ``tdError`` (``valid_raises=True``); any other attribute read raises
    ``tdError`` and is recorded in ``retired_reads``.
    """

    def __init__(self, par, valid_raises=False):
        object.__setattr__(self, "_par", par)
        object.__setattr__(self, "_retired", False)
        object.__setattr__(self, "_valid_raises", valid_raises)
        object.__setattr__(self, "retired_reads", [])

    def retire(self):
        object.__setattr__(self, "_retired", True)

    def __getattribute__(self, name):
        if name in ("retire", "retired_reads", "_par", "_retired", "_valid_raises"):
            return object.__getattribute__(self, name)
        if object.__getattribute__(self, "_retired"):
            if name == "valid":
                if object.__getattribute__(self, "_valid_raises"):
                    raise tdError("Invalid Par object.")
                return False
            object.__getattribute__(self, "retired_reads").append(name)
            raise tdError("Invalid Par object.")
        if name == "valid":
            return True
        return getattr(object.__getattribute__(self, "_par"), name)


class RecordingEXT(BaseEXT):
    def __init__(self, owner, **kwargs):
        self.events = []
        self.filter_calls = []
        super().__init__(owner, par_callback_on=True, defer_ready=False, **kwargs)

    def onParThreshold(self, par, value, prev):
        self.events.append(("threshold", value, prev))

    def onParOther(self, par, value, prev):
        self.events.append(("other", value, prev))

    def onParReset(self, par):
        self.events.append(("pulse", par.name))

    def onParGroupColor(self, group, value):
        self.events.append(("group", group.name, value))

    def onSeqItemN(self, idx):
        self.events.append(("block", idx))

    def onSeqItemNvalue(self, idx, value):
        self.events.append(("seqvalue", idx, value))

    def onValueChange(self, par, value, prev):
        self.events.append(("general", par.name, value))


def make_owner():
    comp = COMP("retired")
    page = comp.appendCustomPage("Controls")
    ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
    ParTemplate("Other", par_type="Float", default=0.0).createPar(page)
    ParTemplate("Reset", par_type="Pulse").createPar(page)
    ParTemplate("Color", par_type="RGB", default=1.0).createPar(page)
    seq_page = comp.appendCustomPage("Items")
    SeqTemplate(
        "Item",
        blocks=[
            ParTemplate("Name", par_type="Str", default="", readOnly=True),
            ParTemplate("Value", par_type="Float", default=1.0),
        ],
    ).createPar(seq_page)
    SyncSequenceFromNames(comp.seq.Item, ["A", "B", "C"])
    return comp


def seq_par(comp, index):
    """The live Value Par of sequence block ``index`` (the mock's par namespace goes stale on renames)."""
    return comp.seq.Item[index].par.Value


def retired(par, valid_raises=False):
    proxy = RetirablePar(par, valid_raises=valid_raises)
    proxy.retire()
    return proxy


class RetiredEntryPointTests(unittest.TestCase):
    def setUp(self):
        self.comp = make_owner()
        self.ext = RecordingEXT(self.comp)

    def _both_modes(self, par):
        return (retired(par), retired(par, valid_raises=True))

    def test_value_change_entry_rejects_retired_par(self):
        for dead in self._both_modes(self.comp.par.Threshold):
            self.ext.dispatch_par_value_change(dead, 0.5)
            self.ext.HandleParValueChange(dead, 0.5)
            self.assertEqual(dead.retired_reads, [])
        self.assertEqual(self.ext.events, [])

    def test_value_change_entry_rejects_retired_sequence_par(self):
        for dead in self._both_modes(seq_par(self.comp, 1)):
            self.ext.HandleParValueChange(dead, 1.0)
            self.assertEqual(dead.retired_reads, [])
        self.assertEqual(self.ext.events, [])

    def test_pulse_entry_rejects_retired_par(self):
        for dead in self._both_modes(self.comp.par.Reset):
            self.ext.dispatch_par_pulse(dead)
            self.ext.HandleParPulse(dead)
            self.assertEqual(dead.retired_reads, [])
        self.assertEqual(self.ext.events, [])

    def test_sequence_batch_entry_rejects_retired_par(self):
        for dead in self._both_modes(seq_par(self.comp, 1)):
            self.ext.dispatch_seq_values_changed([(dead, 1.0)])
            self.ext.HandleSeqValuesChanged([(dead, 1.0)])
            self.assertEqual(dead.retired_reads, [])
        self.assertEqual(self.ext.events, [])

    def test_group_batch_entry_rejects_retired_par(self):
        color = self.comp.parGroup.Color
        for dead in self._both_modes(color[0]):
            self.ext.dispatch_par_group_values_changed([(dead, 1.0)])
            self.ext.HandleParGroupValuesChanged([(dead, 1.0)])
            self.assertEqual(dead.retired_reads, [])
        self.assertEqual(self.ext.events, [])

    def test_values_changed_batch_rejects_retired_par(self):
        for dead in self._both_modes(self.comp.par.Threshold):
            self.ext.HandleParValuesChanged([(dead, 0.5)])
            self.assertEqual(dead.retired_reads, [])
        self.assertEqual(self.ext.events, [])


class RetiredTraceTests(unittest.TestCase):
    def test_trace_renders_retired_par_without_native_reads(self):
        from td_tools import call_debug

        comp = make_owner()
        ext = RecordingEXT(comp)
        lines = []
        previous_sink = call_debug._debug_sink
        call_debug._set_debug_sink(lines.append)
        call_debug.set_call_debug(True, target=ext)
        try:
            soft = retired(comp.par.Threshold)
            hard = retired(comp.par.Reset, valid_raises=True)
            ext.HandleParValueChange(soft, 0.5)
            ext.HandleParPulse(retired(comp.par.Reset))
            ext.HandleParValueChange(hard, 0.5)
            ext.HandleParPulse(hard)
        finally:
            call_debug.set_call_debug(None, target=ext)
            call_debug._set_debug_sink(previous_sink)

        value_lines = [l for l in lines if "HandleParValueChange" in l]
        pulse_lines = [l for l in lines if "HandleParPulse" in l]
        self.assertEqual(len(value_lines), 2)
        self.assertEqual(len(pulse_lines), 2)
        self.assertIn("par=<retired Par>", value_lines[0])
        self.assertIn("par=<retired Par>", pulse_lines[0])
        self.assertIn("<arguments unavailable>", value_lines[1])
        self.assertIn("<arguments unavailable>", pulse_lines[1])
        self.assertEqual(soft.retired_reads, [])
        self.assertEqual(hard.retired_reads, [])
        self.assertEqual(ext.events, [])


class MixedBatchTests(unittest.TestCase):
    def setUp(self):
        self.comp = make_owner()
        self.ext = RecordingEXT(self.comp)

    def test_values_changed_delivers_valid_entries_in_order(self):
        comp = self.comp
        comp.par.Threshold.val = 0.8
        comp.par.Other.val = 0.2
        color = comp.parGroup.Color
        color[0].val = 0.25
        dead = retired(seq_par(comp, 1))
        dead_group = retired(color[1])
        batch = [
            (comp.par.Threshold, 0.5),
            (dead, 1.0),
            (comp.par.Other, 0.0),
            (dead_group, 1.0),
            (color[0], 1.0),
        ]
        self.ext.HandleParValuesChanged(batch)
        self.assertEqual(
            self.ext.events,
            [
                ("threshold", 0.8, 0.5),
                ("other", 0.2, 0.0),
                ("general", "Colorx", 0.25),
                ("group", "Color", [0.25, 1.0, 1.0]),
            ],
        )
        self.assertEqual(dead.retired_reads, [])
        self.assertEqual(dead_group.retired_reads, [])

    def test_sequence_and_group_batches_deliver_valid_entries(self):
        comp = self.comp
        dead = retired(seq_par(comp, 0))
        self.ext.HandleSeqValuesChanged([
            (dead, 1.0),
            (seq_par(comp, 2), 1.0),
            (dead, 1.0),
            (seq_par(comp, 1), 1.0),
        ])
        self.assertEqual(self.ext.events, [("block", 2), ("block", 1)])
        self.assertEqual(dead.retired_reads, [])

    def test_queued_batch_after_sequence_block_removal(self):
        comp = self.comp
        sequence = comp.seq.Item
        queued = [
            RetirablePar(seq_par(comp, 0)),
            RetirablePar(seq_par(comp, 1)),
            RetirablePar(seq_par(comp, 2)),
        ]
        seq_par(comp, 2).val = 3.0
        batch = [(proxy, 1.0) for proxy in queued]

        # Remove the middle block while TD still holds the queued change list.
        with self.ext.SuspendCallbacks():
            sequence.destroyBlock(1)
            queued[1].retire()

        self.ext.HandleParValuesChanged(batch)
        self.ext.HandleSeqValuesChanged(batch)

        self.assertEqual(queued[1].retired_reads, [])
        names = [e for e in self.ext.events if e[0] == "seqvalue"]
        self.assertEqual(names, [("seqvalue", 0, 1.0), ("seqvalue", 1, 3.0)])
        self.assertEqual(
            [e for e in self.ext.events if e[0] == "block"],
            [("block", 0), ("block", 1)],
        )


class ReentrancyTests(unittest.TestCase):
    def test_handler_retiring_later_entry_mid_batch_skips_it(self):
        comp = make_owner()
        later = RetirablePar(comp.par.Other)
        victims = []

        class Reentrant(RecordingEXT):
            def onParThreshold(self, par, value, prev):
                super().onParThreshold(par, value, prev)
                for victim in victims:
                    victim.retire()

        ext = Reentrant(comp)
        victims.append(later)
        comp.par.Threshold.val = 0.8
        tail = RetirablePar(seq_par(comp, 2))
        batch = [(comp.par.Threshold, 0.5), (later, 0.0), (tail, 1.0)]

        ext.HandleParValuesChanged(batch)

        self.assertEqual(ext.events, [("threshold", 0.8, 0.5), ("seqvalue", 2, 1.0)])
        self.assertEqual(later.retired_reads, [])

    def test_handler_mutating_batch_list_does_not_corrupt_iteration(self):
        comp = make_owner()
        batch = []

        class Mutating(RecordingEXT):
            def onParThreshold(self, par, value, prev):
                super().onParThreshold(par, value, prev)
                batch.clear()
                batch.append((comp.par.Reset, None))

        ext = Mutating(comp)
        comp.par.Threshold.val = 0.8
        comp.par.Other.val = 0.2
        batch.extend([(comp.par.Threshold, 0.5), (comp.par.Other, 0.0)])

        ext.HandleParValuesChanged(batch)

        self.assertEqual(ext.events, [("threshold", 0.8, 0.5), ("other", 0.2, 0.0)])

    def test_handler_retiring_group_member_skips_group_callback(self):
        comp = make_owner()
        color = comp.parGroup.Color
        member = RetirablePar(color[1])

        class Retiring(RecordingEXT):
            def onParThreshold(self, par, value, prev):
                super().onParThreshold(par, value, prev)
                member.retire()

        ext = Retiring(comp)
        comp.par.Threshold.val = 0.8
        ext.HandleParValuesChanged([(comp.par.Threshold, 0.5), (member, 1.0)])

        self.assertEqual(ext.events, [("threshold", 0.8, 0.5)])
        self.assertEqual(member.retired_reads, [])


class FilterOverrideTests(unittest.TestCase):
    def test_override_not_called_super_never_sees_retired_par(self):
        comp = make_owner()
        seen = []

        class Override(RecordingEXT):
            def _should_include_callback(self, par):
                seen.append(par.name)
                return super()._should_include_callback(par)

        ext = Override(comp)
        dead = retired(comp.par.Threshold)
        ext.HandleParValueChange(dead, 0.5)
        ext.HandleParPulse(retired(comp.par.Reset))
        ext.HandleSeqValuesChanged([(retired(seq_par(comp, 0)), 1.0)])
        ext.HandleParGroupValuesChanged([(retired(comp.parGroup.Color[0]), 1.0)])
        ext.HandleParValuesChanged([(dead, 0.5), (comp.par.Other, 0.0)])

        self.assertEqual(seen, ["Other", "Other"])

    def test_override_without_super_never_sees_retired_par(self):
        comp = make_owner()
        seen = []

        class NoSuper(RecordingEXT):
            def _should_include_callback(self, par):
                seen.append(par.name)
                return True

        ext = NoSuper(comp)
        ext.HandleParValuesChanged([(retired(comp.par.Threshold), 0.5)])
        self.assertEqual(seen, [])
        self.assertEqual(ext.events, [])


class UnchangedBehaviourTests(unittest.TestCase):
    def test_all_valid_batch_delivers_everything(self):
        comp = make_owner()
        ext = RecordingEXT(comp)
        comp.par.Threshold.val = 0.9
        proxy = RetirablePar(comp.par.Other)
        comp.par.Other.val = 0.4
        ext.HandleParValuesChanged([(comp.par.Threshold, 0.5), (proxy, 0.0)])
        self.assertEqual(ext.events, [("threshold", 0.9, 0.5), ("other", 0.4, 0.0)])

    def test_handler_exception_for_valid_par_propagates(self):
        comp = make_owner()

        class Boom(RecordingEXT):
            def onParThreshold(self, par, value, prev):
                raise RuntimeError("handler failed")

            def onParReset(self, par):
                raise RuntimeError("pulse failed")

        ext = Boom(comp)
        with self.assertRaisesRegex(RuntimeError, "handler failed"):
            ext.HandleParValueChange(comp.par.Threshold, 0.5)
        with self.assertRaisesRegex(RuntimeError, "handler failed"):
            ext.HandleParValuesChanged([(comp.par.Threshold, 0.5)])
        with self.assertRaisesRegex(RuntimeError, "pulse failed"):
            ext.HandleParPulse(comp.par.Reset)

    def test_handler_tderror_for_valid_par_is_not_swallowed(self):
        comp = make_owner()

        class TdBoom(RecordingEXT):
            def onParThreshold(self, par, value, prev):
                raise tdError("Invalid Par object.")

        ext = TdBoom(comp)
        with self.assertRaises(tdError):
            ext.HandleParValuesChanged([(comp.par.Threshold, 0.5)])

    def test_validity_check_failing_with_other_exception_propagates(self):
        comp = make_owner()
        ext = RecordingEXT(comp)

        class Broken:
            @property
            def valid(self):
                raise RuntimeError("unexpected")

        with self.assertRaisesRegex(RuntimeError, "unexpected"):
            ext.HandleParValueChange(Broken(), None)

    def test_par_without_valid_attribute_is_treated_as_live(self):
        comp = make_owner()
        ext = RecordingEXT(comp)

        class Legacy:
            name = "Threshold"
            sequence = None
            page = None

            def eval(self):
                return 0.7

        ext.HandleParValueChange(Legacy(), 0.5)
        self.assertEqual(ext.events, [("threshold", 0.7, 0.5)])


if __name__ == "__main__":
    unittest.main()
