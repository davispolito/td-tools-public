import unittest
from unittest.mock import patch

from td_tools.base import BaseEXT
from td_tools.td_mock import COMP, Par, ParMode


class SuspensionTests(unittest.TestCase):
    def make_ext(self, mode):
        parent = COMP('network')
        owner = parent.create('baseCOMP', 'owner')
        owner.appendCustomPage('Controls').appendFloat('Value')
        ext = BaseEXT(owner, par_callback_on=True, callback_dat_mode=mode,
                      defer_ready=False)
        return owner, ext, ext._callback_watchers()

    def test_modes_and_bind_master_survive_nested_exception(self):
        for topology in ('sibling', 'package'):
            for mode in (ParMode.CONSTANT, ParMode.EXPRESSION, ParMode.BIND):
                with self.subTest(topology=topology, mode=mode):
                    owner, ext, watchers = self.make_ext(topology)
                    master = Par('Master', val=1)
                    for dat in watchers:
                        p = dat.par.active
                        p.val = 0
                        p.expr = '1'
                        p.bindExpr = 'master'
                        p.bindMaster = master
                        p.mode = mode
                    with self.assertRaisesRegex(RuntimeError, 'body'):
                        with ext.SuspendCallbacks():
                            with ext.SuspendCallbacks():
                                self.assertEqual(master.eval(), 1)
                                self.assertTrue(all(d.par.active.eval() == 0 for d in watchers))
                            raise RuntimeError('body')
                    for dat in watchers:
                        p = dat.par.active
                        self.assertEqual((p.mode, p.val, p.expr, p.bindExpr),
                                         (mode, 0, '1', 'master'))
                    self.assertEqual(master.eval(), 1)

    def test_no_change_does_not_prime_but_schema_change_does(self):
        for topology in ('sibling', 'package'):
            owner, ext, watchers = self.make_ext(topology)
            before = [d.totalCooks for d in watchers]
            with ext.SuspendCallbacks():
                owner.par.Value.val = 0.75
            self.assertEqual([d.totalCooks for d in watchers], before)
            with ext.SuspendCallbacks():
                owner.customPages[0].appendFloat('Added')
                ext.HandleCustomParsChanged()
            self.assertEqual([d.totalCooks for d in watchers], [n + 1 for n in before])
            self.assertTrue(hasattr(ext, 'parAdded'))

    def test_refresh_failure_still_restores(self):
        owner, ext, watchers = self.make_ext('sibling')
        p = watchers[0].par.active
        p.expr, p.mode = '1', ParMode.EXPRESSION
        with patch.object(ext, '_install_custom_par_properties', side_effect=RuntimeError('refresh')):
            with self.assertRaisesRegex(RuntimeError, 'refresh'):
                with ext.SuspendCallbacks():
                    pass
        self.assertEqual(p.mode, ParMode.EXPRESSION)
        self.assertEqual(ext._suspend_depth, 0)

    def test_filter_edit_and_reinit_during_suspension(self):
        owner, ext, watchers = self.make_ext('sibling')
        active = watchers[0].par.active
        active.expr, active.mode = '1', ParMode.EXPRESSION
        with ext.SuspendCallbacks():
            BaseEXT.__init__(ext, owner, par_callback_on=True, defer_ready=False)
            self.assertTrue(all(not d.par.active.eval() for d in watchers))
            before = [d.totalCooks for d in watchers]
            ext._except_callbacks.append('Value')
        self.assertEqual(active.mode, ParMode.EXPRESSION)
        self.assertEqual([d.totalCooks for d in watchers], [n+1 for n in before])

    def test_binding_resumes_current_master_without_overwriting_it(self):
        owner, ext, watchers = self.make_ext('sibling')
        master = Par('Master', val=1)
        active = watchers[0].par.active
        active.val = 1
        active.bindMaster, active.bindExpr, active.mode = master, 'master', ParMode.BIND
        with ext.SuspendCallbacks():
            master.val = 0
        self.assertEqual(active.mode, ParMode.BIND)
        self.assertEqual(active.val, 1)
        self.assertEqual(active.eval(), 0)
        self.assertEqual(master.val, 0)


if __name__ == '__main__':
    unittest.main()
