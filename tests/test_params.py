"""Offline contracts for report-first parameter inspection and repair."""

from dataclasses import FrozenInstanceError, asdict
from enum import Enum
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from td_tools.params import (
    BrokenPar,
    ClearBrokenParsReport,
    ParIssue,
    clear_broken_pars,
    inspect_broken_pars,
)


class Mode(Enum):
    CONSTANT = "CONSTANT"
    EXPRESSION = "EXPRESSION"
    EXPORT = "EXPORT"
    BIND = "BIND"


class FakeUndo:
    def __init__(self):
        self.calls = []

    def startBlock(self, name):
        self.calls.append(("start", name))

    def endBlock(self):
        self.calls.append(("end",))


class FakePar:
    """Only the native surface exercised by params.py, with tracked writes."""

    def __init__(
        self,
        name,
        mode=Mode.CONSTANT,
        *,
        expr="",
        bind_expr="",
        master=None,
        value=7.5,
        result=7.5,
        evaluation_error=None,
        bind_result=None,
        bind_error=None,
    ):
        self.name = name
        self.owner = None
        self._mode = mode
        self._expr = expr
        self._bind_expr = bind_expr
        self._master = master
        self._value = value
        self.result = result
        self.evaluation_error = evaluation_error
        self.bind_result = bind_result
        self.bind_error = bind_error
        self.mode_error = None
        self.master_error = None
        self.source_error = None
        self.setter_errors = {}
        self.writes = []
        self.eval_calls = 0
        self.on_eval = None
        self.mode_reads = 0
        self.on_mode_read = None
        self.default = 1.25
        self.defaultExpr = "default expression"
        self.defaultBindExpr = "default bind expression"
        self.defaultMode = Mode.EXPRESSION
        self.exportOP = object()
        self.exportSource = object()

    @property
    def mode(self):
        self.mode_reads += 1
        if self.on_mode_read is not None:
            self.on_mode_read(self)
        if self.mode_error is not None:
            raise self.mode_error
        return self._mode

    @mode.setter
    def mode(self, value):
        self._write("mode", value)
        self._mode = value

    @property
    def expr(self):
        if self.source_error is not None:
            raise self.source_error
        return self._expr

    @expr.setter
    def expr(self, value):
        self._write("expr", value)
        self._expr = value
        # Native expr assignment enters expression mode, even when clearing.
        self._mode = Mode.EXPRESSION

    @property
    def bindExpr(self):
        if self.source_error is not None:
            raise self.source_error
        return self._bind_expr

    @bindExpr.setter
    def bindExpr(self, value):
        self._write("bindExpr", value)
        self._bind_expr = value
        self._mode = Mode.BIND

    @property
    def bindMaster(self):
        if self.master_error is not None:
            raise self.master_error
        return self._master

    @property
    def val(self):
        return self._value

    @val.setter
    def val(self, value):
        raise AssertionError("repair must not assign val or write through a bind")

    def _write(self, field, value):
        self.writes.append((field, value))
        error = self.setter_errors.get(field)
        if error is not None:
            raise error

    def eval(self):
        self.eval_calls += 1
        if self.on_eval is not None:
            self.on_eval(self)
        if self._mode is Mode.EXPRESSION and self._expr:
            if self.evaluation_error is not None:
                raise self.evaluation_error
            return self.result
        return self._value


class FakeOp:
    def __init__(self, path, pars=(), children=(), *, utility=False, op_type="baseCOMP"):
        self.path = path
        self.name = path.rsplit("/", 1)[-1]
        self.children = list(children)
        self.utility = utility
        self.type = op_type
        self._pars = list(pars)
        self.bind_evaluations = []
        for par in self._pars:
            par.owner = self

    def pars(self):
        return list(self._pars)

    def evalExpression(self, expression):
        self.bind_evaluations.append(expression)
        for par in self._pars:
            if f"me.par[{par.name!r}]" in expression:
                if par.bind_error is not None:
                    raise par.bind_error
                return par.bind_result
        raise AssertionError(f"bind evaluation lacks the parameter context: {expression}")


def broken_expression(name="Broken", source="1 / 0"):
    return FakePar(
        name,
        Mode.EXPRESSION,
        expr=source,
        evaluation_error=ZeroDivisionError("division by zero"),
    )


def broken_bind(name="Brokenbind"):
    return FakePar(
        name,
        Mode.BIND,
        bind_expr="op('missing').par.Value",
        bind_error=AttributeError("missing operator has no par"),
    )


class ParamsTests(unittest.TestCase):
    def setUp(self):
        self.undo = FakeUndo()
        self.undo_patch = patch("td_tools.params._get_undo", return_value=self.undo)
        self.undo_provider = self.undo_patch.start()
        self.addCleanup(self.undo_patch.stop)

    def assert_undo_batch(self):
        self.assertEqual(len(self.undo.calls), 2)
        self.assertEqual(self.undo.calls[0][0], "start")
        self.assertTrue(self.undo.calls[0][1])
        self.assertEqual(self.undo.calls[1], ("end",))

    def test_records_are_frozen_plain_data(self):
        broken = BrokenPar("/root", "Gain", "EXPRESSION", "evaluation_failed", "bad", "1/0")
        issue = ParIssue("/root", "Gain", "EXPRESSION", "write_failed", "locked")
        report = ClearBrokenParsReport((broken,), (), (issue,))

        self.assertEqual(asdict(broken), {
            "operator_path": "/root", "parameter_name": "Gain", "prior_mode": "EXPRESSION",
            "reason": "evaluation_failed", "detail": "bad", "source": "1/0",
        })
        self.assertEqual(report.changed, (broken,))
        self.assertEqual(report.failed, (issue,))
        for record, field in ((broken, "reason"), (issue, "reason"), (report, "changed")):
            with self.assertRaises(FrozenInstanceError):
                setattr(record, field, None)

    def test_expression_failure_is_reported_without_mutation(self):
        par = broken_expression()
        root = FakeOp("/root", [par])

        found = inspect_broken_pars(root)

        self.assertEqual(len(found), 1)
        self.assertIsInstance(found[0], BrokenPar)
        self.assertEqual(found[0].operator_path, "/root")
        self.assertEqual(found[0].parameter_name, "Broken")
        self.assertEqual(found[0].prior_mode, "EXPRESSION")
        self.assertEqual(found[0].source, "1 / 0")
        self.assertTrue(found[0].reason)
        self.assertIn("division by zero", found[0].detail)
        self.assertEqual(par.writes, [])
        self.assertEqual(par._mode, Mode.EXPRESSION)
        self.assertEqual(par._expr, "1 / 0")
        self.assertEqual(self.undo.calls, [])
        self.undo_provider.assert_not_called()

    def test_valid_expression_none_and_falsy_results_are_healthy(self):
        pars = [
            FakePar(f"Value{index}", Mode.EXPRESSION, expr=repr(value), result=value)
            for index, value in enumerate((None, False, 0, ""))
        ]

        self.assertEqual(inspect_broken_pars(FakeOp("/root", pars)), [])
        self.assertTrue(all(par.eval_calls == 1 for par in pars))
        self.assertTrue(all(par.writes == [] for par in pars))

    def test_constants_and_exports_ignore_dormant_broken_sources(self):
        pars = [
            FakePar(f"Expressionname{mode.name}", mode, expr="1 / 0", bind_expr="missing", evaluation_error=RuntimeError("bad"))
            for mode in (Mode.CONSTANT, Mode.EXPORT)
        ]
        for par in pars:
            par.source_error = AssertionError("inactive source read")
            par.master_error = AssertionError("inactive bind read")
        root = FakeOp("/root", pars)

        self.assertEqual(inspect_broken_pars(root), [])
        report = clear_broken_pars(root)

        self.assertEqual(report.changed, ())
        self.assertEqual(report.failed, ())
        self.assertEqual(len(report.skipped), 2)
        self.assertTrue(all(par.eval_calls == 0 and not par.writes for par in pars))
        self.undo_provider.assert_not_called()

    def test_expression_detection_uses_eval_not_silent_eval_expression(self):
        par = broken_expression()
        par.evalExpression = lambda: None

        self.assertEqual(len(inspect_broken_pars(FakeOp("/root", [par]))), 1)
        self.assertEqual(par.eval_calls, 1)

    def test_broken_bind_evaluation_is_confirmed_with_parameter_context(self):
        par = broken_bind()
        root = FakeOp("/root", [par])

        found = inspect_broken_pars(root)

        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].prior_mode, "BIND")
        self.assertEqual(found[0].reason, "bind_evaluation_failed")
        self.assertEqual(found[0].source, par._bind_expr)
        self.assertIn("missing operator", found[0].detail)
        self.assertEqual(root.bind_evaluations, [
            "(lambda curPar: (\nop('missing').par.Value\n))(me.par['Brokenbind'])",
        ])
        self.assertEqual(par.writes, [])

    def test_intentional_none_bind_is_preserved(self):
        par = FakePar("Nullable", Mode.BIND, bind_expr="None", bind_result=None)
        root = FakeOp("/root", [par])

        self.assertEqual(inspect_broken_pars(root), [])
        report = clear_broken_pars(root)

        self.assertEqual(report.changed, ())
        self.assertEqual(report.failed, ())
        self.assertEqual(len(report.skipped), 1)
        self.assertEqual(par._mode, Mode.BIND)
        self.assertEqual(par._bind_expr, "None")
        self.assertEqual(par.writes, [])
        self.undo_provider.assert_not_called()

    def test_commented_and_multiline_none_binds_use_valid_python_and_are_preserved(self):
        for source in ("None # intentionally unbound", "(\n    None\n)"):
            with self.subTest(source=source):
                par = FakePar("Nullable", Mode.BIND, bind_expr=source)
                root = FakeOp("/root", [par])
                me = SimpleNamespace(par={par.name: par})

                def evaluate(expression):
                    root.bind_evaluations.append(expression)
                    return eval(expression, {"me": me})

                root.evalExpression = evaluate

                self.assertEqual(inspect_broken_pars(root), [])
                report = clear_broken_pars(root)

                self.assertEqual(report.changed, ())
                self.assertEqual(report.failed, ())
                self.assertEqual([issue.reason for issue in report.skipped], ["null_bind"])
                self.assertEqual(len(root.bind_evaluations), 2)
                self.assertEqual(par._mode, Mode.BIND)
                self.assertEqual(par._bind_expr, source)
                self.assertEqual(par.writes, [])
                self.undo_provider.assert_not_called()

    def test_unresolved_native_context_binds_are_skipped_without_evaluation(self):
        for context in ("curPar", "curBlock", "curSeq"):
            for source in (
                f"{context}.owner.par.Gain",
                f"me.{context}.owner.par.Gain",
                f"getattr(me, {context!r})",
            ):
                with self.subTest(source=source):
                    par = FakePar(
                        "Contextual", Mode.BIND, bind_expr=source,
                        bind_error=RuntimeError("native context must not be re-evaluated"),
                    )
                    root = FakeOp("/root", [par])

                    self.assertEqual(inspect_broken_pars(root), [])
                    report = clear_broken_pars(root)

                    self.assertEqual(report.changed, ())
                    self.assertEqual(report.failed, ())
                    self.assertEqual([issue.reason for issue in report.skipped], ["bind_context_unavailable"])
                    self.assertEqual(root.bind_evaluations, [])
                    self.assertEqual(par._mode, Mode.BIND)
                    self.assertEqual(par._bind_expr, source)
                    self.assertEqual(par.writes, [])
                    self.undo_provider.assert_not_called()

    def test_resolved_native_context_bind_master_is_preserved_before_context_check(self):
        par = FakePar(
            "Contextual", Mode.BIND, bind_expr="curPar.owner.par.Gain",
            master=SimpleNamespace(valid=True),
            bind_error=RuntimeError("resolved native bind must not be re-evaluated"),
        )
        root = FakeOp("/root", [par])

        self.assertEqual(inspect_broken_pars(root), [])
        report = clear_broken_pars(root)

        self.assertEqual(report.changed, ())
        self.assertEqual(report.failed, ())
        self.assertEqual([issue.reason for issue in report.skipped], ["valid_bind"])
        self.assertEqual(root.bind_evaluations, [])
        self.assertEqual(par.writes, [])

    def test_non_parameter_bind_masters_are_healthy_without_re_evaluation(self):
        masters = (object(), SimpleNamespace(valid=True), (object(), "text"))
        pars = [
            FakePar(f"Bound{index}", Mode.BIND, bind_expr="valid native binding", master=master)
            for index, master in enumerate(masters)
        ]
        root = FakeOp("/root", pars)

        self.assertEqual(inspect_broken_pars(root), [])
        report = clear_broken_pars(root)

        self.assertEqual(report.changed, ())
        self.assertEqual(report.failed, ())
        self.assertEqual(root.bind_evaluations, [])
        self.assertTrue(all(not par.writes for par in pars))

    def test_invalid_native_bind_master_is_broken(self):
        par = FakePar("Bound", Mode.BIND, bind_expr="deleted master", master=SimpleNamespace(valid=False))
        root = FakeOp("/root", [par])

        found = inspect_broken_pars(root)
        report = clear_broken_pars(root)

        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].prior_mode, "BIND")
        self.assertEqual(report.changed, tuple(found))
        self.assertEqual(par._mode, Mode.CONSTANT)
        self.assertEqual(par._bind_expr, "")

    def test_incomplete_inspection_raises_without_repairing(self):
        unreadable = FakePar("Unavailable")
        unreadable.mode_error = RuntimeError("mode unavailable")
        good_candidate = broken_expression("Broken")

        with self.assertRaises(RuntimeError):
            inspect_broken_pars(FakeOp("/root", [good_candidate, unreadable]))

        self.assertEqual(good_candidate.writes, [])
        self.assertEqual(unreadable.writes, [])
        self.undo_provider.assert_not_called()

    def test_unavailable_bind_evaluator_is_inspection_failure(self):
        par = FakePar("Bound", Mode.BIND, bind_expr="None")
        root = FakeOp("/root", [par])
        root.evalExpression = None

        with self.assertRaises(RuntimeError):
            inspect_broken_pars(root)
        report = clear_broken_pars(root)

        self.assertEqual(report.changed, ())
        self.assertEqual(len(report.failed), 1)
        self.assertEqual(report.failed[0].parameter_name, "Bound")
        self.assertEqual(par.writes, [])
        self.assertEqual(self.undo.calls, [])

    def test_binding_metadata_failure_does_not_authorize_repair(self):
        par = broken_bind()
        par.master_error = RuntimeError("master metadata unavailable")
        root = FakeOp("/root", [par])

        report = clear_broken_pars(root)

        self.assertEqual(report.changed, ())
        self.assertEqual(len(report.failed), 1)
        self.assertEqual(par.writes, [])
        self.assertEqual(root.bind_evaluations, [])
        self.assertEqual(self.undo.calls, [])

    def test_active_source_metadata_failure_does_not_evaluate_or_repair(self):
        par = broken_expression()
        par.source_error = RuntimeError("source unavailable")
        root = FakeOp("/root", [par])

        report = clear_broken_pars(root)

        self.assertEqual(report.changed, ())
        self.assertEqual(len(report.failed), 1)
        self.assertIn("source unavailable", report.failed[0].detail)
        self.assertEqual(par.eval_calls, 0)
        self.assertEqual(par.writes, [])
        self.assertEqual(self.undo.calls, [])

    def test_deleted_parameter_is_failure_and_never_repaired(self):
        par = broken_expression()
        par.valid = False

        report = clear_broken_pars(FakeOp("/root", [par]))

        self.assertEqual(report.changed, ())
        self.assertEqual(len(report.failed), 1)
        self.assertEqual(par.eval_calls, 0)
        self.assertEqual(par.writes, [])

    def test_parameter_enumeration_failure_does_not_hide_other_owners(self):
        unreadable = FakeOp("/root/a")

        def fail_pars():
            raise RuntimeError("parameters unavailable")

        unreadable.pars = fail_pars
        broken = broken_expression()
        child = FakeOp("/root/b", [broken])
        root = FakeOp("/root", children=[child, unreadable])

        with self.assertRaises(RuntimeError):
            inspect_broken_pars(root, recursive=True)
        report = clear_broken_pars(root, recursive=True)

        self.assertEqual([(par.operator_path, par.parameter_name) for par in report.changed], [("/root/b", "Broken")])
        self.assertEqual([(issue.operator_path, issue.parameter_name) for issue in report.failed], [("/root/a", "*")])
        self.assertIn("parameters unavailable", report.failed[0].detail)
        self.assertEqual(broken._mode, Mode.CONSTANT)
        self.assert_undo_batch()

    def test_later_owner_deleted_during_evaluation_uses_captured_path_and_continues(self):
        class ExpiringOp(FakeOp):
            def __init__(self, path, pars):
                self.valid = True
                super().__init__(path, pars)

            @property
            def path(self):
                if not self.valid:
                    raise RuntimeError("deleted native operator has no readable path")
                return self._path

            @path.setter
            def path(self, value):
                self._path = value

            def pars(self):
                if not self.valid:
                    raise AssertionError("deleted native operator parameters were accessed")
                return super().pars()

        deleted_par = broken_expression("Deleted")
        deleted_owner = ExpiringOp("/root/b", [deleted_par])
        invalidates = broken_expression("Invalidates")
        invalidates.on_eval = lambda _par: setattr(deleted_owner, "valid", False)
        first_owner = FakeOp("/root/a", [invalidates])
        survives = broken_expression("Survives")
        last_owner = FakeOp("/root/c", [survives])
        root = FakeOp("/root", children=[last_owner, deleted_owner, first_owner])

        report = clear_broken_pars(root, recursive=True)

        self.assertEqual([(par.operator_path, par.parameter_name) for par in report.changed], [
            ("/root/a", "Invalidates"), ("/root/c", "Survives"),
        ])
        self.assertEqual([(issue.operator_path, issue.parameter_name) for issue in report.failed], [("/root/b", "*")])
        self.assertIn("deleted", report.failed[0].detail)
        self.assertEqual(deleted_par.eval_calls, 0)
        self.assertEqual(deleted_par.writes, [])
        self.assertEqual(survives._mode, Mode.CONSTANT)
        self.assert_undo_batch()

    def test_nonrecursive_inspects_only_root_parameters(self):
        root_par = broken_expression("Root")
        child_par = broken_expression("Child")
        grandchild_par = broken_expression("Grandchild")
        grandchild = FakeOp("/root/child/grandchild", [grandchild_par])
        child = FakeOp("/root/child", [child_par], [grandchild])
        root = FakeOp("/root", [root_par], [child])

        found = inspect_broken_pars(root)

        self.assertEqual([(par.operator_path, par.parameter_name) for par in found], [("/root", "Root")])
        self.assertEqual(child_par.eval_calls, 0)
        self.assertEqual(grandchild_par.eval_calls, 0)

    def test_recursive_order_and_utility_annotation_exclusion(self):
        skipped_pars = [broken_expression(f"Excluded{index}") for index in range(4)]
        hidden_descendant = FakeOp("/root/utility/child", [skipped_pars[0]])
        utility = FakeOp("/root/utility", [skipped_pars[1]], [hidden_descendant], utility=True)
        annotations = [
            FakeOp("/root/annotation", [skipped_pars[2]], op_type="annotateCOMP"),
            FakeOp("/root/annotation_short", [skipped_pars[3]], op_type="annotate"),
        ]
        child_z = FakeOp("/root/z", [broken_expression("Z"), broken_expression("A")], op_type="textDAT")
        child_a = FakeOp("/root/a", [broken_expression("Child")])
        root = FakeOp("/root", [broken_expression("Z"), broken_expression("A")], [child_z, utility, *annotations, child_a])

        found = inspect_broken_pars(root, recursive=True)

        self.assertEqual([(par.operator_path, par.parameter_name) for par in found], [
            ("/root", "A"), ("/root", "Z"), ("/root/a", "Child"), ("/root/z", "A"), ("/root/z", "Z"),
        ])
        self.assertTrue(all(par.eval_calls == 0 for par in skipped_pars))

    def test_explicit_utility_and_annotation_roots_are_excluded(self):
        for options in ({"utility": True}, {"op_type": "annotateCOMP"}, {"op_type": "annotate"}):
            with self.subTest(options=options):
                par = broken_expression()
                root = FakeOp("/root", [par], **options)

                self.assertEqual(inspect_broken_pars(root), [])
                self.assertEqual(clear_broken_pars(root).changed, ())
                self.assertEqual(par.eval_calls, 0)
                self.assertEqual(par.writes, [])

    def test_repairs_only_active_sources_and_preserves_other_state(self):
        expression = broken_expression("Expression")
        expression._bind_expr = "inactive bind"
        binding = broken_bind("Binding")
        binding._expr = "inactive expression"
        pars = [expression, binding]
        before = [{field: getattr(par, field) for field in (
            "val", "default", "defaultExpr", "defaultBindExpr", "defaultMode", "exportOP", "exportSource",
        )} for par in pars]

        report = clear_broken_pars(FakeOp("/root", pars))

        self.assertEqual([par.parameter_name for par in report.changed], ["Binding", "Expression"])
        self.assertEqual(report.failed, ())
        self.assertEqual(expression.writes, [("expr", ""), ("mode", Mode.CONSTANT)])
        self.assertEqual(binding.writes, [("bindExpr", ""), ("mode", Mode.CONSTANT)])
        self.assertEqual(expression._bind_expr, "inactive bind")
        self.assertEqual(binding._expr, "inactive expression")
        self.assertTrue(all(par._mode is Mode.CONSTANT for par in pars))
        self.assertEqual(before, [{field: getattr(par, field) for field in state} for par, state in zip(pars, before)])
        self.assert_undo_batch()

    def test_repeat_run_on_repaired_tree_has_no_writes_or_undo_block(self):
        par = broken_expression()
        root = FakeOp("/root", [par])
        first = clear_broken_pars(root)
        writes_after_first = list(par.writes)
        undo_after_first = list(self.undo.calls)

        second = clear_broken_pars(root)

        self.assertEqual(len(first.changed), 1)
        self.assertEqual(second.changed, ())
        self.assertEqual(second.failed, ())
        self.assertEqual(len(second.skipped), 1)
        self.assertEqual(par.writes, writes_after_first)
        self.assertEqual(self.undo.calls, undo_after_first)
        self.assertEqual(inspect_broken_pars(root), [])

    def test_recovered_candidate_is_skipped_on_second_inspection(self):
        par = broken_expression()

        def recover(candidate):
            if candidate.eval_calls == 2:
                candidate.evaluation_error = None
                candidate.result = None

        par.on_eval = recover

        report = clear_broken_pars(FakeOp("/root", [par]))

        self.assertEqual(report.changed, ())
        self.assertEqual(report.failed, ())
        self.assertEqual([issue.parameter_name for issue in report.skipped], ["Broken"])
        self.assertEqual(par.writes, [])
        self.undo_provider.assert_not_called()

    def test_changed_source_is_skipped_even_when_still_broken(self):
        par = broken_expression()

        def change_source(candidate):
            if candidate.eval_calls == 2:
                candidate._expr = "new missing source"

        par.on_eval = change_source

        report = clear_broken_pars(FakeOp("/root", [par]))

        self.assertEqual(report.changed, ())
        self.assertEqual(report.failed, ())
        self.assertEqual(len(report.skipped), 1)
        self.assertEqual(par._expr, "new missing source")
        self.assertEqual(par.writes, [])
        self.undo_provider.assert_not_called()

    def test_candidate_mode_change_is_skipped_without_touching_source(self):
        par = broken_expression()

        def change_mode(candidate):
            if candidate.mode_reads == 2:
                candidate._mode = Mode.EXPORT

        par.on_mode_read = change_mode

        report = clear_broken_pars(FakeOp("/root", [par]))

        self.assertEqual(report.changed, ())
        self.assertEqual(report.failed, ())
        self.assertEqual(len(report.skipped), 1)
        self.assertEqual(par._mode, Mode.EXPORT)
        self.assertEqual(par._expr, "1 / 0")
        self.assertEqual(par.writes, [])

    def test_per_parameter_inspection_failure_does_not_stop_other_repairs(self):
        unavailable = FakePar("Aunavailable")
        unavailable.mode_error = RuntimeError("cannot read mode")
        broken = broken_expression("Bbroken")
        root = FakeOp("/root", [broken, unavailable])

        report = clear_broken_pars(root)

        self.assertEqual([par.parameter_name for par in report.changed], ["Bbroken"])
        self.assertEqual([issue.parameter_name for issue in report.failed], ["Aunavailable"])
        self.assertIn("cannot read mode", report.failed[0].detail)
        self.assertEqual(unavailable.writes, [])
        self.assertEqual(broken._mode, Mode.CONSTANT)
        self.assert_undo_batch()

    def test_source_setter_failure_is_reported_and_batch_continues(self):
        failed = broken_expression("Afailed")
        failed.setter_errors["expr"] = RuntimeError("expression setter refused")
        succeeds = broken_expression("Bsucceeds")

        report = clear_broken_pars(FakeOp("/root", [succeeds, failed]))

        self.assertEqual([issue.parameter_name for issue in report.failed], ["Afailed"])
        self.assertIn("setter refused", report.failed[0].detail)
        self.assertEqual([par.parameter_name for par in report.changed], ["Bsucceeds"])
        self.assertEqual(failed._expr, "1 / 0")
        self.assertEqual(failed._mode, Mode.EXPRESSION)
        self.assertEqual(succeeds._mode, Mode.CONSTANT)
        self.assert_undo_batch()

    def test_mode_setter_failure_still_closes_undo_and_continues(self):
        failed = broken_expression("Afailed")
        failed.setter_errors["mode"] = RuntimeError("mode setter refused")
        succeeds = broken_expression("Bsucceeds")

        report = clear_broken_pars(FakeOp("/root", [failed, succeeds]))

        self.assertEqual([issue.parameter_name for issue in report.failed], ["Afailed"])
        self.assertIn("mode setter refused", report.failed[0].detail)
        self.assertEqual([par.parameter_name for par in report.changed], ["Bsucceeds"])
        # The attempted source clear is partial work, not a successful repair.
        self.assertEqual(failed._expr, "")
        self.assertEqual(failed._mode, Mode.EXPRESSION)
        self.assertEqual(succeeds._mode, Mode.CONSTANT)
        self.assert_undo_batch()

    def test_base_exception_from_evaluation_is_not_swallowed(self):
        par = broken_expression()
        par.evaluation_error = KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            inspect_broken_pars(FakeOp("/root", [par]))

        self.assertEqual(par.writes, [])


if __name__ == "__main__":
    unittest.main()
