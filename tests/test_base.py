import unittest
from unittest.mock import patch

from td_tools.base import BaseEXT
from td_tools.parhelper import ParTemplate
from td_tools.td_mock import COMP, Par, ParMode


class ExampleEXT(BaseEXT):
    def __init__(self, owner, **kwargs):
        self.value_changes = []
        self.group_changes = []
        self.pulses = []
        self.general_changes = []
        super().__init__(owner, par_callback_on=True, defer_ready=False, **kwargs)

    def onParThreshold(self, value):
        self.value_changes.append(value)

    def onParGroupColor(self, group, value):
        self.group_changes.append((group.name, value))

    def onParReset(self, par):
        self.pulses.append(par.name)

    def onValueChange(self, par, value, prev):
        self.general_changes.append((par.name, value, prev))


class SequenceStressEXT(BaseEXT):
    def __init__(self, owner, **kwargs):
        self.events = []
        super().__init__(owner, par_callback_on=True, defer_ready=False, **kwargs)

    def onSeqBlockNvalue(self, par, idx, val, prev):
        self.events.append(("seqpar-exact", par.name, idx, val, prev))

    def onSeqBlockNLabel(self, par, idx, val, prev):
        self.events.append(("seqpar-cap", par.name, idx, val, prev))

    def onSeqBlockN(self, idx):
        self.events.append(("seqblock", idx))

    def onValueChange(self, par, val, prev):
        self.events.append(("general", par.name, val, prev))


def add_sequence_par(page, name, default):
    par = page.appendPar(name, par_type="Float" if isinstance(default, float) else "Str")
    par.val = default
    par.default = default
    par.sequence = object()
    return par


class BaseEXTTests(unittest.TestCase):
    def test_base_ext_adds_eval_and_par_properties(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)

        ext = ExampleEXT(comp)

        self.assertEqual(ext.evalThreshold, 0.5)
        ext.evalThreshold = 0.75
        self.assertEqual(comp.par.Threshold.val, 0.75)
        self.assertIs(ext.parThreshold, comp.par.Threshold)

    def test_par_property_respects_expression_mode(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        ext = ExampleEXT(comp)

        comp.par.Threshold.mode = ParMode.EXPRESSION
        ext.parThreshold = 1.0

        self.assertEqual(comp.par.Threshold.val, 0.5)

    def test_value_and_group_dispatch(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        color = ParTemplate("Color", par_type="RGB", default=1.0).createPar(page)
        ext = ExampleEXT(comp)

        comp.par.Threshold.val = 0.9
        ext.dispatch_par_value_change(comp.par.Threshold, prev=0.5)
        ext.dispatch_par_group_values_changed([(color[0], 0.0), (color[1], 0.0)])

        self.assertEqual(ext.value_changes, [0.9])
        self.assertEqual(ext.group_changes, [("Color", [1.0, 1.0, 1.0])])

    def test_batched_value_changes_forward_individual_and_group_callbacks(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        color = ParTemplate("Color", par_type="RGB", default=1.0).createPar(page)
        ext = ExampleEXT(comp)

        comp.par.Threshold.val = 0.8
        color[0].val = 0.25
        color[1].val = 0.5
        ext.dispatch_par_values_changed([(comp.par.Threshold, 0.5), (color[0], 1.0), (color[1], 1.0)])

        self.assertEqual(ext.value_changes, [0.8])
        self.assertEqual(ext.group_changes, [("Color", [0.25, 0.5, 1.0])])

    def test_td_parameter_execute_handlers_forward_to_dispatchers(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        ParTemplate("Reset", par_type="Pulse").createPar(page)
        ext = ExampleEXT(comp)

        comp.par.Threshold.val = 0.7
        ext.HandleParValueChange(comp.par.Threshold, prev=0.5)
        ext.HandleParPulse(comp.par.Reset)

        self.assertEqual(ext.value_changes, [0.7])
        self.assertEqual(ext.pulses, ["Reset"])

    def test_par_callback_on_creates_parameter_execute_dats_and_stores_instance(self):
        parent_net = COMP("parent_net")
        comp = COMP("example")
        comp._parent = parent_net
        parent_net.children["example"] = comp
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        ext = ExampleEXT(comp)

        helper = parent_net.op("example_tdtools_callbacks")
        module = helper.op("tdtools_BaseEXT")
        par_exec = helper.op("extParExec")
        group_exec = helper.op("extParGroupExec")
        seq_exec = helper.op("extSeqParExec")

        self.assertIs(comp.fetch("td_tools_base_ext"), ext)
        self.assertIsNone(comp.storage_startup["td_tools_base_ext"])
        self.assertIsNotNone(helper)
        self.assertIs(helper.dock, comp)
        self.assertFalse(helper.showDocked)
        self.assertIn("tdxn_exclude", helper.tags)
        self.assertNotIn("tox", helper.tags)
        self.assertEqual((helper.nodeX, helper.nodeY), (comp.nodeX, comp.nodeY - 200))
        self.assertIsNotNone(module)
        self.assertIs(module.dock, helper)
        self.assertIn("tdxn_exclude:dat_content", module.tags)
        self.assertEqual((module.nodeX, module.nodeY), (0, 0))
        self.assertIn("def HandleParPulse(exec_dat, par):", module.text)
        self.assertIn("def HandleSeqValuesChanged(exec_dat, changes):", module.text)
        self.assertIn('owner.fetch("td_tools_base_ext", search=False)', module.text)
        self.assertIsNotNone(par_exec)
        self.assertIsNotNone(group_exec)
        self.assertIsNotNone(seq_exec)
        for dat in (par_exec, group_exec, seq_exec):
            self.assertIn("tdxn_exclude:dat_content", dat.tags)
        self.assertTrue(par_exec.par.active.val)
        self.assertIs(par_exec.par.op.val, comp)
        self.assertIs(par_exec.par.ops.val, comp)
        self.assertEqual(par_exec.par.pars.mode, ParMode.EXPRESSION)
        self.assertIn("tdu.tryExcept", par_exec.par.pars.expr)
        self.assertIn("fetch('td_tools_base_ext', None, search=False)", par_exec.par.pars.expr)
        self.assertIn("_should_include_callback(_par)", par_exec.par.pars.expr)
        self.assertTrue(par_exec.par.custom.val)
        self.assertFalse(par_exec.par.builtin.val)
        self.assertTrue(par_exec.par.valuechange.val)
        self.assertTrue(par_exec.par.onpulse.val)
        self.assertTrue(par_exec.par.pulse.val)
        self.assertFalse(par_exec.par.valueschanged.val)
        self.assertTrue(group_exec.par.valueschanged.val)
        self.assertTrue(seq_exec.par.valueschanged.val)
        self.assertEqual(group_exec.par.pars.mode, ParMode.EXPRESSION)
        self.assertIn("customParGroups", group_exec.par.pars.expr)
        self.assertEqual(seq_exec.par.pars.mode, ParMode.EXPRESSION)
        self.assertIn("sequence_pattern.match(_par.name)", seq_exec.par.pars.expr)
        self.assertEqual((par_exec.nodeX, par_exec.nodeY), (0, -200))
        self.assertEqual((group_exec.nodeX, group_exec.nodeY), (200, -200))
        self.assertEqual((seq_exec.nodeX, seq_exec.nodeY), (400, -200))
        self.assertIs(par_exec.parent(), helper)
        self.assertIs(group_exec.parent(), helper)
        self.assertIs(seq_exec.parent(), helper)
        self.assertIs(par_exec.dock, module)
        self.assertIs(group_exec.dock, module)
        self.assertIs(seq_exec.dock, module)
        self.assertIn("package = mod(me.dock.name)", par_exec.text)
        self.assertIn("package.HandleParValueChange(me, par, prev)", par_exec.text)
        self.assertIn("package.HandleParPulse(me, par)", par_exec.text)
        self.assertIn("package.HandleParValuesChanged(me, changes)", group_exec.text)
        self.assertIn("package.HandleSeqValuesChanged(me, changes)", seq_exec.text)
        self.assertNotIn("CustomParHelper", par_exec.text)

    def test_callback_dats_can_skip_groups_and_sequences(self):
        parent_net = COMP("parent_net")
        comp = COMP("example")
        comp._parent = parent_net
        parent_net.children["example"] = comp
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        ExampleEXT(comp, enable_parGroups=False, enable_seq=False)

        helper = parent_net.op("example_tdtools_callbacks")
        self.assertIsNotNone(helper.op("extParExec"))
        self.assertIsNone(helper.op("extParGroupExec"))
        self.assertIsNone(helper.op("extSeqParExec"))

    def test_direct_extension_callbacks_generate_simple_par_exec(self):
        parent_net = COMP("parent_net")
        comp = COMP("example")
        comp._parent = parent_net
        parent_net.children["example"] = comp
        page = comp.appendCustomPage("Controls")
        ParTemplate("Connect", par_type="Pulse").createPar(page)
        ExampleEXT(comp, direct_extension_callbacks=True)

        helper = parent_net.op("example_tdtools_callbacks")
        par_exec = helper.op("extParExec")

        self.assertIsNotNone(par_exec)
        self.assertIsNone(helper.op("tdtools_BaseEXT"))
        self.assertIsNone(helper.op("extParGroupExec"))
        self.assertIsNone(helper.op("extSeqParExec"))
        self.assertEqual(par_exec.par.pars.mode, ParMode.EXPRESSION)
        self.assertIn("tdu.tryExcept", par_exec.par.pars.expr)
        self.assertNotIn("me.dock", par_exec.par.pars.expr)
        self.assertIs(par_exec.par.op.val, comp)
        self.assertIn("comp = op(me.par.op)", par_exec.text)
        self.assertIn("getattr(comp, par.name)()", par_exec.text)
        self.assertIn("def onExpressionChange(par, val, prev):", par_exec.text)
        self.assertIn("def onEnableChange(par, val, prev):", par_exec.text)
        self.assertIsNone(par_exec.dock)

    def test_generated_parameter_execute_code_fetches_exact_watched_owner(self):
        parent_net = COMP("parent_net")
        comp = COMP("example")
        comp._parent = parent_net
        parent_net.children["example"] = comp
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        ParTemplate("Reset", par_type="Pulse").createPar(page)
        ext = ExampleEXT(comp)
        helper = parent_net.op("example_tdtools_callbacks")
        module = helper.op("tdtools_BaseEXT")
        par_exec = helper.op("extParExec")

        class ModResolver:
            def __call__(self, name):
                self.name = name
                module_namespace = {}
                exec(module.text, module_namespace)
                return type("Module", (), module_namespace)

        namespace = {"me": par_exec, "mod": ModResolver()}
        exec(par_exec.text, namespace)
        namespace["onValueChange"](comp.par.Threshold, 0.5)
        namespace["onPulse"](comp.par.Reset)

        self.assertEqual(ext.value_changes, [0.5])
        self.assertEqual(ext.pulses, ["Reset"])

    def test_sequence_callbacks_dispatch_parameter_and_block_events_once_per_block(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")
        block1_value = add_sequence_par(page, "Block1value", 1.0)
        block1_label = add_sequence_par(page, "Block1label", "a")
        block2_value = add_sequence_par(page, "Block2value", 2.0)
        ext = SequenceStressEXT(comp)

        block1_value.val = 1.5
        block1_label.val = "b"
        block2_value.val = 2.5
        ext.HandleParValueChange(block1_value, prev=1.0)
        ext.HandleParValueChange(block1_label, prev="a")
        ext.HandleSeqValuesChanged([
            (block1_value, 1.0),
            (block1_label, "a"),
            (block1_value, 1.25),
            (block2_value, 2.0),
        ])

        self.assertEqual(
            ext.events,
            [
                ("seqpar-exact", "Block1value", 1, 1.5, 1.0),
                ("seqpar-cap", "Block1label", 1, "b", "a"),
                ("seqblock", 1),
                ("seqblock", 2),
            ],
        )

    def test_sequence_callbacks_strip_repeated_td_sequence_prefix(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")
        block0_value = add_sequence_par(page, "Block0blockvalue", 1.0)
        block0_label = add_sequence_par(page, "Block0blocklabel", "a")
        ext = SequenceStressEXT(comp)

        block0_value.val = 1.5
        block0_label.val = "b"
        ext.HandleParValueChange(block0_value, prev=1.0)
        ext.HandleParValueChange(block0_label, prev="a")

        self.assertEqual(
            ext.events,
            [
                ("seqpar-exact", "Block0blockvalue", 0, 1.5, 1.0),
                ("seqpar-cap", "Block0blocklabel", 0, "b", "a"),
            ],
        )

    def test_sequence_callbacks_respect_filters(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")
        block1_value = add_sequence_par(page, "Block1value", 1.0)
        ext = SequenceStressEXT(comp, except_sequences=["Block"])

        block1_value.val = 1.5
        ext.HandleParValueChange(block1_value, prev=1.0)
        ext.HandleSeqValuesChanged([(block1_value, 1.0)])

        self.assertEqual(ext.events, [])

    def test_multiple_extensions_get_isolated_callback_helpers(self):
        parent_net = COMP("parent_net")
        first = COMP("first")
        second = COMP("second")
        first._parent = parent_net
        second._parent = parent_net
        parent_net.children["first"] = first
        parent_net.children["second"] = second
        first_page = first.appendCustomPage("Controls")
        second_page = second.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(first_page)
        ParTemplate("Threshold", par_type="Float", default=0.25).createPar(second_page)
        first_ext = ExampleEXT(first)
        second_ext = ExampleEXT(second)

        first_helper = parent_net.op("first_tdtools_callbacks")
        second_helper = parent_net.op("second_tdtools_callbacks")
        first_module = first_helper.op("tdtools_BaseEXT")
        second_module = second_helper.op("tdtools_BaseEXT")
        first_par_exec = first_helper.op("extParExec")
        second_par_exec = second_helper.op("extParExec")

        self.assertIsNot(first_helper, second_helper)
        self.assertIs(first_helper.dock, first)
        self.assertIs(second_helper.dock, second)
        self.assertIs(first_par_exec.par.op.val, first)
        self.assertIs(second_par_exec.par.op.val, second)

        class ModResolver:
            def __init__(self, module):
                self.module = module

            def __call__(self, name):
                self.name = name
                module_namespace = {}
                exec(self.module.text, module_namespace)
                return type("Module", (), module_namespace)

        first_namespace = {"me": first_par_exec, "mod": ModResolver(first_module)}
        second_namespace = {"me": second_par_exec, "mod": ModResolver(second_module)}
        exec(first_par_exec.text, first_namespace)
        exec(second_par_exec.text, second_namespace)
        first.par.Threshold.val = 0.75
        second.par.Threshold.val = 0.9
        first_namespace["onValueChange"](first.par.Threshold, 0.5)
        second_namespace["onValueChange"](second.par.Threshold, 0.25)

        self.assertEqual(first_ext.value_changes, [0.75])
        self.assertEqual(second_ext.value_changes, [0.9])

    def test_package_callback_mode_creates_docked_callback_package(self):
        parent_net = COMP("parent_net")
        comp = COMP("example")
        comp._parent = parent_net
        parent_net.children["example"] = comp
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        ParTemplate("Color", par_type="RGB", default=1.0).createPar(page)
        ext = ExampleEXT(comp, callback_dat_mode="package")

        package = comp.op("tdtools_callbacks")
        module = package.op("BaseEXTCallbacks")
        par_exec = package.op("extParExec")
        group_exec = package.op("extParGroupExec")
        seq_exec = package.op("extSeqParExec")
        parameter_dat = package.op("extParameter")
        prop_exec = package.op("extParPropDatExec")

        self.assertIs(comp.fetch("td_tools_base_ext"), ext)
        self.assertIsNotNone(package)
        self.assertIsNone(package.dock)
        self.assertIn("tdxn_exclude", package.tags)
        self.assertNotIn("tox", package.tags)
        self.assertNotIn("tdn_exclude", package.tags)
        self.assertEqual((package.nodeX, package.nodeY), (0, -200))
        self.assertIsNotNone(module)
        self.assertIn("class BaseEXTCallbacks", module.text)
        for dat in (module, par_exec, group_exec, seq_exec):
            self.assertIn("tdxn_exclude:dat_content", dat.tags)
        self.assertIsNotNone(par_exec)
        self.assertIsNotNone(group_exec)
        self.assertIsNotNone(seq_exec)
        self.assertIsNone(parameter_dat)
        self.assertIsNone(prop_exec)
        self.assertIs(par_exec.dock, module)
        self.assertIs(group_exec.dock, module)
        self.assertIs(seq_exec.dock, module)
        self.assertTrue(par_exec.par.active.val)
        self.assertTrue(par_exec.par.valuechange.val)
        self.assertTrue(par_exec.par.pulse.val)
        self.assertTrue(group_exec.par.valueschanged.val)
        self.assertTrue(seq_exec.par.valueschanged.val)
        self.assertIs(par_exec.par.op.val, comp)
        self.assertIs(group_exec.par.ops.val, comp)
        for dat, par_name in (
            (par_exec, "pars"),
            (group_exec, "pars"),
            (seq_exec, "pars"),
        ):
            par = getattr(dat.par, par_name)
            self.assertEqual(par.mode, ParMode.EXPRESSION)
            self.assertIn("tdu.tryExcept", par.expr)
        self.assertIn("BaseEXTCallbacks.OnValueChange", par_exec.text)
        self.assertIsNone(parent_net.op("tdtools_callbacks"))
        self.assertIsNone(parent_net.op("example_extParExec"))

    def test_generated_exec_dats_are_primed_with_one_cook(self):
        for mode in ("sibling", "package"):
            with self.subTest(mode=mode):
                parent_net = COMP("parent_net")
                comp = COMP("example")
                comp._parent = parent_net
                parent_net.children["example"] = comp
                page = comp.appendCustomPage("Controls")
                ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
                ext = ExampleEXT(comp, callback_dat_mode=mode)
                helper = parent_net.op("example_tdtools_callbacks") if mode == "sibling" else comp.op("tdtools_callbacks")
                dats = [helper.op(n) for n in ("extParExec", "extParGroupExec", "extSeqParExec")]
                self.assertEqual([d.totalCooks for d in dats], [1, 1, 1])

                ext.HandleCustomParsChanged()

                self.assertEqual([d.totalCooks for d in dats], [2, 2, 2])

    def test_exec_dats_are_not_cooked_while_the_extension_initializes(self):
        # Cooking them inside __init__ leaves TD with a cook dependency loop
        # that drops every later callback.
        for mode in ("sibling", "package"):
            with self.subTest(mode=mode):
                parent_net = COMP("parent_net")
                comp = COMP("example")
                comp._parent = parent_net
                parent_net.children["example"] = comp
                comp.extensionsReady = False
                page = comp.appendCustomPage("Controls")
                ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
                scheduled = []
                with patch("td_tools.base.run", side_effect=lambda *a, **k: scheduled.append((a, k))):
                    ext = ExampleEXT(comp, callback_dat_mode=mode)
                helper = parent_net.op("example_tdtools_callbacks") if mode == "sibling" else comp.op("tdtools_callbacks")
                dats = [helper.op(n) for n in ("extParExec", "extParGroupExec", "extSeqParExec")]
                self.assertEqual([d.totalCooks for d in dats], [0, 0, 0])
                primes = [(a[1:], k) for a, k in scheduled if a[0] == "args[0](args[1])"]
                self.assertEqual([k for _, k in primes], [{"delayFrames": 1}] * 3)
                dats[2].valid = False  # deleted before the next frame
                for (fn, dat), _ in primes:
                    fn(dat)
                self.assertEqual([d.totalCooks for d in dats], [1, 1, 0])

                comp.extensionsReady = True
                ext.HandleCustomParsChanged()
                self.assertEqual([d.totalCooks for d in dats[:2]], [2, 2])

    def test_sibling_handle_custom_pars_changed_refreshes_native_selectors(self):
        parent_net = COMP("parent_net")
        comp = COMP("example")
        comp._parent = parent_net
        parent_net.children["example"] = comp
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        ext = ExampleEXT(comp)
        helper = parent_net.op("example_tdtools_callbacks")
        dats = [helper.op(n) for n in ("extParExec", "extParGroupExec", "extSeqParExec")]
        for dat in dats:
            dat.par.pars.mode = ParMode.CONSTANT
            dat.par.pars.expr = ""

        ext.HandleCustomParsChanged()

        for dat in dats:
            self.assertEqual(dat.par.pars.mode, ParMode.EXPRESSION)
            self.assertIn("tdu.tryExcept", dat.par.pars.expr)

    def test_sibling_callback_mode_migrates_legacy_tags(self):
        parent_net = COMP("parent_net")
        comp = COMP("example")
        comp._parent = parent_net
        parent_net.children["example"] = comp
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        legacy_helper = parent_net.create("baseCOMP", "example_tdtools_callbacks")
        legacy_helper.tags.extend(["tdn_exclude", "tox"])
        ExampleEXT(comp)

        helper = parent_net.op("example_tdtools_callbacks")

        self.assertIs(helper, legacy_helper)
        self.assertIn("tdxn_exclude", helper.tags)
        self.assertNotIn("tox", helper.tags)
        self.assertNotIn("tdn_exclude", helper.tags)

    def test_package_callback_mode_migrates_legacy_tdn_exclude_tag(self):
        parent_net = COMP("parent_net")
        comp = COMP("example")
        comp._parent = parent_net
        parent_net.children["example"] = comp
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        legacy_package = comp.create("baseCOMP", "tdtools_callbacks")
        legacy_package.tags.extend(["tdn_exclude", "tox"])
        ExampleEXT(comp, callback_dat_mode="package")

        package = comp.op("tdtools_callbacks")

        self.assertIs(package, legacy_package)
        self.assertIn("tdxn_exclude", package.tags)
        self.assertNotIn("tox", package.tags)
        self.assertNotIn("tdn_exclude", package.tags)

    def test_package_callback_mode_can_skip_groups_and_sequences(self):
        parent_net = COMP("parent_net")
        comp = COMP("example")
        comp._parent = parent_net
        parent_net.children["example"] = comp
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        ExampleEXT(comp, callback_dat_mode="package", enable_parGroups=False, enable_seq=False)

        package = comp.op("tdtools_callbacks")

        self.assertIsNotNone(package.op("extParExec"))
        self.assertIsNone(package.op("extParGroupExec"))
        self.assertIsNone(package.op("extSeqParExec"))
        self.assertIsNone(package.op("extParameter"))
        self.assertIsNone(package.op("extParPropDatExec"))

    def test_disable_callbacks_turns_package_dats_inactive(self):
        parent_net = COMP("parent_net")
        comp = COMP("example")
        comp._parent = parent_net
        parent_net.children["example"] = comp
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        ExampleEXT(comp, callback_dat_mode="package")

        BaseEXT(comp, par_callback_on=False, defer_ready=False, callback_dat_mode="package")
        package = comp.op("tdtools_callbacks")

        self.assertFalse(package.op("extParExec").par.active.val)
        self.assertFalse(package.op("extParGroupExec").par.active.val)
        self.assertFalse(package.op("extSeqParExec").par.active.val)

    def test_property_refresh_handler_installs_late_custom_par_properties(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        ext = ExampleEXT(comp, callback_dat_mode="package")

        self.assertFalse(hasattr(ext, "evalLatevalue"))
        ParTemplate("Latevalue", par_type="Float", default=2.5).createPar(page)
        ext.HandleCustomParsChanged()

        self.assertEqual(ext.evalLatevalue, 2.5)

    def test_invalid_callback_dat_mode_raises_value_error(self):
        comp = COMP("example")

        with self.assertRaises(ValueError):
            ExampleEXT(comp, callback_dat_mode="elsewhere")

    def test_disable_callbacks_turns_existing_dats_inactive(self):
        parent_net = COMP("parent_net")
        comp = COMP("example")
        comp._parent = parent_net
        parent_net.children["example"] = comp
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        ExampleEXT(comp)

        BaseEXT(comp, par_callback_on=False, defer_ready=False)

        helper = parent_net.op("example_tdtools_callbacks")
        self.assertFalse(helper.op("extParExec").par.active.val)
        self.assertFalse(helper.op("extParGroupExec").par.active.val)
        self.assertFalse(helper.op("extSeqParExec").par.active.val)

    def test_suspend_callbacks_restores_sibling_watchers_after_nested_exception(self):
        parent_net = COMP("parent_net")
        comp = COMP("example")
        comp._parent = parent_net
        parent_net.children["example"] = comp
        ext = ExampleEXT(comp)
        helper = parent_net.op("example_tdtools_callbacks")
        group_exec = helper.op("extParGroupExec")
        group_exec.par.active.val = False

        with self.assertRaisesRegex(RuntimeError, "stop"):
            with ext.SuspendCallbacks():
                self.assertFalse(helper.op("extParExec").par.active.val)
                self.assertFalse(group_exec.par.active.val)
                with ext.SuspendCallbacks():
                    self.assertFalse(helper.op("extSeqParExec").par.active.val)
                raise RuntimeError("stop")

        self.assertTrue(helper.op("extParExec").par.active.val)
        self.assertFalse(group_exec.par.active.val)
        self.assertTrue(helper.op("extSeqParExec").par.active.val)

    def test_suspend_callbacks_includes_package_callback_watchers(self):
        comp = COMP("example")
        ext = ExampleEXT(comp, callback_dat_mode="package")
        package = comp.op("tdtools_callbacks")

        with ext.SuspendCallbacks():
            for name in ("extParExec", "extParGroupExec", "extSeqParExec"):
                self.assertFalse(package.op(name).par.active.val)

        for name in ("extParExec", "extParGroupExec", "extSeqParExec"):
            self.assertTrue(package.op(name).par.active.val)

    def test_suspend_callbacks_includes_sibling_nonode_watchers(self):
        parent_net = COMP("parent_net")
        comp = COMP("example")
        comp._parent = parent_net
        parent_net.children[comp.name] = comp
        ext = ExampleEXT(comp)
        helper = parent_net.op("example_tdtools_callbacks")
        chop_exec = helper.create("chopexecuteDAT", "nonodeChopValueChangeExec")
        dat_exec = helper.create("datexecuteDAT", "nonodeDatCellChangeExec")
        par_exec = helper.create("parameterexecuteDAT", "nonodeParValueChangeExec")
        keyboard = helper.create("keyboardinDAT", "nonodeKeyboardIn")
        chop_exec.par.active.val = True
        dat_exec.par.active.val = True
        par_exec.par.active.val = True
        keyboard.par.active.val = True

        with ext.SuspendCallbacks():
            self.assertFalse(chop_exec.par.active.val)
            self.assertFalse(dat_exec.par.active.val)
            self.assertFalse(par_exec.par.active.val)
            self.assertFalse(keyboard.par.active.val)

        self.assertTrue(chop_exec.par.active.val)
        self.assertTrue(dat_exec.par.active.val)
        self.assertTrue(par_exec.par.active.val)
        self.assertTrue(keyboard.par.active.val)

    def test_suspend_callbacks_includes_nonode_watchers_in_package_mode(self):
        parent_net = COMP("parent_net")
        comp = COMP("example")
        comp._parent = parent_net
        parent_net.children[comp.name] = comp
        ext = ExampleEXT(comp, callback_dat_mode="package")
        helper = parent_net.create("baseCOMP", "example_tdtools_callbacks")
        chop_exec = helper.create("chopexecuteDAT", "nonodeChopValueChangeExec")
        dat_exec = helper.create("datexecuteDAT", "nonodeDatCellChangeExec")
        chop_exec.par.active.val = True
        dat_exec.par.active.val = False

        with ext.SuspendCallbacks():
            self.assertFalse(chop_exec.par.active.val)
            self.assertFalse(dat_exec.par.active.val)

        self.assertTrue(chop_exec.par.active.val)
        self.assertFalse(dat_exec.par.active.val)

    def test_suspend_callbacks_noops_without_generated_watchers(self):
        comp = COMP("example")
        ext = BaseEXT(comp, par_callback_on=False, defer_ready=False)

        with ext.SuspendCallbacks():
            self.assertEqual(ext._suspend_depth, 1)

        self.assertEqual(ext._suspend_depth, 0)

    def test_property_filters_skip_pages_properties_and_sequences(self):
        class FilterEXT(BaseEXT):
            def __init__(self, owner, **kwargs):
                super().__init__(owner, par_callback_on=True, defer_ready=False, **kwargs)

        comp = COMP("example")
        controls = comp.appendCustomPage("Controls")
        info = comp.appendCustomPage("Info")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(controls)
        ParTemplate("Enabled", par_type="Toggle", default=True).createPar(controls)
        ParTemplate("Build", par_type="Str", default="dev").createPar(info)
        sequence_par = controls.appendPar("Block1value", par_type="Float")
        sequence_par.sequence = object()

        ext = FilterEXT(
            comp,
            par_properties=["Threshold", "Enabled", "Build", "Block*"],
            except_properties=["Enabled"],
            except_sequences=["Block"],
        )

        self.assertTrue(hasattr(ext, "evalThreshold"))
        self.assertFalse(hasattr(ext, "evalEnabled"))
        self.assertFalse(hasattr(ext, "evalBuild"))
        self.assertFalse(hasattr(ext, "evalBlock1value"))

    def test_callback_filters_skip_excepted_callbacks_and_general_fallback(self):
        comp = COMP("example")
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        ParTemplate("Enabled", par_type="Toggle", default=True).createPar(page)
        ext = ExampleEXT(
            comp,
            par_callbacks=["Threshold", "Enabled"],
            except_callbacks=["Threshold"],
            general_callback_enable=False,
        )

        comp.par.Threshold.val = 0.9
        comp.par.Enabled.val = False
        ext.HandleParValueChange(comp.par.Threshold, prev=0.5)
        ext.HandleParValueChange(comp.par.Enabled, prev=True)

        self.assertEqual(ext.value_changes, [])
        self.assertEqual(ext.general_changes, [])

    def test_armed_clone_owner_initializes_with_warning(self):
        master = COMP("master")
        clone = COMP("clone")
        clone.par.add("clone", Par("clone", master, owner=clone))
        clone.par.add("enablecloning", Par("enablecloning", True, owner=clone))
        page = clone.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        errors = []
        warnings = []
        clone.addScriptError = errors.append
        clone.addScriptWarning = warnings.append

        ext = ExampleEXT(clone)

        self.assertFalse(ext.IsCloneGuardBlocked)
        self.assertEqual(ext.evalThreshold, 0.5)
        self.assertIs(clone.fetch("td_tools_base_ext", default=None, search=False), ext)
        self.assertTrue(ext._callback_watchers())
        ext.HandleParValueChange(clone.par.Threshold, prev=0.0)
        self.assertEqual(ext.value_changes, [0.5])
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("armed clone", warnings[0])

    def test_disarmed_clone_owner_initializes_normally(self):
        master = COMP("master")
        clone = COMP("clone")
        clone.par.add("clone", Par("clone", master, owner=clone))
        clone.par.add("enablecloning", Par("enablecloning", False, owner=clone))
        page = clone.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)

        ext = ExampleEXT(clone)

        self.assertFalse(ext.IsCloneGuardBlocked)
        self.assertEqual(ext.evalThreshold, 0.5)
        self.assertIs(clone.fetch("td_tools_base_ext", default=None, search=False), ext)

    def test_normal_init_warns_about_armed_clones_of_master(self):
        master = COMP("master")
        armed = COMP("armed")
        armed.par.add("clone", Par("clone", master, owner=armed))
        armed.par.add("enablecloning", Par("enablecloning", True, owner=armed))
        master.clones = [armed]
        errors = []
        warnings = []
        master.addScriptError = errors.append
        master.addScriptWarning = warnings.append

        ext = ExampleEXT(master)

        self.assertFalse(ext.IsCloneGuardBlocked)
        self.assertIs(master.fetch("td_tools_base_ext", default=None, search=False), ext)
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("armed clone", warnings[0])

    def test_normal_init_no_warning_without_armed_clones(self):
        comp = COMP("clean")
        errors = []
        warnings = []
        comp.addScriptError = errors.append
        comp.addScriptWarning = warnings.append

        ExampleEXT(comp)

        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

    def test_normal_init_no_warning_with_only_disarmed_clones(self):
        comp = COMP("master")
        disarmed = COMP("disarmed")
        disarmed.par.add("clone", Par("clone", comp, owner=disarmed))
        disarmed.par.add("enablecloning", Par("enablecloning", False, owner=disarmed))
        comp.clones = []  # live TD's COMP.clones excludes disarmed clones too
        errors = []
        warnings = []
        comp.addScriptError = errors.append
        comp.addScriptWarning = warnings.append

        ext = ExampleEXT(comp)

        self.assertFalse(ext.IsCloneGuardBlocked)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])


class InitializationPhaseCharacterizationTests(unittest.TestCase):
    """Task 0064: what BaseEXT does and does not do during construction.

    Offline only. The mock ``run`` is a no-op, so deferred ``postInit`` is
    called by hand; nothing here proves TouchDesigner's lifecycle ordering.
    """

    @staticmethod
    def _owner_with_sequence():
        from td_tools.parhelper import SeqTemplate

        comp = COMP("controller")
        page = comp.appendCustomPage("Items")
        SeqTemplate(
            "Item",
            numBlocks=2,
            blocks=[ParTemplate("Name", par_type="Str", default="")],
        ).createPar(page)
        return comp

    def test_base_init_never_mutates_sequence_structure(self):
        comp = self._owner_with_sequence()
        sequence = comp.seq.Item
        calls = []
        for name in ("insertBlock", "destroyBlock", "moveBlock"):
            original = getattr(sequence, name)

            def wrapper(*args, _name=name, _original=original, **kwargs):
                calls.append(_name)
                return _original(*args, **kwargs)

            setattr(sequence, name, wrapper)
        blocks = list(sequence)

        ExampleEXT(comp, enable_seq=True)

        self.assertEqual(calls, [])
        self.assertEqual(sequence.numBlocks, 2)
        self.assertTrue(all(a is b for a, b in zip(blocks, sequence)))

    def test_base_init_returns_before_subclass_code_that_follows_super(self):
        """BaseEXT has no way to see subclass work after ``super().__init__()``."""
        comp = self._owner_with_sequence()
        seen = {}

        class LateWorkEXT(BaseEXT):
            def __init__(self, owner):
                super().__init__(owner, defer_ready=False)
                # BaseEXT is fully configured by the time subclass code runs.
                seen["stored"] = owner.fetch("td_tools_base_ext", default=None, search=False)
                seen["suspend_depth"] = self._suspend_depth

        ext = LateWorkEXT(comp)

        self.assertIs(seen["stored"], ext)
        self.assertEqual(seen["suspend_depth"], 0)

    def test_post_init_reinit_pattern_reruns_base_init_idempotently(self):
        """ConfigLoaderEXT and live fixtures call ``BaseEXT.__init__`` again in postInit."""
        comp = COMP("controller")
        page = comp.appendCustomPage("Controls")
        ParTemplate("Threshold", par_type="Float", default=0.5).createPar(page)
        armed = COMP("armed")
        armed.par.add("clone", Par("clone", comp, owner=armed))
        armed.par.add("enablecloning", Par("enablecloning", True, owner=armed))
        comp.clones = [armed]
        warnings = []
        comp.addScriptWarning = warnings.append

        class DeferredEXT(BaseEXT):
            def __init__(self, owner):
                self.ownerComp = owner
                super().__init__(owner, defer_ready=False)

            def postInit(self):
                BaseEXT.__init__(self, self.ownerComp, defer_ready=False)

        ext = DeferredEXT(comp)
        ext.postInit()

        self.assertEqual(ext.evalThreshold, 0.5)
        self.assertIs(comp.fetch("td_tools_base_ext", default=None, search=False), ext)
        self.assertEqual(ext._suspend_depth, 0)
        # Each BaseEXT.__init__ run reports the clone advisory again; a guard
        # that latched "initialized" at the end of BaseEXT.__init__ would
        # misclassify this supported re-init pattern.
        self.assertEqual(len(warnings), 2)

    def test_network_generating_marker_defaults_to_false_and_is_class_level(self):
        """The 0064 opt-in marker exists, is off by default, and needs no instance state."""
        self.assertIs(BaseEXT.network_generating, False)

        class OptedInEXT(BaseEXT):
            network_generating = True

        class InheritingEXT(OptedInEXT):
            pass

        class OptedOutEXT(OptedInEXT):
            network_generating = False

        comp = COMP("controller")
        ext = ExampleEXT(comp)
        self.assertIs(ext.network_generating, False)
        self.assertNotIn("network_generating", vars(ext))
        self.assertIs(InheritingEXT.network_generating, True)
        self.assertIs(OptedOutEXT.network_generating, False)

    def test_network_generating_marker_does_not_change_base_init_behavior(self):
        """Opting in is a declaration only; BaseEXT.__init__ output is identical."""

        class OptedInEXT(BaseEXT):
            network_generating = True

        plain_comp = self._owner_with_sequence()
        marked_comp = self._owner_with_sequence()
        plain = ExampleEXT(plain_comp, enable_seq=True)
        marked = OptedInEXT(marked_comp, enable_seq=True)

        self.assertEqual(marked._suspend_depth, plain._suspend_depth)
        self.assertEqual(marked_comp.seq.Item.numBlocks, plain_comp.seq.Item.numBlocks)
        self.assertIs(marked_comp.fetch("td_tools_base_ext", default=None, search=False), marked)


if __name__ == "__main__":
    unittest.main()
