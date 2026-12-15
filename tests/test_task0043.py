import functools
import inspect
import unittest
from unittest.mock import patch

from td_tools import (BaseEXT, ParTemplate, SeqTemplate, on_parameter, on_group,
                      on_sequence_member, on_sequence_block, on_value_change, on_pulse)
from td_tools import call_debug
from td_tools.td_mock import COMP, ParMode


class ParameterRefreshTests(unittest.TestCase):
    def setUp(self):
        self.owner = COMP('refresh')
        self.page = self.owner.appendCustomPage('Controls')

    def test_existing_state_and_page_preserved(self):
        p = ParTemplate('Gain', default=7, min=0, max=10, clampMin=True,
                        help='Before').ensurePar(self.page)
        p.mode, p.expr, p.bindExpr = ParMode.EXPRESSION, '3 + 4', 'parent().par.Value'
        p.order, p.exportSource = 8.5, object()
        state = (p.val, p.mode, p.expr, p.bindExpr, p.page, p.order, p.exportSource)
        other = self.owner.appendCustomPage('Other')
        result = ParTemplate('Gain', default=2, label='New gain', help='', max=12).ensurePar(other)
        self.assertIs(result, p)
        self.assertEqual((p.val, p.mode, p.expr, p.bindExpr, p.page, p.order, p.exportSource), state)
        self.assertEqual((p.default, p.label, p.help, p.max), (2, 'New gain', '', 12))
        self.assertTrue(p.clampMin)  # omitted clamp preserved

    def test_false_clamp_and_empty_help_are_explicit(self):
        p = ParTemplate('Gain', default=7, min=0, clampMin=True, help='Before').ensurePar(self.page)
        ParTemplate('Gain', clampMin=False, help='').ensurePar(self.page)
        self.assertEqual((p.clampMin, p.help), (False, ''))

    def test_string_menu_keeps_free_text_and_omitted_choices(self):
        p = ParTemplate('Choice', par_type='StrMenu', menuNames=['a', 'b'], default='free').ensurePar(self.page)
        ParTemplate('Choice', par_type='StrMenu', help='Updated').ensurePar(self.page)
        self.assertEqual((p.eval(), p.menuNames), ('free', ['a', 'b']))
        ParTemplate('Choice', par_type='StrMenu', menuNames=[]).ensurePar(self.page)
        self.assertEqual((p.eval(), p.menuNames), ('free', []))

    def test_fixed_group_size_and_scalar_broadcast(self):
        for kind in ('XY', 'XYZW', 'UV', 'UVW', 'RGBA'):
            group = ParTemplate('Group' + kind.lower(), par_type=kind, default=4).ensurePar(self.page)
            self.assertTrue(all(p.eval() == 4 for p in group))
            self.assertIs(ParTemplate('Group' + kind.lower(), par_type=kind).ensurePar(self.page), group)
        with self.assertRaisesRegex(ValueError, 'fixed group size'):
            ParTemplate('Invalid', par_type='RGB', size=2).ensurePar(self.page)
        self.assertNotIn('Invalid', self.owner.parGroup)

    def test_member_defaults_and_existing_returns(self):
        for name, kind, values in [('Color', 'RGB', [0.1, 0.2, 0.3]),
                                    ('Pos', 'XYZ', (1, 2, 3)),
                                    ('Numeric', 'Float', (2, 4, 6))]:
            with self.subTest(kind=kind):
                group = ParTemplate(name, par_type=kind, size=3, default=values).ensurePar(self.page)
                self.assertEqual(group.eval(), list(values))
                self.assertIs(ParTemplate(name, par_type=kind, size=3).ensurePar(self.page), group)
                self.assertEqual(ParTemplate(name, par_type=kind, size=3).ensurePars(self.page), list(group))
                self.assertIsNone(ParTemplate(name, par_type=kind).createPar(self.page))
                self.assertEqual(ParTemplate(name, par_type=kind).createPars(self.page), [])
        ints = ParTemplate('Ints', par_type='Int', size=2, default=[2, 3]).ensurePars(self.page)
        self.assertEqual([p.eval() for p in ints], [2, 3])

    def test_default_count_validated_before_creation(self):
        with self.assertRaisesRegex(ValueError, 'member count'):
            ParTemplate('Color', par_type='RGB', default=(1, 2)).createPar(self.page)
        self.assertEqual(self.owner.customPars, [])

    def test_default_count_validated_before_refresh(self):
        group = ParTemplate('Color', par_type='RGB', default=0).createPar(self.page)
        old = [p.default for p in group]
        with self.assertRaisesRegex(ValueError, 'member count'):
            ParTemplate('Color', par_type='RGB', default=(1, 2), help='Changed').ensurePar(self.page)
        self.assertEqual([p.default for p in group], old)
        self.assertTrue(all(p.help is None for p in group))

    def test_style_and_size_rejected_without_writes(self):
        p = ParTemplate('Gain', default=7).createPar(self.page)
        for kwargs in ({'par_type': 'Int'}, {'size': 2}):
            with self.assertRaisesRegex(ValueError, 'mismatch'):
                ParTemplate('Gain', label='Wrong', default=0, **kwargs).ensurePar(self.page)
            self.assertEqual((p.label, p.eval(), p.default), ('Gain', 7, 7))

    def test_clamp_rejected_for_all_members_before_writes(self):
        group = ParTemplate('Color', par_type='RGB', default=(0.1, 0.2, 0.9)).createPar(self.page)
        with self.assertRaisesRegex(ValueError, 'clamp live'):
            ParTemplate('Color', par_type='RGB', max=0.5, clampMax=True, help='Wrong').ensurePar(self.page)
        self.assertTrue(all(p.max is None and p.help is None for p in group))

    def test_selected_menu_item_and_index_preserved(self):
        p = ParTemplate('Mode', par_type='Menu', menuNames=['a', 'b'], default='b').ensurePar(self.page)
        for names in (['a'], ['b', 'a']):
            with self.assertRaisesRegex(ValueError, 'selected item'):
                ParTemplate('Mode', par_type='Menu', menuNames=names, label='Wrong').ensurePar(self.page)
            self.assertEqual((p.eval(), p.menuNames, p.label), ('b', ['a', 'b'], 'Mode'))
        ParTemplate('Mode', par_type='Menu', menuNames=['a', 'b', 'c'], default='a').ensurePar(self.page)
        self.assertEqual((p.eval(), p.default, p.menuNames), ('b', 'a', ['a', 'b', 'c']))

    def test_no_writes_for_unchanged_metadata(self):
        p = ParTemplate('Gain', default=7, min=0, max=10, help='Same').ensurePar(self.page)
        writes = []
        old = type(p).__setattr__
        def track(obj, key, val):
            writes.append(key)
            old(obj, key, val)
        with patch.object(type(p), '__setattr__', track):
            ParTemplate('Gain', default=7, min=0, max=10, help='Same').ensurePar(self.page)
        self.assertEqual(writes, [])

    def test_group_refresh_changes_defaults_without_seeding_values(self):
        group = ParTemplate('Color', par_type='RGB', default=(0.1, 0.2, 0.3)).ensurePar(self.page)
        ParTemplate('Color', par_type='RGB', default=(0.4, 0.5, 0.6)).ensurePar(self.page)
        self.assertEqual(group.eval(), [0.1, 0.2, 0.3])
        self.assertEqual([p.default for p in group], [0.4, 0.5, 0.6])


class CallbackTests(unittest.TestCase):
    def setUp(self):
        self.owner = COMP('callbacks')
        self.page = self.owner.appendCustomPage('Controls')
        for name in ('Value', 'Fallback'):
            ParTemplate(name, default=5).createPar(self.page)
        ParTemplate('Reset', par_type='Pulse').createPar(self.page)
        ParTemplate('Color', par_type='RGB', default=0).createPar(self.page)
        SeqTemplate('Block', [ParTemplate('Amount', default=3)]).createPar(self.owner.appendCustomPage('Sequence'))

    def test_wrapped_defaulted_and_variadic_signatures(self):
        result = []
        def wrapper(fn):
            @functools.wraps(fn)
            def wrap(*args, **kwargs): return fn(*args, **kwargs)
            return wrap
        class E(BaseEXT):
            @wrapper
            def onParValue(self, value): result.append(value)
            def onParFallback(self, par, value, previous=None): result.append((par.name, value, previous))
            def onParReset(self, *args): result.append(args)
        ext = E(self.owner, defer_ready=False)
        ext.HandleParValueChange(self.owner.par.Value, 0)
        ext.HandleParValueChange(self.owner.par.Fallback, 1)
        ext.HandleParPulse(self.owner.par.Reset)
        self.assertEqual(result, [5, ('Fallback', 5, 1), (self.owner.par.Reset,)])

    def test_callable_object_and_positional_only(self):
        result = []
        class Handler:
            def __call__(self, par, value, /): result.append((par.name, value))
        ext = BaseEXT(self.owner, defer_ready=False)
        ext.onParValue = Handler()
        ext.HandleParValueChange(self.owner.par.Value)
        self.assertEqual(result, [('Value', 5)])

    def test_signature_cache_and_replacement(self):
        ext = BaseEXT(self.owner, defer_ready=False)
        ext.onParValue = lambda value: None
        with patch('td_tools.base.inspect.signature', wraps=inspect.signature) as check:
            for _ in range(20): ext.HandleParValueChange(self.owner.par.Value)
            self.assertEqual(check.call_count, 1)
            ext.onParValue = lambda par, value: None
            ext.HandleParValueChange(self.owner.par.Value)
            self.assertEqual(check.call_count, 2)

    def test_required_keyword_and_unsupported_signatures_have_diagnostics(self):
        ext = BaseEXT(self.owner, defer_ready=False)
        for handler in (lambda *, needed: None, lambda a, b, c, d: None, lambda: None):
            ext.onParValue = handler
            with self.assertRaisesRegex(TypeError, 'Unsupported callback signature'):
                ext.HandleParValueChange(self.owner.par.Value)

    def test_handler_typeerror_is_not_retried(self):
        calls = []
        ext = BaseEXT(self.owner, defer_ready=False)
        def handler(value):
            calls.append(value)
            raise TypeError('inside handler')
        ext.onParValue = handler
        with self.assertRaisesRegex(TypeError, 'inside handler'):
            ext.HandleParValueChange(self.owner.par.Value)
        self.assertEqual(calls, [5])

    def test_markers_leave_function_and_signature_intact(self):
        def fn(par, value=3): pass
        before = inspect.signature(fn)
        self.assertIs(on_parameter('Value')(fn), fn)
        self.assertEqual(inspect.signature(fn), before)

    def test_all_declaration_families_and_instance_isolation(self):
        class E(BaseEXT):
            def __init__(self, owner):
                self.events = []
                super().__init__(owner, defer_ready=False)
            @on_parameter('Value')
            def gain(self, value): self.events.append(('scalar', value))
            @on_group('Color')
            def tint(self, *args): self.events.append(('group', len(args)))
            @on_sequence_member('Block', 'Amount')
            def member(self, *args): self.events.append(('member', len(args)))
            @on_sequence_block('Block')
            def block(self, index): self.events.append(('block', index))
            @on_value_change
            def value(self, par): self.events.append(('fallback', par.name))
            @on_pulse
            def pulse(self, par): self.events.append(('pulse', par.name))
        a, b = E(self.owner), E(self.owner)
        a.HandleParValueChange(self.owner.par.Value)
        a.HandleParValueChange(self.owner.par.Fallback)
        a.HandleParPulse(self.owner.par.Reset)
        a.HandleParGroupValuesChanged([(self.owner.par.Colorx, 0)])
        a.HandleParValueChange(self.owner.par.Block0amount)
        a.HandleSeqValuesChanged([(self.owner.par.Block0amount, 0)])
        self.assertEqual(a.events, [('scalar', 5), ('fallback', 'Fallback'), ('pulse', 'Reset'),
                                    ('group', 2), ('member', 4), ('block', 0)])
        self.assertEqual(b.events, [])
        self.assertNotIn('onParValue', E.__dict__)

    def test_overrides_collision_and_duplicate_reports(self):
        class Parent(BaseEXT):
            @on_parameter('Value')
            def arbitrary(self, value): pass
        class Child(Parent):
            def arbitrary(self, value): pass
        e = Child(self.owner, defer_ready=False)
        self.assertFalse(hasattr(e, 'onParValue'))
        class Collision(Parent):
            def onParValue(self, value): self.actual = value
            @on_parameter('Missing')
            def missing(self, value): pass
        e = Collision(self.owner, defer_ready=False)
        self.assertTrue(any('collision' in i for i in e._callback_declaration_issues))
        self.assertTrue(any('Missing callback target' in i for i in e._callback_declaration_issues))
        e.HandleParValueChange(self.owner.par.Value)
        self.assertEqual(e.actual, 5)
        class Duplicate(Parent):
            @on_parameter('Value')
            def another(self, value): pass
        e = Duplicate(self.owner, defer_ready=False)
        self.assertFalse(hasattr(e, 'onParValue'))
        self.assertTrue(any('Duplicate' in i for i in e._callback_declaration_issues))

    def test_stale_aliases_removed_refresh_and_reinit(self):
        class E(BaseEXT):
            @on_parameter('Value')
            def arbitrary(self, value): pass
        e = E(self.owner, defer_ready=False)
        for _ in range(3):
            BaseEXT.__init__(e, self.owner, defer_ready=False)
            self.assertIs(e.onParValue.__self__, e)
        self.owner.customPars.remove(self.owner.par.Value)
        e.HandleCustomParsChanged()
        self.assertNotIn('onParValue', e.__dict__)

    def test_capitalized_sequence_convention_wins_over_declaration(self):
        class E(BaseEXT):
            @on_sequence_member('Block', 'Amount')
            def arbitrary(self, *args): self.got = 'wrong'
            def onSeqBlockNAmount(self, idx): self.got = idx
        e = E(self.owner, defer_ready=False)
        e.HandleParValueChange(self.owner.par.Block0amount)
        self.assertEqual(e.got, 0)

    def test_new_public_families_are_traced(self):
        lines = []
        sink = call_debug._debug_sink
        try:
            call_debug._set_debug_sink(lines.append)
            call_debug.set_call_debug(True)
            ParTemplate('Value').ensurePar(self.page)
            for marker, args in ((on_parameter, ('Value',)), (on_group, ('Color',)),
                                 (on_sequence_member, ('Block', 'Amount')), (on_sequence_block, ('Block',))):
                marker(*args)(lambda *args: None)
            on_value_change(lambda *args: None)
            on_pulse(lambda *args: None)
        finally:
            call_debug.set_call_debug(False)
            call_debug._set_debug_sink(sink)
        for name in ('ParTemplate.ensurePar', 'ParTemplate.ensurePars', 'callbacks.on_parameter',
                     'callbacks.on_group', 'callbacks.on_sequence_member', 'callbacks.on_sequence_block',
                     'callbacks.on_value_change', 'callbacks.on_pulse'):
            self.assertTrue(any(name in line for line in lines), name)


if __name__ == '__main__':
    unittest.main()
