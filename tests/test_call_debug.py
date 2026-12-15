import importlib
import tempfile
from pathlib import Path
import inspect
import unittest
from unittest.mock import patch

import td_tools
import td_tools.devtools  # Import so its public calls register.
from td_tools import BaseEXT, ParTemplate, SeqTemplate
from td_tools import call_debug
from td_tools.call_debug import (
    SUPPORTED_PUBLIC_CALLS,
    _format_argument,
    _reset_call_debug_on_package_load,
    _set_debug_sink,
    registered_public_calls,
    trace_public_class,
)
from td_tools.td_mock import COMP


class BrokenRepr:
    def __repr__(self):
        raise RuntimeError("no repr")


class CallDebugTests(unittest.TestCase):
    def setUp(self):
        _reset_call_debug_on_package_load()
        self.lines = []
        _set_debug_sink(self.lines.append)

    def tearDown(self):
        _reset_call_debug_on_package_load()

    def test_public_call_inventory_is_exact(self):
        self.assertEqual(set(registered_public_calls()), set(SUPPORTED_PUBLIC_CALLS))
        self.assertEqual(len(registered_public_calls()), len(SUPPORTED_PUBLIC_CALLS))

    def test_tracing_is_disabled_by_default_without_formatting(self):
        with patch("td_tools.call_debug._format_argument", side_effect=AssertionError("formatted")):
            ParTemplate("Gain", default=0.5)

        self.assertEqual(self.lines, [])
        self.assertFalse(td_tools.is_call_debug_enabled())

    def test_global_tracing_logs_qualified_name_and_compact_arguments(self):
        td_tools.set_call_debug(True)

        ParTemplate("Gain", default=[0.1, 0.2, 0.3])

        self.assertEqual(len(self.lines), 1)
        self.assertIn("[td_tools.call] ParTemplate.__init__", self.lines[0])
        self.assertIn("name='Gain'", self.lines[0])
        self.assertIn("default=<list len=3>", self.lines[0])

    def test_editor_setup_trace_covers_dry_run_without_writes(self):
        with tempfile.TemporaryDirectory() as folder:
            td_tools.set_call_debug(True)
            try:
                report = td_tools.devtools.setup_vscode(folder, dry_run=True)
            finally:
                td_tools.set_call_debug(False)
            self.assertTrue(report.dry_run)
            self.assertEqual(list(Path(folder).iterdir()), [])
        for name in ("devtools.setup_vscode", "stubs.ensure_typings", "devtools.write_workspace"):
            self.assertTrue(any(f"[td_tools.call] {name}(" in line for line in self.lines), name)

    def test_global_tracing_covers_clone_guard_module_calls(self):
        from td_tools.clone_guard import find_clones

        td_tools.set_call_debug(True)

        find_clones(COMP("master"))

        self.assertEqual(len(self.lines), 1)
        self.assertIn("[td_tools.call] clone_guard.find_clones", self.lines[0])

    def test_parameter_inspection_and_repair_exports_are_traced(self):
        root = COMP("parameter_probe")
        td_tools.set_call_debug(True)

        self.assertEqual(td_tools.inspect_broken_pars(root), [])
        report = td_tools.clear_broken_pars(root)

        self.assertIsInstance(report, td_tools.ClearBrokenParsReport)
        for name in (
            "params.inspect_broken_pars",
            "params.clear_broken_pars",
            "ClearBrokenParsReport.__init__",
        ):
            self.assertTrue(any(line.startswith(f"[td_tools.call] {name}(") for line in self.lines))

    def test_parameter_report_constructors_are_traced(self):
        td_tools.set_call_debug(True)

        td_tools.BrokenPar("/root", "Gain", "BIND", "missing", "missing master", "source")
        td_tools.ParIssue("/root", "Gain", "BIND", "skipped", "recovered")

        self.assertEqual(len(self.lines), 2)
        self.assertTrue(self.lines[0].startswith("[td_tools.call] BrokenPar.__init__("))
        self.assertTrue(self.lines[1].startswith("[td_tools.call] ParIssue.__init__("))

    def test_target_enable_overrides_disabled_global_state(self):
        ext = BaseEXT(COMP("enabled"), defer_ready=False)
        ext.SetCallDebug(True)

        ext.GetPage("Controls")

        self.assertEqual(self.lines, ["[td_tools.call] BaseEXT.GetPage(name='Controls')"])
        self.assertTrue(td_tools.is_call_debug_enabled(target=ext))

    def test_target_disable_overrides_enabled_global_state(self):
        td_tools.set_call_debug(True)
        ext = BaseEXT(COMP("disabled"), defer_ready=False)
        ext.SetCallDebug(False)
        self.lines.clear()

        ext.GetPage("Controls")
        ParTemplate("Gain")

        self.assertEqual(len(self.lines), 1)
        self.assertIn("ParTemplate.__init__", self.lines[0])
        self.assertFalse(td_tools.is_call_debug_enabled(target=ext))

    def test_clearing_target_override_inherits_global_state(self):
        td_tools.set_call_debug(True)
        ext = BaseEXT(COMP("inherit"), defer_ready=False)
        ext.SetCallDebug(False)
        ext.SetCallDebug(None)
        self.lines.clear()

        ext.GetPage("Controls")

        self.assertEqual(self.lines, ["[td_tools.call] BaseEXT.GetPage(name='Controls')"])

    def test_nested_module_calls_inherit_instance_scope(self):
        ext = BaseEXT(COMP("nested"), defer_ready=False)
        ext.SetCallDebug(True)
        ext._stubs_enabled = True

        ext.UpdateStubs()

        self.assertEqual(
            self.lines,
            [
                "[td_tools.call] BaseEXT.UpdateStubs()",
                "[td_tools.call] stubs.project_folder()",
            ],
        )

    def test_target_context_does_not_leak_between_instances(self):
        enabled = BaseEXT(COMP("enabled"), defer_ready=False)
        disabled = BaseEXT(COMP("disabled"), defer_ready=False)
        enabled.SetCallDebug(True)

        enabled.GetPage("Enabled")
        disabled.GetPage("Disabled")

        self.assertEqual(self.lines, ["[td_tools.call] BaseEXT.GetPage(name='Enabled')"])

    def _synthetic_classmethod_helper(self):
        """Build a throwaway traced class without leaking into the public inventory."""
        saved = set(call_debug._registered_calls)
        self.addCleanup(lambda: (call_debug._registered_calls.clear(),
                                 call_debug._registered_calls.update(saved)))

        @trace_public_class(class_target_attr="TARGET")
        class SyntheticHelper:
            TARGET = None

            @classmethod
            def Init(cls, extension_self, ownerComp):
                cls.TARGET = extension_self
                cls.Follow()

            @classmethod
            def Follow(cls):
                return None

        return SyntheticHelper

    def test_classmethod_tracing_uses_extension_target_override(self):
        helper = self._synthetic_classmethod_helper()
        extension = type("ExampleEXT", (), {})()
        td_tools.set_call_debug(True, target=extension)

        helper.Init(extension, COMP("helper"))

        self.assertTrue(any("SyntheticHelper.Init" in line for line in self.lines))
        self.assertTrue(any("SyntheticHelper.Follow" in line for line in self.lines))

    def test_wrapper_preserves_public_signatures_and_descriptors(self):
        helper = self._synthetic_classmethod_helper()
        self.assertEqual(tuple(inspect.signature(BaseEXT.GetPage).parameters), ("self", "name"))
        self.assertEqual(
            tuple(inspect.signature(helper.Init).parameters),
            ("extension_self", "ownerComp"),
        )
        self.assertIn("name", inspect.signature(ParTemplate).parameters)
        self.assertIsInstance(helper.__dict__["Init"], classmethod)

    def test_inventory_has_no_custom_par_helper_compat_entries(self):
        self.assertFalse(any(name.startswith("CustomParHelper.") for name in SUPPORTED_PUBLIC_CALLS))
        self.assertFalse(any(name.startswith("CustomParHelper.") for name in registered_public_calls()))

    def test_original_exception_propagates_unchanged(self):
        td_tools.set_call_debug(True)
        template = SeqTemplate("Block", [], numBlocks=0)
        self.lines.clear()

        with self.assertRaisesRegex(ValueError, "at least 1"):
            template.createPar(object())

        self.assertEqual(len(self.lines), 1)
        self.assertTrue(self.lines[0].startswith("[td_tools.call] SeqTemplate.createPar(page=<object object at"))

    def test_debug_sink_failure_does_not_change_call_behavior(self):
        td_tools.set_call_debug(True)

        def fail(_message):
            raise RuntimeError("sink failed")

        _set_debug_sink(fail)
        template = ParTemplate("Gain")

        self.assertEqual(template.name, "Gain")

    def test_argument_formatting_redacts_truncates_and_survives_bad_repr(self):
        self.assertEqual(_format_argument("api_token", "sensitive"), "<redacted>")
        self.assertLessEqual(len(_format_argument("value", "x" * 200)), 96)
        self.assertEqual(_format_argument("value", BrokenRepr()), "<BrokenRepr repr unavailable>")

    def test_global_state_resets_when_package_is_reloaded(self):
        td_tools.set_call_debug(True)
        self.assertTrue(td_tools.is_call_debug_enabled())

        importlib.reload(td_tools)

        self.assertFalse(td_tools.is_call_debug_enabled())

    def test_global_state_rejects_none_and_target_accepts_none(self):
        with self.assertRaisesRegex(TypeError, "global call debug state"):
            td_tools.set_call_debug(None)

        ext = BaseEXT(COMP("clear"), defer_ready=False)
        td_tools.set_call_debug(None, target=ext)
        self.assertFalse(td_tools.is_call_debug_enabled(target=ext))


if __name__ == "__main__":
    unittest.main()
