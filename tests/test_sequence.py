import sys
import unittest

from td_tools.base import BaseEXT
from td_tools.clone_guard import CloneGuardError
from td_tools.parhelper import ParTemplate, SeqTemplate
from td_tools.sequence import SequenceInitError, SyncSequenceFromNames, copy_par_metadata
from td_tools.td_mock import COMP, Par


def make_sequence(names):
    comp = COMP("example")
    page = comp.appendCustomPage("Items")
    SeqTemplate(
        "Item",
        blocks=[
            ParTemplate("Name", par_type="Str", default="", readOnly=True),
            ParTemplate("Value", par_type="Float", default=1.0),
        ],
    ).createPar(page)
    SyncSequenceFromNames(comp.seq.Item, names)
    return comp.seq.Item


class SequenceTests(unittest.TestCase):
    def test_sync_add_remove_reorder_preserves_values_and_objects(self):
        sequence = make_sequence(["A", "B", "C"])
        for index, value in enumerate((10.0, 20.0, 30.0)):
            sequence[index].par.Value.val = value
        a_block = sequence[0]
        a_value = sequence[0].par.Value
        c_block = sequence[2]
        c_value = sequence[2].par.Value
        destroyed = []

        report = SyncSequenceFromNames(
            sequence,
            ["C", "A", "D"],
            pre_destroy=lambda block, key: destroyed.append((block, key)),
        )

        self.assertEqual(report, {
            "added": ["D"],
            "removed": ["B"],
            "moved": ["C", "A"],
            "unchanged": [],
        })
        self.assertEqual([block.par.Name.eval() for block in sequence], ["C", "A", "D"])
        self.assertEqual([block.par.Value.eval() for block in sequence], [30.0, 10.0, 1.0])
        self.assertIs(sequence[0], c_block)
        self.assertIs(sequence[0].par.Value, c_value)
        self.assertIs(sequence[1], a_block)
        self.assertIs(sequence[1].par.Value, a_value)
        self.assertEqual(destroyed[0][1], "B")

    def test_sync_append_preserves_untouched_parameter_identity(self):
        sequence = make_sequence(["A", "B"])
        first = sequence[0].par.Value
        second = sequence[1].par.Value

        report = SyncSequenceFromNames(sequence, ["A", "B", "C"])

        self.assertEqual(report["unchanged"], ["A", "B"])
        self.assertEqual(report["added"], ["C"])
        self.assertIs(sequence[0].par.Value, first)
        self.assertIs(sequence[1].par.Value, second)

    def test_sync_deduplicates_names_and_keeps_blank_block_when_empty(self):
        sequence = make_sequence(["A", "B"])

        report = SyncSequenceFromNames(sequence, ["B", "B"])
        empty_report = SyncSequenceFromNames(sequence, [])

        self.assertEqual(report["removed"], ["A"])
        self.assertEqual([block.par.Name.eval() for block in sequence], [""])
        self.assertEqual(empty_report["added"], [""])
        self.assertEqual(empty_report["removed"], ["B"])
        self.assertEqual(sequence.numBlocks, 1)

    def test_sync_restores_read_only_key_parameter(self):
        sequence = make_sequence([])
        self.assertTrue(sequence[0].par.Name.readOnly)

        SyncSequenceFromNames(sequence, ["Locked"])

        self.assertEqual(sequence[0].par.Name.eval(), "Locked")
        self.assertTrue(sequence[0].par.Name.readOnly)

    def test_copy_par_metadata_writes_only_differences(self):
        source = Par(
            "Source",
            label="Label",
            help="Help",
            default=1.0,
            min=0.0,
            max=2.0,
            normMin=0.0,
            normMax=2.0,
            clampMin=True,
            clampMax=True,
            menuNames=["a"],
            menuLabels=["A"],
        )
        target = Par(
            "Target",
            label="Label",
            help="Help",
            default=1.0,
            min=0.0,
            max=2.0,
            normMin=0.0,
            normMax=2.0,
            clampMin=True,
            clampMax=True,
            menuNames=["other"],
            menuLabels=["Other"],
        )

        self.assertEqual(copy_par_metadata(target, source), [])
        self.assertEqual(target.menuNames, ["other"])
        self.assertEqual(copy_par_metadata(target, source, menus=True), ["menuNames", "menuLabels"])
        self.assertEqual(copy_par_metadata(target, source, menus=True), [])

    def test_refuses_when_owner_has_armed_clones(self):
        sequence = make_sequence(["A", "B"])
        owner = sequence.owner
        armed = COMP("armed")
        armed.par.add("clone", Par("clone", owner, owner=armed))
        armed.par.add("enablecloning", Par("enablecloning", True, owner=armed))
        owner.clones = [armed]
        errors = []
        owner.addScriptError = errors.append

        with self.assertRaises(CloneGuardError):
            SyncSequenceFromNames(sequence, ["A", "B", "C"])

        self.assertEqual([block.par.Name.eval() for block in sequence], ["A", "B"])
        self.assertEqual(len(errors), 1)
        self.assertIn("refused", errors[0])

    def test_refuses_when_owner_is_itself_an_armed_clone(self):
        sequence = make_sequence(["A"])
        owner = sequence.owner
        master = COMP("master")
        owner.par.add("clone", Par("clone", master, owner=owner))
        owner.par.add("enablecloning", Par("enablecloning", True, owner=owner))

        with self.assertRaises(CloneGuardError):
            SyncSequenceFromNames(sequence, ["A", "B"])

        self.assertEqual([block.par.Name.eval() for block in sequence], ["A"])

    def test_clone_guard_false_bypasses_the_check(self):
        sequence = make_sequence(["A"])
        owner = sequence.owner
        master = COMP("master")
        owner.par.add("clone", Par("clone", master, owner=owner))
        owner.par.add("enablecloning", Par("enablecloning", True, owner=owner))

        report = SyncSequenceFromNames(sequence, ["A", "B"], clone_guard=False)

        self.assertEqual(report["added"], ["B"])
        self.assertEqual([block.par.Name.eval() for block in sequence], ["A", "B"])


# --- Task 0064 characterization -------------------------------------------
#
# These tests pin what td-tools does TODAY for structural sequence work that
# happens while an extension is being constructed (``__init__``) versus after a
# deferred ``postInit``. They are offline and use ``td_mock``. They do not prove
# TouchDesigner behavior: the mock ``run`` is a no-op, so deferred work is
# triggered by calling ``postInit`` by hand. If an initialization guard is
# adopted later, the "unrestricted today" tests are the ones that change on
# purpose; the rest must keep passing.


def log_structural_calls(sequence):
    """Record insertBlock/destroyBlock/moveBlock calls on one mock sequence."""
    calls = []
    for name in ("insertBlock", "destroyBlock", "moveBlock"):
        original = getattr(sequence, name)

        def wrapper(*args, _name=name, _original=original, **kwargs):
            calls.append(_name)
            return _original(*args, **kwargs)

        setattr(sequence, name, wrapper)
    return calls


def init_frame_probe(owner):
    """Test-local feasibility probe -- NOT shipped td-tools code.

    Walks the Python call stack for an ``__init__`` frame whose ``self`` is a
    ``BaseEXT`` that owns ``owner``. This is the only reliable signal found for
    "structural work is running inside an extension constructor", because
    ``BaseEXT.__init__`` returns before subclass code that follows
    ``super().__init__()`` runs, so BaseEXT itself cannot keep an "initializing"
    flag. Returns the matching extension instances, innermost first.
    """
    frame = sys._getframe(1)
    found = []
    while frame is not None:
        if frame.f_code.co_name == "__init__":
            candidate = frame.f_locals.get("self")
            if isinstance(candidate, BaseEXT) and getattr(candidate, "ownerComp", None) is owner:
                found.append(candidate)
        frame = frame.f_back
    return found


def helper_two_calls_deep(owner):
    return init_frame_probe(owner)


class SequenceInitEXT(BaseEXT):
    """Extension that does sequence work at a chosen point of its constructor."""

    def __init__(self, owner, names, *, when="after", set_owner_first=True):
        self.probe_before = None
        self.probe_after = None
        self.report = None
        if set_owner_first:
            self.ownerComp = owner
        if when == "before":
            self.probe_before = helper_two_calls_deep(owner)
            self.report = SyncSequenceFromNames(owner.seq.Item, names)
        super().__init__(owner, defer_ready=False)
        if when == "after":
            self.probe_after = helper_two_calls_deep(owner)
            self.report = SyncSequenceFromNames(owner.seq.Item, names)


class InertInitEXT(BaseEXT):
    """Recommended shape: inert ``__init__``; structural work only in ``postInit``."""

    def __init__(self, owner):
        self.ownerComp = owner
        self.probe_init = helper_two_calls_deep(owner)
        super().__init__(owner, defer_ready=False)

    def postInit(self, names):
        self.probe_post_init = helper_two_calls_deep(self.ownerComp)
        # The re-init pattern used by ConfigLoaderEXT and the live fixtures.
        BaseEXT.__init__(self, self.ownerComp, defer_ready=False)
        self.probe_after_reinit = helper_two_calls_deep(self.ownerComp)
        return SyncSequenceFromNames(self.ownerComp.seq.Item, names)


def armed_clone_of(master):
    armed = COMP("armed")
    armed.par.add("clone", Par("clone", master, owner=armed))
    armed.par.add("enablecloning", Par("enablecloning", True, owner=armed))
    master.clones = [armed]
    return armed


class InitializationPhaseCharacterizationTests(unittest.TestCase):
    def test_sync_inside_extension_init_after_super_is_unrestricted_today(self):
        sequence = make_sequence(["A"])
        owner = sequence.owner
        errors, warnings = [], []
        owner.addScriptError = errors.append
        owner.addScriptWarning = warnings.append

        ext = SequenceInitEXT(owner, ["A", "B"], when="after")

        self.assertEqual(ext.report["added"], ["B"])
        self.assertEqual([b.par.Name.eval() for b in sequence], ["A", "B"])
        self.assertEqual((errors, warnings), ([], []))

    def test_sync_inside_extension_init_before_super_is_unrestricted_today(self):
        sequence = make_sequence(["A"])
        owner = sequence.owner
        errors, warnings = [], []
        owner.addScriptError = errors.append
        owner.addScriptWarning = warnings.append

        ext = SequenceInitEXT(owner, ["B", "A"], when="before")

        self.assertEqual(ext.report["added"], ["B"])
        self.assertEqual([b.par.Name.eval() for b in sequence], ["B", "A"])
        self.assertEqual((errors, warnings), ([], []))

    def test_deferred_post_init_sync_works_after_construction(self):
        sequence = make_sequence(["A"])
        owner = sequence.owner
        calls = log_structural_calls(sequence)

        ext = InertInitEXT(owner)
        self.assertEqual(calls, [])  # constructor is structurally inert
        report = ext.postInit(["A", "B", "C"])

        self.assertEqual(report["added"], ["B", "C"])
        self.assertEqual([b.par.Name.eval() for b in sequence], ["A", "B", "C"])
        self.assertIs(owner.fetch("td_tools_base_ext", default=None, search=False), ext)

    def test_seq_template_reensure_is_a_structural_noop(self):
        sequence = make_sequence(["A", "B"])
        owner = sequence.owner
        calls = log_structural_calls(sequence)
        blocks = list(sequence)
        page = owner.customPages["Items"]

        again = SeqTemplate(
            "Item",
            blocks=[
                ParTemplate("Name", par_type="Str", default="", readOnly=True),
                ParTemplate("Value", par_type="Float", default=1.0),
            ],
        ).createPar(page)

        self.assertIsNone(again)
        self.assertEqual(calls, [])
        self.assertEqual(sequence.numBlocks, 2)
        self.assertTrue(all(a is b for a, b in zip(blocks, sequence)))

    def test_unchanged_sync_makes_no_structural_calls(self):
        sequence = make_sequence(["A", "B"])
        calls = log_structural_calls(sequence)

        report = SyncSequenceFromNames(sequence, ["A", "B"])

        self.assertEqual(report["added"] + report["removed"] + report["moved"], [])
        self.assertEqual(report["unchanged"], ["A", "B"])
        self.assertEqual(calls, [])

    def test_clone_guard_still_refuses_inside_extension_init_before_mutation(self):
        sequence = make_sequence(["A"])
        owner = sequence.owner
        armed_clone_of(owner)
        errors, warnings = [], []
        owner.addScriptError = errors.append
        owner.addScriptWarning = warnings.append

        with self.assertRaises(CloneGuardError):
            SequenceInitEXT(owner, ["A", "B"], when="after")

        self.assertEqual([b.par.Name.eval() for b in sequence], ["A"])
        self.assertEqual(len(errors), 1)
        self.assertIn("refused", errors[0])
        self.assertEqual(len(warnings), 1)  # BaseEXT's own init advisory, unchanged

    def test_clone_guard_refusal_still_applies_in_post_init(self):
        sequence = make_sequence(["A"])
        owner = sequence.owner
        ext = InertInitEXT(owner)
        armed_clone_of(owner)

        with self.assertRaises(CloneGuardError):
            ext.postInit(["A", "B"])

        self.assertEqual([b.par.Name.eval() for b in sequence], ["A"])

    # Feasibility evidence for the "inferred initialization phase" option.

    def test_frame_probe_sees_init_work_before_and_after_super_init(self):
        owner = make_sequence(["A"]).owner
        after = SequenceInitEXT(owner, ["A"], when="after")
        self.assertEqual(after.probe_after, [after])

        owner = make_sequence(["A"]).owner
        before = SequenceInitEXT(owner, ["A"], when="before")
        self.assertEqual(before.probe_before, [before])

    def test_frame_probe_does_not_see_deferred_or_reinit_work(self):
        owner = make_sequence(["A"]).owner

        ext = InertInitEXT(owner)
        ext.postInit(["A"])

        self.assertEqual(ext.probe_init, [ext])  # constructor frame is visible
        self.assertEqual(ext.probe_post_init, [])  # deferred postInit is not
        self.assertEqual(ext.probe_after_reinit, [])  # re-run BaseEXT.__init__ has returned
        self.assertEqual(helper_two_calls_deep(owner), [])  # ordinary later call

    def test_frame_probe_limits_other_owner_and_unset_owner_and_plain_classes(self):
        owner = make_sequence(["A"]).owner
        other = COMP("other")

        class Plain:
            def __init__(self):
                self.ownerComp = owner
                self.seen = helper_two_calls_deep(owner)

        class OtherOwnerEXT(BaseEXT):
            def __init__(self, own, other_comp):
                self.ownerComp = own
                self.seen = helper_two_calls_deep(other_comp)
                super().__init__(own, defer_ready=False)

        self.assertEqual(Plain().seen, [])  # not a BaseEXT: invisible
        self.assertEqual(OtherOwnerEXT(owner, other).seen, [])  # different owner

        # Limit: work before super().__init__() without self.ownerComp set is
        # invisible, because only BaseEXT.__init__ assigns ownerComp.
        ext = SequenceInitEXT(owner, ["A"], when="before", set_owner_first=False)
        self.assertEqual(ext.probe_before, [])


# --- Task 0064 opt-in initialization guard (option B+A) --------------------
#
# ``network_generating = True`` on a BaseEXT subclass is the explicit opt-in.
# Detection is a stateless call-stack walk for that extension's ``__init__``
# frame for the same owner. A change-making sync is refused before any
# mutation (SequenceInitError + owner script error); a sync that would change
# nothing is allowed. Offline: the mock ``run`` is a no-op.


class NetworkGeneratingEXT(BaseEXT):
    """Opted-in extension that tries sequence work at a chosen point of ``__init__``."""

    network_generating = True

    def __init__(self, owner, names, *, when="after", seq_owner=None, **sync_kwargs):
        self.ownerComp = owner  # set first so the frame is identifiable pre-super
        self.refusal = None
        self.report = None
        target = (seq_owner or owner).seq.Item
        if when == "before":
            self._try_sync(target, names, sync_kwargs)
        super().__init__(owner, defer_ready=False)
        if when == "after":
            self._try_sync(target, names, sync_kwargs)

    def _try_sync(self, sequence, names, sync_kwargs):
        try:
            self.report = SyncSequenceFromNames(sequence, names, **sync_kwargs)
        except SequenceInitError as exc:
            self.refusal = exc


class OptedInChildEXT(NetworkGeneratingEXT):
    pass


class OptedOutChildEXT(NetworkGeneratingEXT):
    network_generating = False


def make_owner_with_hooks(names):
    sequence = make_sequence(names)
    owner = sequence.owner
    errors, warnings = [], []
    owner.addScriptError = errors.append
    owner.addScriptWarning = warnings.append
    return sequence, owner, errors, warnings


def names_of(sequence):
    return [block.par.Name.eval() for block in sequence]


class NetworkGeneratingInitGuardTests(unittest.TestCase):
    def test_error_is_dedicated_and_not_a_clone_guard_error(self):
        self.assertTrue(issubclass(SequenceInitError, RuntimeError))
        self.assertFalse(issubclass(SequenceInitError, CloneGuardError))
        self.assertFalse(issubclass(CloneGuardError, SequenceInitError))

    def test_refuses_changing_sync_in_init_after_super_without_mutating(self):
        sequence, owner, errors, warnings = make_owner_with_hooks(["A"])
        sequence[0].par.Value.val = 7.0
        block = sequence[0]
        calls = log_structural_calls(sequence)
        destroyed = []

        ext = NetworkGeneratingEXT(
            owner, ["A", "B"], when="after", pre_destroy=lambda b, k: destroyed.append(k)
        )

        self.assertIsInstance(ext.refusal, SequenceInitError)
        self.assertIsNone(ext.report)
        self.assertEqual(calls, [])
        self.assertEqual(destroyed, [])
        self.assertEqual(names_of(sequence), ["A"])
        self.assertIs(sequence[0], block)
        self.assertEqual(sequence[0].par.Value.eval(), 7.0)
        self.assertEqual(len(errors), 1)
        self.assertEqual(warnings, [])
        message = str(ext.refusal)
        self.assertEqual(errors[0], message)
        self.assertIn("NetworkGeneratingEXT", message)
        self.assertIn("network_generating", message)
        self.assertIn("postInit", message)

    def test_refuses_changing_sync_in_init_before_super_when_owner_is_assigned(self):
        sequence, owner, errors, _ = make_owner_with_hooks(["A"])
        calls = log_structural_calls(sequence)

        ext = NetworkGeneratingEXT(owner, ["B", "A"], when="before")

        self.assertIsInstance(ext.refusal, SequenceInitError)
        self.assertEqual(calls, [])
        self.assertEqual(names_of(sequence), ["A"])
        self.assertEqual(len(errors), 1)

    def test_refusal_propagates_when_not_caught_and_construction_fails(self):
        sequence, owner, errors, _ = make_owner_with_hooks(["A"])

        class RaisingEXT(BaseEXT):
            network_generating = True

            def __init__(self, own):
                super().__init__(own, defer_ready=False)
                SyncSequenceFromNames(own.seq.Item, ["A", "B"])

        with self.assertRaises(SequenceInitError):
            RaisingEXT(owner)

        self.assertEqual(names_of(sequence), ["A"])
        self.assertEqual(len(errors), 1)

    def test_refuses_each_kind_of_structural_change_before_any_call(self):
        cases = {
            "add": (["A", "B"], ["A", "B", "C"]),
            "remove": (["A", "B", "C"], ["A", "C"]),
            "reorder": (["A", "B"], ["B", "A"]),
            "replace_all": (["A", "B"], ["X"]),
        }
        for label, (start, target) in cases.items():
            with self.subTest(label):
                sequence = make_sequence(["A"])
                owner = sequence.owner
                # Build the starting shape outside any extension __init__.
                if start != ["A"]:
                    SyncSequenceFromNames(sequence, start)
                before = names_of(sequence)
                calls = log_structural_calls(sequence)
                destroyed = []
                errors = []
                owner.addScriptError = errors.append

                ext = NetworkGeneratingEXT(
                    owner, target, when="after", pre_destroy=lambda b, k: destroyed.append(k)
                )

                self.assertIsInstance(ext.refusal, SequenceInitError)
                self.assertEqual((calls, destroyed), ([], []))
                self.assertEqual(names_of(sequence), before)
                self.assertEqual(len(errors), 1)

    def test_noop_sync_is_allowed_in_init(self):
        for when in ("before", "after"):
            with self.subTest(when):
                sequence, owner, errors, warnings = make_owner_with_hooks(["A", "B"])
                calls = log_structural_calls(sequence)

                ext = NetworkGeneratingEXT(owner, ["A", "B"], when=when)

                self.assertIsNone(ext.refusal)
                self.assertEqual(ext.report["unchanged"], ["A", "B"])
                self.assertEqual(ext.report["added"] + ext.report["removed"] + ext.report["moved"], [])
                self.assertEqual(calls, [])
                self.assertEqual((errors, warnings), ([], []))

    def test_noop_sync_with_duplicate_names_and_empty_sequence_is_allowed(self):
        sequence, owner, errors, _ = make_owner_with_hooks(["A", "B"])
        ext = NetworkGeneratingEXT(owner, ["A", "B", "A", "B"])
        self.assertIsNone(ext.refusal)

        # An empty target against the blank placeholder block is also a no-op.
        blank, blank_owner, blank_errors, _ = make_owner_with_hooks([])
        self.assertEqual(names_of(blank), [""])
        calls = log_structural_calls(blank)
        ext = NetworkGeneratingEXT(blank_owner, [])
        self.assertIsNone(ext.refusal)
        self.assertEqual(ext.report["unchanged"], [""])
        self.assertEqual((calls, blank_errors, errors), ([], [], []))

    def test_validation_errors_still_surface_in_init_for_noop_sync(self):
        sequence, owner, _, _ = make_owner_with_hooks(["A"])

        class BadKeyEXT(NetworkGeneratingEXT):
            def _try_sync(self, sequence, names, sync_kwargs):
                SyncSequenceFromNames(sequence, names, key_par="Missing")

        with self.assertRaises(ValueError):
            BadKeyEXT(owner, ["A"])

    def test_deferred_post_init_sync_is_allowed_for_opted_in_extension(self):
        sequence, owner, errors, warnings = make_owner_with_hooks(["A"])

        class DeferredEXT(NetworkGeneratingEXT):
            def postInit(self, names):
                return SyncSequenceFromNames(self.ownerComp.seq.Item, names)

        ext = DeferredEXT(owner, ["A"], when="after")  # constructor: no-op only
        self.assertIsNone(ext.refusal)
        report = ext.postInit(["A", "B", "C"])

        self.assertEqual(report["added"], ["B", "C"])
        self.assertEqual(names_of(sequence), ["A", "B", "C"])
        self.assertEqual((errors, warnings), ([], []))

    def test_post_init_reinit_then_sync_is_allowed(self):
        sequence, owner, errors, _ = make_owner_with_hooks(["A"])

        class ReinitEXT(BaseEXT):
            network_generating = True

            def __init__(self, own):
                self.ownerComp = own
                super().__init__(own, defer_ready=False)

            def postInit(self, names):
                BaseEXT.__init__(self, self.ownerComp, defer_ready=False)
                return SyncSequenceFromNames(self.ownerComp.seq.Item, names)

        ext = ReinitEXT(owner)
        ext.postInit(["A", "B"])

        self.assertEqual(names_of(sequence), ["A", "B"])
        self.assertEqual(errors, [])

    def test_sync_inside_rerun_of_base_init_is_refused(self):
        """Documented limit: the re-run ``BaseEXT.__init__`` frame is an init frame."""
        sequence, owner, errors, _ = make_owner_with_hooks(["A"])
        outcome = {}

        class HookedEXT(BaseEXT):
            network_generating = True

            def __init__(self, own):
                self.ownerComp = own
                self.armed = False
                super().__init__(own, defer_ready=False)
                self.armed = True

            def _refresh_callback_declarations(self):
                if getattr(self, "armed", False):
                    try:
                        SyncSequenceFromNames(self.ownerComp.seq.Item, ["A", "B"])
                    except SequenceInitError as exc:
                        outcome["error"] = exc
                return super()._refresh_callback_declarations()

        ext = HookedEXT(owner)
        BaseEXT.__init__(ext, owner, defer_ready=False)

        self.assertIsInstance(outcome.get("error"), SequenceInitError)
        self.assertEqual(names_of(sequence), ["A"])

    def test_sync_after_a_refused_init_works_because_nothing_is_latched(self):
        sequence, owner, errors, _ = make_owner_with_hooks(["A"])
        ext = NetworkGeneratingEXT(owner, ["A", "B"], when="after")
        self.assertIsNotNone(ext.refusal)

        report = SyncSequenceFromNames(sequence, ["A", "B"])

        self.assertEqual(report["added"], ["B"])
        self.assertEqual(names_of(sequence), ["A", "B"])
        self.assertEqual(len(errors), 1)

    def test_unmarked_extension_is_unrestricted(self):
        sequence, owner, errors, warnings = make_owner_with_hooks(["A"])

        ext = SequenceInitEXT(owner, ["A", "B"], when="after")  # no marker

        self.assertEqual(ext.report["added"], ["B"])
        self.assertEqual(names_of(sequence), ["A", "B"])
        self.assertEqual((errors, warnings), ([], []))

    def test_inheritance_and_opt_out(self):
        sequence, owner, _, _ = make_owner_with_hooks(["A"])
        child = OptedInChildEXT(owner, ["A", "B"], when="after")
        self.assertIsInstance(child.refusal, SequenceInitError)
        self.assertEqual(names_of(sequence), ["A"])

        opted_out = OptedOutChildEXT(owner, ["A", "B"], when="after")
        self.assertIsNone(opted_out.refusal)
        self.assertEqual(names_of(sequence), ["A", "B"])

    def test_marker_must_be_class_level_and_exactly_true(self):
        sequence, owner, _, _ = make_owner_with_hooks(["A"])

        class InstanceMarkerEXT(BaseEXT):
            def __init__(self, own):
                self.ownerComp = own
                self.network_generating = True  # instance attribute: not an opt-in
                self.report = SyncSequenceFromNames(own.seq.Item, ["A", "B"])

        class TruthyEXT(BaseEXT):
            network_generating = "yes"

            def __init__(self, own):
                self.ownerComp = own
                self.report = SyncSequenceFromNames(own.seq.Item, ["A", "B", "C"])

        self.assertEqual(InstanceMarkerEXT(owner).report["added"], ["B"])
        self.assertEqual(TruthyEXT(owner).report["added"], ["C"])
        self.assertEqual(names_of(sequence), ["A", "B", "C"])

    def test_other_owner_sequence_is_not_refused(self):
        sequence, owner, errors, _ = make_owner_with_hooks(["A"])
        other_sequence = make_sequence(["X"])

        ext = NetworkGeneratingEXT(owner, ["X", "Y"], when="after", seq_owner=other_sequence.owner)

        self.assertIsNone(ext.refusal)
        self.assertEqual(names_of(other_sequence), ["X", "Y"])
        self.assertEqual(names_of(sequence), ["A"])
        self.assertEqual(errors, [])

    def test_nested_helper_and_nested_constructor_inside_init_are_refused(self):
        sequence, owner, errors, _ = make_owner_with_hooks(["A"])
        outcome = {}

        def helper(own):
            return SyncSequenceFromNames(own.seq.Item, ["A", "B"])

        class Worker:
            def __init__(self, own):
                self.report = helper(own)

        class NestingEXT(BaseEXT):
            network_generating = True

            def __init__(self, own):
                self.ownerComp = own
                super().__init__(own, defer_ready=False)
                try:
                    Worker(own)
                except SequenceInitError as exc:
                    outcome["error"] = exc
                outcome["listcomp"] = []
                try:
                    [helper(own) for _ in range(1)]
                except SequenceInitError as exc:
                    outcome["listcomp"].append(exc)

        NestingEXT(owner)

        self.assertIsInstance(outcome["error"], SequenceInitError)
        self.assertEqual(len(outcome["listcomp"]), 1)
        self.assertEqual(names_of(sequence), ["A"])
        self.assertEqual(len(errors), 2)

    def test_work_before_super_without_owner_assigned_is_not_seen(self):
        """Documented limit: only ``BaseEXT.__init__`` assigns ``ownerComp`` itself."""
        sequence, owner, _, _ = make_owner_with_hooks(["A"])

        class UnassignedEXT(BaseEXT):
            network_generating = True

            def __init__(self, own):
                self.report = SyncSequenceFromNames(own.seq.Item, ["A", "B"])
                super().__init__(own, defer_ready=False)

        ext = UnassignedEXT(owner)

        self.assertEqual(ext.report["added"], ["B"])
        self.assertEqual(names_of(sequence), ["A", "B"])

    def test_owner_equality_matches_when_wrappers_are_distinct_objects(self):
        sequence, owner, errors, _ = make_owner_with_hooks(["A"])

        class Twin:
            def __eq__(self, other):
                return other is owner

            __hash__ = None

        class TwinEXT(BaseEXT):
            network_generating = True

            def __init__(self):
                self.ownerComp = Twin()
                SyncSequenceFromNames(owner.seq.Item, ["A", "B"])

        with self.assertRaises(SequenceInitError):
            TwinEXT()
        self.assertEqual(names_of(sequence), ["A"])

    def test_clone_guard_takes_precedence_and_init_guard_still_applies_without_it(self):
        sequence, owner, errors, _ = make_owner_with_hooks(["A"])
        armed_clone_of(owner)

        with self.assertRaises(CloneGuardError):
            NetworkGeneratingEXT(owner, ["A", "B"], when="after")
        self.assertEqual(names_of(sequence), ["A"])

        ext = NetworkGeneratingEXT(owner, ["A", "B"], when="after", clone_guard=False)
        self.assertIsInstance(ext.refusal, SequenceInitError)
        self.assertEqual(names_of(sequence), ["A"])

    def test_refusal_still_raises_when_owner_has_no_or_broken_script_error_hook(self):
        sequence = make_sequence(["A"])
        owner = sequence.owner
        if hasattr(owner, "addScriptError"):
            del owner.addScriptError
        ext = NetworkGeneratingEXT(owner, ["A", "B"], when="after")
        self.assertIsInstance(ext.refusal, SequenceInitError)

        def broken(message):
            raise RuntimeError("hook failure")

        owner.addScriptError = broken
        ext = NetworkGeneratingEXT(owner, ["A", "B"], when="after")
        self.assertIsInstance(ext.refusal, SequenceInitError)
        self.assertEqual(names_of(sequence), ["A"])

    def test_refusal_is_raised_through_public_call_tracing(self):
        from td_tools import call_debug

        sequence, owner, _, _ = make_owner_with_hooks(["A"])
        lines = []
        previous_sink = call_debug._debug_sink
        was_enabled = call_debug._global_enabled
        call_debug._set_debug_sink(lines.append)
        call_debug.set_call_debug(True)
        try:
            ext = NetworkGeneratingEXT(owner, ["A", "B"], when="after")
        finally:
            call_debug.set_call_debug(was_enabled)
            call_debug._set_debug_sink(previous_sink)

        self.assertIsInstance(ext.refusal, SequenceInitError)
        self.assertTrue(any("SyncSequenceFromNames" in line for line in lines))
        self.assertEqual(names_of(sequence), ["A"])

    def test_guard_blocks_new_sequence_before_creating_header_or_members(self):
        from td_tools import SequenceInitError

        owner = COMP("controller")
        page = owner.appendCustomPage("Items")
        template = SeqTemplate("Item", blocks=[ParTemplate("Name", par_type="Str")])

        class Generator(BaseEXT):
            network_generating = True

            def __init__(self, comp):
                super().__init__(comp, defer_ready=False)
                template.createPar(page)

        with self.assertRaisesRegex(SequenceInitError, "SeqTemplate.createPar"):
            Generator(owner)
        self.assertIsNone(getattr(owner.seq, "Item", None))
        self.assertFalse(owner.customPars)
        self.assertIsNotNone(template.createPar(page))

    def test_seq_template_reensure_in_opted_in_init_remains_allowed(self):
        """Rechecking an existing schema changes no structure."""
        sequence, owner, errors, _ = make_owner_with_hooks(["A", "B"])
        calls = log_structural_calls(sequence)

        class EnsureEXT(BaseEXT):
            network_generating = True

            def __init__(self, own):
                self.ownerComp = own
                super().__init__(own, defer_ready=False)
                self.again = SeqTemplate(
                    "Item",
                    blocks=[
                        ParTemplate("Name", par_type="Str", default="", readOnly=True),
                        ParTemplate("Value", par_type="Float", default=1.0),
                    ],
                ).createPar(own.customPages["Items"])

        ext = EnsureEXT(owner)

        self.assertIsNone(ext.again)
        self.assertEqual(calls, [])
        self.assertEqual(names_of(sequence), ["A", "B"])
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
