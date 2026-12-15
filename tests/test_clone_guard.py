import unittest

from td_tools import clone_guard
from td_tools.clone_guard import (
    CloneGuardError,
    clone_guard_reason,
    find_clones,
    is_armed_clone_of,
    report_clone_guard_error,
)
from td_tools.td_mock import COMP, Par


def make_clone(name, master, *, enabled=True):
    clone = COMP(name)
    clone.par.add("clone", Par("clone", master, owner=clone))
    clone.par.add("enablecloning", Par("enablecloning", enabled, owner=clone))
    return clone


class FindClonesTests(unittest.TestCase):
    def test_returns_only_armed_clones_by_default(self):
        master = COMP("master")
        armed = make_clone("armed", master, enabled=True)
        disarmed = make_clone("disarmed", master, enabled=False)
        master.clones = [armed, disarmed]

        self.assertEqual(find_clones(master), [armed])

    def test_armed_only_false_returns_every_clone(self):
        master = COMP("master")
        armed = make_clone("armed", master, enabled=True)
        disarmed = make_clone("disarmed", master, enabled=False)
        master.clones = [armed, disarmed]

        self.assertEqual(find_clones(master, armed_only=False), [armed, disarmed])

    def test_no_clones_attribute_returns_empty_list(self):
        master = COMP("master")
        del master.clones

        self.assertEqual(find_clones(master), [])

    def test_empty_clones_list_returns_empty_list(self):
        master = COMP("master")

        self.assertEqual(find_clones(master), [])


class IsArmedCloneOfTests(unittest.TestCase):
    def test_no_clone_par_returns_none(self):
        op = COMP("plain")
        self.assertIsNone(is_armed_clone_of(op))

    def test_blank_clone_par_returns_none(self):
        op = COMP("plain")
        op.par.add("clone", Par("clone", "", owner=op))
        self.assertIsNone(is_armed_clone_of(op))

    def test_clone_set_but_disarmed_returns_none(self):
        master = COMP("master")
        clone = make_clone("clone", master, enabled=False)
        self.assertIsNone(is_armed_clone_of(clone))

    def test_clone_set_and_armed_returns_master(self):
        master = COMP("master")
        clone = make_clone("clone", master, enabled=True)
        self.assertIs(is_armed_clone_of(clone), master)

    def test_no_enablecloning_par_treats_clone_as_armed(self):
        master = COMP("master")
        clone = COMP("clone")
        clone.par.add("clone", Par("clone", master, owner=clone))
        self.assertIs(is_armed_clone_of(clone), master)

    def test_master_argument_filters_to_exact_match(self):
        master = COMP("master")
        other = COMP("other")
        clone = make_clone("clone", master, enabled=True)

        self.assertIs(is_armed_clone_of(clone, master=master), master)
        self.assertIsNone(is_armed_clone_of(clone, master=other))


class CloneGuardReasonTests(unittest.TestCase):
    def test_returns_none_when_no_clones_involved(self):
        owner = COMP("owner")
        self.assertIsNone(clone_guard_reason(owner))

    def test_owner_itself_armed_clone_is_refused(self):
        master = COMP("master")
        owner = make_clone("owner", master, enabled=True)

        reason = clone_guard_reason(owner)

        self.assertIsNotNone(reason)
        self.assertIn("armed clone", reason)

    def test_armed_clones_of_owner_are_refused(self):
        owner = COMP("owner")
        armed = make_clone("armed", owner, enabled=True)
        disarmed = make_clone("disarmed", owner, enabled=False)
        owner.clones = [armed, disarmed]

        reason = clone_guard_reason(owner)

        self.assertIsNotNone(reason)
        self.assertIn("armed", reason)

    def test_disarmed_clone_only_is_safe(self):
        owner = COMP("owner")
        disarmed = make_clone("disarmed", owner, enabled=False)
        owner.clones = [disarmed]

        self.assertIsNone(clone_guard_reason(owner))

    def test_nested_clone_chain_resolves_one_hop_only(self):
        # a <- b (armed) <- c (armed): each guard operates on its own direct
        # master, not the whole chain -- that is sufficient because each
        # COMP's own structural changes only propagate to its own direct
        # armed clones.
        a = COMP("a")
        b = make_clone("b", a, enabled=True)
        c = make_clone("c", b, enabled=True)
        a.clones = [b]
        b.clones = [c]

        self.assertIs(is_armed_clone_of(c), b)
        self.assertIsNone(is_armed_clone_of(c, master=a))
        reason_c = clone_guard_reason(c)
        self.assertIn("/b", reason_c)
        self.assertNotIn("/a", reason_c)
        reason_b = clone_guard_reason(b)
        self.assertIn("/a", reason_b)


class ReportCloneGuardErrorTests(unittest.TestCase):
    def test_calls_add_script_error_when_available(self):
        calls = []

        class Reportable:
            def addScriptError(self, message):
                calls.append(message)

        report_clone_guard_error(Reportable(), "structural sequence work refused: reason")

        self.assertEqual(calls, ["structural sequence work refused: reason"])

    def test_warning_uses_warning_sink_without_script_error(self):
        errors = []
        warnings = []

        class Reportable:
            addScriptError = staticmethod(errors.append)
            addScriptWarning = staticmethod(warnings.append)

        report_clone_guard_error(Reportable(), "clone advisory", warning=True)

        self.assertEqual(warnings, ["clone advisory"])
        self.assertEqual(errors, [])

    def test_missing_warning_sink_does_not_fall_back_to_error(self):
        errors = []

        class Reportable:
            addScriptError = staticmethod(errors.append)

        report_clone_guard_error(Reportable(), "clone advisory", warning=True)

        self.assertEqual(errors, [])

    def test_swallows_errors_when_add_script_error_missing(self):
        report_clone_guard_error(object(), "reason")  # must not raise

    def test_calls_debug_sink(self):
        lines = []
        original = clone_guard.debug
        clone_guard.debug = lines.append
        try:
            report_clone_guard_error(object(), "reason text")
        finally:
            clone_guard.debug = original

        self.assertEqual(len(lines), 1)
        self.assertIn("reason text", lines[0])
        self.assertIn("[td_tools.clone_guard]", lines[0])


class CloneGuardErrorTests(unittest.TestCase):
    def test_is_a_runtime_error(self):
        self.assertTrue(issubclass(CloneGuardError, RuntimeError))


if __name__ == "__main__":
    unittest.main()
