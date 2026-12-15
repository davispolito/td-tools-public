import unittest

from td_tools import BaseEXT, NoNodeMixin
from td_tools.td_mock import CHOP, COMP, DAT


class Channel:
    def __init__(self, owner, name):
        self.owner = owner
        self.name = name


class ExampleNoNodeEXT(NoNodeMixin):
    def __init__(self, owner):
        self.chop_events = []
        self.dat_events = []
        self.par_events = []
        self.keyboard_events = []
        super().__init__(owner)

    def on_chop_full(self, channel, sample_index, val, prev):
        self.chop_events.append((channel.name, sample_index, val, prev))

    def on_chop_value(self, val):
        self.chop_events.append(("value", val))

    def on_dat_full(self, dat, cells, prev):
        self.dat_events.append((dat.name, cells, prev))

    def on_dat_row(self, dat, rows):
        self.dat_events.append((dat.name, rows))

    def on_dat(self, dat):
        self.dat_events.append(dat.name)

    def on_par_value(self, par, value, prev):
        self.par_events.append((par.name, value, prev))

    def on_par_pulse(self, par):
        self.par_events.append((par.name, "pulse"))

    def on_keyboard(self):
        self.keyboard_events.append("ctrl.k")


class CombinedNoNodeEXT(BaseEXT, NoNodeMixin):
    def __init__(self, owner):
        self.chop_events = []
        BaseEXT.__init__(self, owner, par_callback_on=True, defer_ready=False)
        NoNodeMixin.__init__(self, owner)

    def on_chop(self, channel, sample_index, val, prev):
        self.chop_events.append((channel.name, sample_index, val, prev))


class NoNodeMixinTests(unittest.TestCase):
    def _owner_with_parent(self):
        parent_net = COMP("parent_net")
        owner = COMP("owner")
        owner._parent = parent_net
        parent_net.children["owner"] = owner
        return parent_net, owner

    def test_helper_migrates_legacy_tags(self):
        parent_net, owner = self._owner_with_parent()
        legacy_helper = parent_net.create("baseCOMP", "owner_tdtools_callbacks")
        legacy_helper.tags.extend(["tdn_exclude", "tox"])
        chop = CHOP("audio_analyze")
        chop._parent = owner
        owner.children[chop.name] = chop
        ext = ExampleNoNodeEXT(owner)

        ext.RegisterChopExec(NoNodeMixin.ChopExecType.ValueChange, chop, "rms", ext.on_chop_full)

        helper = parent_net.op("owner_tdtools_callbacks")
        self.assertIs(helper, legacy_helper)
        self.assertIn("tdxn_exclude", helper.tags)
        self.assertNotIn("tox", helper.tags)
        self.assertNotIn("tdn_exclude", helper.tags)

    def test_register_chop_exec_creates_helper_module_and_chop_execute_dat(self):
        parent_net, owner = self._owner_with_parent()
        chop = CHOP("audio_analyze")
        chop._parent = owner
        owner.children[chop.name] = chop
        ext = ExampleNoNodeEXT(owner)

        ext.RegisterChopExec(NoNodeMixin.ChopExecType.ValueChange, chop, "rms peak", ext.on_chop_full)

        helper = parent_net.op("owner_tdtools_callbacks")
        module = helper.op("tdtools_NoNode")
        chop_exec = helper.op("nonodeChopValueChangeExec")

        self.assertIs(owner.fetch("td_tools_nonode_ext"), ext)
        self.assertIsNone(owner.storage_startup["td_tools_nonode_ext"])
        self.assertIsNotNone(helper)
        self.assertIs(helper.dock, owner)
        self.assertIn("tdxn_exclude", helper.tags)
        self.assertNotIn("tox", helper.tags)
        self.assertIsNotNone(module)
        self.assertIs(module.dock, helper)
        self.assertIn("tdxn_exclude:dat_content", module.tags)
        self.assertEqual((module.nodeX, module.nodeY), (0, -400))
        self.assertIn("def HandleChopExec(exec_dat, event_name, channel, sampleIndex, val, prev):", module.text)
        self.assertIsNotNone(chop_exec)
        self.assertIn("tdxn_exclude:dat_content", chop_exec.tags)
        self.assertEqual(chop_exec.type, "chopexecuteDAT")
        self.assertIs(chop_exec.dock, module)
        self.assertEqual((chop_exec.nodeX, chop_exec.nodeY), (800, -600))
        self.assertTrue(chop_exec.par.active.val)
        self.assertTrue(chop_exec.par.valuechange.val)
        self.assertFalse(chop_exec.par.offtoon.val)
        self.assertEqual(chop_exec.par.chop.val, "../owner/audio_analyze")
        self.assertEqual(chop_exec.par.chops.val, "../owner/audio_analyze")
        self.assertEqual(chop_exec.par.channel.val, "rms peak")
        self.assertIn("def onValueChange(channel, sampleIndex, val, prev):", chop_exec.text)
        self.assertIn('package.HandleChopExec(me, "ValueChange", channel, sampleIndex, val, prev)', chop_exec.text)

    def test_chop_dispatch_supports_patterns_deduplication_and_arity(self):
        _parent_net, owner = self._owner_with_parent()
        chop = CHOP("audio_analyze")
        channel = Channel(chop, "rms")
        ext = ExampleNoNodeEXT(owner)

        ext.RegisterChopExec(NoNodeMixin.ChopExecType.ValueChange, chop, "r* rms", ext.on_chop_full)
        ext.RegisterChopExec(NoNodeMixin.ChopExecType.OffToOn, chop, "rms", ext.on_chop_value)

        ext.HandleChopExec(NoNodeMixin.ChopExecType.ValueChange, channel, 2, 0.75, 0.5)
        ext.HandleChopExec(NoNodeMixin.ChopExecType.OffToOn, channel, 3, 1.0, 0.0)

        self.assertEqual(ext.chop_events, [("rms", 2, 0.75, 0.5), ("value", 1.0)])

    def test_deregister_chop_exec_disables_execute_dat_when_empty(self):
        parent_net, owner = self._owner_with_parent()
        chop = CHOP("audio_analyze")
        ext = ExampleNoNodeEXT(owner)
        ext.RegisterChopExec(NoNodeMixin.ChopExecType.ValueChange, chop, "rms peak", ext.on_chop_full)

        ext.DeregisterChopExec(NoNodeMixin.ChopExecType.ValueChange, chop, "rms")
        chop_exec = parent_net.op("owner_tdtools_callbacks").op("nonodeChopValueChangeExec")
        self.assertTrue(chop_exec.par.active.val)
        self.assertEqual(chop_exec.par.channel.val, "peak")

        ext.DeregisterChopExec(NoNodeMixin.ChopExecType.ValueChange, chop, "peak")
        self.assertFalse(chop_exec.par.active.val)
        self.assertEqual(chop_exec.par.chop.val, "")
        self.assertEqual(chop_exec.par.chops.val, "")
        self.assertEqual(chop_exec.par.channel.val, "")

    def test_register_dat_exec_creates_dat_execute_dat_and_dispatches(self):
        parent_net, owner = self._owner_with_parent()
        dat = DAT("state_table")
        dat._parent = owner
        owner.children[dat.name] = dat
        ext = ExampleNoNodeEXT(owner)

        ext.RegisterDatExec(NoNodeMixin.DatExecType.CellChange, dat, ext.on_dat_full)
        ext.HandleDatExec(NoNodeMixin.DatExecType.CellChange, dat, cells=["cell"], prev="old")

        helper = parent_net.op("owner_tdtools_callbacks")
        dat_exec = helper.op("nonodeDatCellChangeExec")

        self.assertIsNotNone(dat_exec)
        self.assertEqual(dat_exec.type, "datexecuteDAT")
        self.assertTrue(dat_exec.par.active.val)
        self.assertFalse(dat_exec.par.cellchange.val)
        self.assertTrue(dat_exec.par.tablechange.val)
        self.assertEqual(dat_exec.par.dat.val, "../owner/state_table")
        self.assertEqual(dat_exec.par.dats.val, "../owner/state_table")
        self.assertIn("def onTableChange(dat, prevDAT=None, info=None):", dat_exec.text)
        self.assertEqual(ext.dat_events, [("state_table", ["cell"], "old")])

    def test_dat_row_dispatch_uses_row_arity_and_deregister_disables(self):
        parent_net, owner = self._owner_with_parent()
        dat = DAT("state_table")
        ext = ExampleNoNodeEXT(owner)

        ext.RegisterDatExec(NoNodeMixin.DatExecType.RowChange, dat, ext.on_dat_row)
        ext.HandleDatExec(NoNodeMixin.DatExecType.RowChange, dat, rows=4)
        ext.DeregisterDatExec(NoNodeMixin.DatExecType.RowChange, dat)

        self.assertEqual(ext.dat_events, [("state_table", 4)])
        self.assertFalse(parent_net.op("owner_tdtools_callbacks").op("nonodeDatRowChangeExec").par.active.val)

    def test_deregister_dat_exec_refreshes_watched_paths(self):
        parent_net, owner = self._owner_with_parent()
        first = DAT("first")
        second = DAT("second")
        for dat in (first, second):
            dat._parent = owner
            owner.children[dat.name] = dat
        ext = ExampleNoNodeEXT(owner)

        ext.RegisterDatExec(NoNodeMixin.DatExecType.TableChange, first, ext.on_dat_row)
        ext.RegisterDatExec(NoNodeMixin.DatExecType.TableChange, second, ext.on_dat_row)
        dat_exec = parent_net.op("owner_tdtools_callbacks").op("nonodeDatTableChangeExec")

        ext.DeregisterDatExec(NoNodeMixin.DatExecType.TableChange, first)
        self.assertTrue(dat_exec.par.active.val)
        self.assertEqual(dat_exec.par.dat.val, "../owner/second")
        self.assertEqual(dat_exec.par.dats.val, "../owner/second")

        ext.DeregisterDatExec(NoNodeMixin.DatExecType.TableChange, second)
        self.assertFalse(dat_exec.par.active.val)
        self.assertEqual(dat_exec.par.dat.val, "")
        self.assertEqual(dat_exec.par.dats.val, "")

    def test_reinitialization_clears_existing_watchers(self):
        parent_net, owner = self._owner_with_parent()
        chop = CHOP("signal")
        dat = DAT("state")
        for watched in (chop, dat):
            watched._parent = owner
            owner.children[watched.name] = watched
        first = ExampleNoNodeEXT(owner)
        first.RegisterChopExec(NoNodeMixin.ChopExecType.ValueChange, chop, "chan1", first.on_chop_full)
        first.RegisterDatExec(NoNodeMixin.DatExecType.CellChange, dat, first.on_dat_full)
        helper = parent_net.op("owner_tdtools_callbacks")

        second = ExampleNoNodeEXT(owner)
        chop_exec = helper.op("nonodeChopValueChangeExec")
        dat_exec = helper.op("nonodeDatCellChangeExec")

        self.assertIs(owner.fetch("td_tools_nonode_ext"), second)
        self.assertFalse(chop_exec.par.active.val)
        self.assertEqual(chop_exec.par.chop.val, "")
        self.assertEqual(chop_exec.par.channel.val, "")
        self.assertFalse(dat_exec.par.active.val)
        self.assertEqual(dat_exec.par.dat.val, "")

    def test_nested_watched_operator_uses_helper_relative_path(self):
        parent_net, owner = self._owner_with_parent()
        nested = COMP("nested")
        nested._parent = owner
        owner.children[nested.name] = nested
        chop = CHOP("signal")
        chop._parent = nested
        nested.children[chop.name] = chop
        ext = ExampleNoNodeEXT(owner)

        ext.RegisterChopExec(NoNodeMixin.ChopExecType.ValueChange, chop, "chan1", ext.on_chop_full)

        chop_exec = parent_net.op("owner_tdtools_callbacks").op("nonodeChopValueChangeExec")
        self.assertEqual(chop_exec.par.chop.val, "../owner/nested/signal")
        self.assertEqual(chop_exec.par.chops.val, "../owner/nested/signal")

    def test_all_chop_event_types_generate_and_dispatch(self):
        parent_net, owner = self._owner_with_parent()
        chop = CHOP("signal")
        channel = Channel(chop, "chan1")
        ext = ExampleNoNodeEXT(owner)

        for event_type in NoNodeMixin.ChopExecType:
            ext.RegisterChopExec(event_type, chop, "chan1", ext.on_chop_full)
            ext.HandleChopExec(event_type, channel, 0, 1.0, 0.0)
            execute = parent_net.op("owner_tdtools_callbacks").op(f"nonodeChop{event_type.name}Exec")
            self.assertTrue(execute.par.active.val)
            self.assertTrue(getattr(execute.par, ext._CHOP_EVENT_PARAMETERS[event_type]).val)

        self.assertEqual(len(ext.chop_events), len(NoNodeMixin.ChopExecType))

    def test_all_dat_event_types_generate_and_dispatch(self):
        parent_net, owner = self._owner_with_parent()
        dat = DAT("state")
        ext = ExampleNoNodeEXT(owner)
        callbacks = {
            NoNodeMixin.DatExecType.TableChange: ext.on_dat,
            NoNodeMixin.DatExecType.RowChange: ext.on_dat_row,
            NoNodeMixin.DatExecType.ColChange: ext.on_dat_row,
            NoNodeMixin.DatExecType.CellChange: ext.on_dat_full,
            NoNodeMixin.DatExecType.SizeChange: ext.on_dat,
        }

        for event_type, callback in callbacks.items():
            ext.RegisterDatExec(event_type, dat, callback)
            ext.HandleDatExec(event_type, dat, rows=1, cols=2, cells=["cell"], prev="old")
            execute = parent_net.op("owner_tdtools_callbacks").op(f"nonodeDat{event_type.name}Exec")
            self.assertTrue(execute.par.active.val)
            self.assertTrue(execute.par.tablechange.val)
            for legacy_name in ("rowchange", "colchange", "cellchange", "sizechange"):
                self.assertFalse(getattr(execute.par, legacy_name).val)

        self.assertEqual(len(ext.dat_events), len(NoNodeMixin.DatExecType))

    def test_modern_dat_cell_callback_accepts_unhashable_cells(self):
        parent_net, owner = self._owner_with_parent()
        dat = DAT("state")
        ext = ExampleNoNodeEXT(owner)
        ext.RegisterDatExec(NoNodeMixin.DatExecType.CellChange, dat, ext.on_dat_full)
        helper = parent_net.op("owner_tdtools_callbacks")
        module = helper.op("tdtools_NoNode")
        execute = helper.op("nonodeDatCellChangeExec")

        class ModResolver:
            def __call__(self, name):
                module_namespace = {}
                exec(module.text, module_namespace)
                return type("Module", (), module_namespace)

        info = type("Info", (), {"cellsChanged": [["cell"]]})()
        namespace = {"me": execute, "mod": ModResolver()}
        exec(execute.text, namespace)
        namespace["onTableChange"](dat, "previous", info)

        self.assertEqual(ext.dat_events, [("state", [["cell"]], "previous")])

    def test_parameter_exec_registration_dispatch_and_deregistration(self):
        parent_net, owner = self._owner_with_parent()
        watched = COMP("watched")
        watched._parent = owner
        owner.children[watched.name] = watched
        page = watched.appendCustomPage("Controls")
        value_par = page.appendFloat("Value")
        pulse_par = page.appendPulse("Trigger")
        ext = ExampleNoNodeEXT(owner)

        ext.RegisterParExec(NoNodeMixin.ParExecType.ValueChange, watched, "Value", ext.on_par_value)
        ext.RegisterParExec(NoNodeMixin.ParExecType.OnPulse, watched, pulse_par, ext.on_par_pulse)
        ext.HandleParExec(NoNodeMixin.ParExecType.ValueChange, value_par, value=0.75, prev=0.5)
        ext.HandleParExec(NoNodeMixin.ParExecType.OnPulse, pulse_par)

        helper = parent_net.op("owner_tdtools_callbacks")
        value_exec = helper.op("nonodeParValueChangeExec")
        pulse_exec = helper.op("nonodeParOnPulseExec")
        self.assertEqual(value_exec.par.op.val, [watched])
        self.assertEqual(value_exec.par.pars.val, "Value")
        self.assertTrue(value_exec.par.valuechange.val)
        self.assertIn('package.HandleParExec(me, "ValueChange", par, par.eval(), prev)', value_exec.text)
        self.assertEqual(pulse_exec.par.op.val, [watched])
        self.assertEqual(pulse_exec.par.pars.val, "Trigger")
        self.assertTrue(pulse_exec.par.onpulse.val)
        self.assertIn('package.HandleParExec(me, "OnPulse", par)', pulse_exec.text)
        self.assertEqual(ext.par_events, [("Value", 0.75, 0.5), ("Trigger", "pulse")])

        ext.DeregisterParExec(NoNodeMixin.ParExecType.ValueChange, watched, "Value")
        self.assertFalse(value_exec.par.active.val)
        self.assertEqual(value_exec.par.op.val, [])
        self.assertEqual(value_exec.par.pars.val, "")

    def test_keyboard_registration_routing_and_deregistration(self):
        parent_net, owner = self._owner_with_parent()
        ext = ExampleNoNodeEXT(owner)

        ext.RegisterKeyboardShortcut("ctrl.k", ext.on_keyboard)
        ext.HandleKeyboardShortcut("ctrl.k")

        helper = parent_net.op("owner_tdtools_callbacks")
        keyboard = helper.op("nonodeKeyboardIn")
        callbacks = helper.op("nonodeKeyboardIn_callbacks")
        module = helper.op("tdtools_NoNode")
        self.assertEqual(keyboard.type, "keyboardinDAT")
        self.assertTrue(keyboard.par.active.val)
        self.assertEqual(keyboard.par.shortcuts.val, "ctrl.k")
        self.assertIs(keyboard.par.callbacks.val, callbacks)
        self.assertIs(keyboard.dock, callbacks)
        self.assertEqual((callbacks.nodeX, callbacks.nodeY), (400, -1000))
        self.assertEqual((keyboard.nodeX, keyboard.nodeY), (600, -1000))
        self.assertIn("def onShortcut(dat, shortcutName, time):", callbacks.text)
        self.assertIn("package.HandleKeyboardShortcut(me, shortcutName)", callbacks.text)
        self.assertIn("def HandleKeyboardShortcut(exec_dat, shortcut_name):", module.text)
        self.assertEqual(ext.keyboard_events, ["ctrl.k"])

        ext.DeregisterKeyboardShortcut("ctrl.k")
        self.assertFalse(keyboard.par.active.val)
        self.assertEqual(keyboard.par.shortcuts.val, "")

    def test_baseext_multiple_inheritance_uses_isolated_nonode_module_and_storage(self):
        parent_net, owner = self._owner_with_parent()
        chop = CHOP("signal")
        chop._parent = owner
        owner.children[chop.name] = chop
        ext = CombinedNoNodeEXT(owner)

        ext.RegisterChopExec(NoNodeMixin.ChopExecType.ValueChange, chop, "chan1", ext.on_chop)

        helper = parent_net.op("owner_tdtools_callbacks")
        base_module = helper.op("tdtools_BaseEXT")
        nonode_module = helper.op("tdtools_NoNode")
        execute = helper.op("nonodeChopValueChangeExec")
        self.assertIs(owner.fetch("td_tools_base_ext"), ext)
        self.assertIs(owner.fetch("td_tools_nonode_ext"), ext)
        self.assertIsNotNone(base_module)
        self.assertIsNotNone(nonode_module)
        self.assertIs(execute.dock, nonode_module)
        self.assertIn('owner.fetch("td_tools_nonode_ext", search=False)', nonode_module.text)

        class ModResolver:
            def __call__(self, name):
                module_namespace = {}
                exec(nonode_module.text, module_namespace)
                return type("Module", (), module_namespace)

        namespace = {"me": execute, "mod": ModResolver()}
        exec(execute.text, namespace)
        namespace["onValueChange"](Channel(chop, "chan1"), 0, 1.0, 0.0)
        self.assertEqual(ext.chop_events, [("chan1", 0, 1.0, 0.0)])

    def test_multiple_owners_have_isolated_helpers_and_registries(self):
        parent_net = COMP("parent_net")
        first = COMP("first")
        second = COMP("second")
        first._parent = parent_net
        second._parent = parent_net
        parent_net.children[first.name] = first
        parent_net.children[second.name] = second
        first_chop = CHOP("level")
        second_chop = CHOP("level")
        first_ext = ExampleNoNodeEXT(first)
        second_ext = ExampleNoNodeEXT(second)

        first_ext.RegisterChopExec(NoNodeMixin.ChopExecType.ValueChange, first_chop, "rms", first_ext.on_chop_full)
        second_ext.RegisterChopExec(NoNodeMixin.ChopExecType.ValueChange, second_chop, "rms", second_ext.on_chop_full)
        first_ext.HandleChopExec(NoNodeMixin.ChopExecType.ValueChange, Channel(first_chop, "rms"), 0, 0.1, 0.0)
        second_ext.HandleChopExec(NoNodeMixin.ChopExecType.ValueChange, Channel(second_chop, "rms"), 0, 0.2, 0.0)

        self.assertIsNot(parent_net.op("first_tdtools_callbacks"), parent_net.op("second_tdtools_callbacks"))
        self.assertEqual(first_ext.chop_events, [("rms", 0, 0.1, 0.0)])
        self.assertEqual(second_ext.chop_events, [("rms", 0, 0.2, 0.0)])


if __name__ == "__main__":
    unittest.main()
