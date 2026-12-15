"""Native selector bodies and explicit property refresh; no TD cache emulation."""

import unittest
import subprocess
import sys
from unittest.mock import patch
from types import SimpleNamespace

from td_tools.base import BaseEXT
from td_tools.parhelper import ParTemplate
from td_tools.td_mock import COMP, ParMode


class CountingPars(list):
    def __init__(self, values):
        super().__init__(values)
        self.scans = 0

    def __iter__(self):
        self.scans += 1
        return super().__iter__()


class SelectorEXT(BaseEXT):
    def __init__(self, owner, **kwargs):
        self.events = []
        super().__init__(owner, par_callback_on=True, defer_ready=False, **kwargs)

    def onValueChange(self, par, val, prev):
        self.events.append((par.name, val))

    def onParReset(self):
        self.events.append("pulse")

    def onParGroupColor(self, values):
        self.events.append(("group", values))

    def onSeqBlockNvalue(self, idx, val):
        self.events.append(("seq", idx, val))

    def onSeqBlockN(self, idx):
        self.events.append(("block", idx))


def fixture(**kwargs):
    owner = COMP("selectors")
    page = owner.appendCustomPage("Controls")
    for name, kind in (("Speed", "Float"), ("Reset", "Pulse"), ("Color", "RGB")):
        ParTemplate(name, par_type=kind, default=1).createPar(page)
    par = page.appendPar("Block0value", par_type="Float")
    par.sequence = object()
    owner.customPars = CountingPars(owner.customPars)
    ext = SelectorEXT(owner, **kwargs)
    return owner, ext


def selection(ext, node):
    """Evaluate the generated body only; this does not model TD dependencies."""
    package = ext.ownerComp.op("tdtools_callbacks")
    namespace = {}
    exec(package.op("BaseEXTCallbacks").text, namespace)

    def try_except(callback, fallback):
        try:
            return callback()
        except Exception:
            return fallback

    return eval(package.op(node).par.pars.expr, {
        "me": package.op(node),
        "mod": lambda name: SimpleNamespace(**namespace),
        "tdu": SimpleNamespace(tryExcept=try_except),
    })


class NativeSelectorTests(unittest.TestCase):
    def test_native_runtime_import_does_not_require_parmode_on_td(self):
        code = """
import sys, types
from td_tools.td_mock import COMP, OP, Par, ParMode
td = types.ModuleType('td')
td.COMP, td.OP, td.Par = COMP, OP, Par
td.run = lambda *args, **kwargs: None
definitions = types.ModuleType('tdutils.TDDefinitions')
definitions.ParMode = ParMode
sys.modules['td'] = td
sys.modules['tdutils'] = types.ModuleType('tdutils')
sys.modules['tdutils.TDDefinitions'] = definitions
del sys.modules['td_tools.base']
import td_tools.base as base
assert base.run is td.run
assert base.ParMode is definitions.ParMode
"""
        subprocess.run([sys.executable, '-c', code], check=True, capture_output=True)

    def test_value_dispatch_and_property_access_do_not_enumerate_schema(self):
        for kwargs in ({}, {"callback_dat_mode": "package"}, {"direct_extension_callbacks": True}):
            with self.subTest(kwargs=kwargs):
                owner, ext = fixture(**kwargs)
                scans = owner.customPars.scans
                with patch.object(ext, "_install_custom_par_properties", side_effect=AssertionError("scan")):
                    for value in range(20):
                        owner.par.Speed.val = value
                        self.assertEqual(ext.evalSpeed, value)
                        ext.HandleParValueChange(owner.par.Speed, value - 1)
                        ext.HandleParPulse(owner.par.Reset)
                        ext.HandleParGroupValuesChanged([(owner.par.Colorx, 0), (owner.par.Colory, 0)])
                        ext.HandleParValueChange(owner.par.Block0value, 0)
                        ext.HandleSeqValuesChanged([(owner.par.Block0value, 0)])
                self.assertEqual(owner.customPars.scans, scans)
                self.assertEqual(len(ext.events), 100)

    def test_native_expressions_keep_distinct_callback_and_property_filters(self):
        owner, ext = fixture(callback_dat_mode="package", par_callbacks=["Speed", "Color*"],
                             except_callbacks=["Colory"], par_properties=["Reset"])
        self.assertEqual(selection(ext, "extParExec"), "Speed Colorx Colorz")
        self.assertEqual(selection(ext, "extParGroupExec"), "Colorx Colorz")
        self.assertEqual(selection(ext, "extSeqParExec"), "Block0value")
        self.assertEqual(ext.parReset, owner.par.Reset)
        package = owner.op("tdtools_callbacks")
        self.assertIsNone(package.op("extParameter"))
        self.assertIsNone(package.op("extParPropDatExec"))
        self.assertFalse(hasattr(ext, "_parameter_rosters"))
        self.assertFalse(hasattr(ext, "_schema_observer_text"))

    def test_explicit_refresh_installs_new_properties_and_reassigns_expressions(self):
        owner, ext = fixture(callback_dat_mode="package")
        ParTemplate("Lateexplicit", par_type="Float", default=3).createPar(owner.customPages[0])
        self.assertNotIn("evalLateexplicit", type(ext).__dict__)
        ext.HandleCustomParsChanged()
        self.assertEqual(ext.evalLateexplicit, 3)
        self.assertIn("Lateexplicit", selection(ext, "extParExec"))
        ext._except_callbacks.append("Speed")
        ext.HandleCustomParsChanged()
        self.assertNotIn("Speed", selection(ext, "extParExec").split())
        self.assertEqual(ext.evalSpeed, 1)

    def test_nested_suspend_refreshes_once_and_restores_actives_on_exception(self):
        owner, ext = fixture(callback_dat_mode="package")
        package = owner.op("tdtools_callbacks")
        package.op("extParGroupExec").par.active.val = False
        with patch.object(ext, "_install_custom_par_properties", wraps=ext._install_custom_par_properties) as refresh:
            with self.assertRaisesRegex(RuntimeError, "stop"):
                with ext.SuspendCallbacks():
                    with ext.SuspendCallbacks():
                        ParTemplate("Latesuspended", par_type="Float", default=3).createPar(owner.customPages[0])
                        ext.HandleCustomParsChanged()
                        self.assertEqual(refresh.call_count, 0)
                    raise RuntimeError("stop")
            self.assertEqual(refresh.call_count, 1)
        self.assertEqual(ext.evalLatesuspended, 3)
        self.assertTrue(package.op("extParExec").par.active.eval())
        self.assertFalse(package.op("extParGroupExec").par.active.eval())

    def test_same_class_owners_keep_independent_filter_selection(self):
        first, ext1 = fixture(callback_dat_mode="package")
        second, ext2 = fixture(callback_dat_mode="package", par_callbacks=["Reset"])
        ext1._except_callbacks.append("Speed")
        ext1.HandleCustomParsChanged()
        self.assertNotIn("Speed", selection(ext1, "extParExec").split())
        self.assertEqual(selection(ext2, "extParExec"), "Reset")
        self.assertEqual(ext1.evalSpeed, 1)

    def test_properties_disabled_stay_disabled_after_refresh(self):
        owner = COMP("disabled")
        page = owner.appendCustomPage("Controls")
        ext = BaseEXT(owner, enable_properties=False, callback_dat_mode="package", defer_ready=False)
        ParTemplate("Uniquedisabled", par_type="Float", default=2).createPar(page)
        ext.HandleCustomParsChanged()
        self.assertNotIn("evalUniquedisabled", BaseEXT.__dict__)

    def test_reinit_removes_legacy_observers_and_preserves_suspension(self):
        owner, ext = fixture(callback_dat_mode="package")
        package = owner.op("tdtools_callbacks")
        observer = package.create("parameterDAT", "extParameter")
        legacy = package.create("datexecuteDAT", "extParPropDatExec")
        legacy.dock = observer
        ext._parameter_rosters = {"callbacks": ("Speed",)}
        ext._schema_observer_text = "old table"
        package.op("extParExec").par.pars.mode = ParMode.CONSTANT
        package.op("extParExec").par.pars.val = "Speed"
        with ext.SuspendCallbacks():
            # Simulate the old version's saved watcher reference during migration.
            ext._suspended_callback_actives.append((legacy, True))
            BaseEXT.__init__(ext, owner, par_callback_on=True, callback_dat_mode="package", defer_ready=False)
            self.assertIsNone(package.op("extParameter"))
            self.assertIsNone(package.op("extParPropDatExec"))
            self.assertFalse(hasattr(ext, "_parameter_rosters"))
            self.assertFalse(hasattr(ext, "_schema_observer_text"))
            self.assertFalse(package.op("extParExec").par.active.eval())
            self.assertEqual(package.op("extParExec").par.pars.mode, ParMode.EXPRESSION)
        self.assertTrue(package.op("extParExec").par.active.eval())

    def test_empty_constructor_lists_select_all_but_exclusions_can_select_none(self):
        owner, ext = fixture(callback_dat_mode="package", par_callbacks=[], par_properties=[])
        self.assertIn("Speed", selection(ext, "extParExec"))
        ext._except_callbacks[:] = ["*"]
        ext.HandleCustomParsChanged()
        self.assertEqual(selection(ext, "extParExec"), "")
        self.assertEqual(owner.op("tdtools_callbacks").op("extParExec").par.pars.mode, ParMode.EXPRESSION)

    def test_page_reassignment_and_removal_are_read_by_expression_body(self):
        owner, ext = fixture(callback_dat_mode="package", except_pages=["Skip*"])
        owner.par.Speed.page = owner.appendCustomPage("Skipped")
        owner.customPars.remove(owner.par.Reset)
        self.assertNotIn("Speed", selection(ext, "extParExec"))
        self.assertNotIn("Reset", selection(ext, "extParExec"))

    def test_missing_owner_instance_selects_nothing(self):
        owner, ext = fixture(callback_dat_mode="package")
        owner.storage.pop(BaseEXT.STORAGE_KEY)
        self.assertEqual(selection(ext, "extParExec"), "")
