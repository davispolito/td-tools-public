"""Report-first inspection and explicit repair of active parameter failures.

No TouchDesigner import is required. Native parameter access and the optional
undo service are resolved only when a caller invokes these functions.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import Any

from .call_debug import trace_public_call, trace_public_class


@trace_public_class
@dataclass(frozen=True)
class ParIssue:
    """Plain diagnostic data; never retains a native operator or parameter."""

    operator_path: str
    parameter_name: str
    prior_mode: str
    reason: str
    detail: str


@trace_public_class
@dataclass(frozen=True)
class BrokenPar:
    """A confirmed failure with its active source captured for rechecking."""

    operator_path: str
    parameter_name: str
    prior_mode: str
    reason: str
    detail: str
    source: str


@trace_public_class
@dataclass(frozen=True)
class ClearBrokenParsReport:
    """Ordered repair outcomes, including healthy or inconclusive skips."""

    changed: tuple[BrokenPar, ...] = ()
    skipped: tuple[ParIssue, ...] = ()
    failed: tuple[ParIssue, ...] = ()


@trace_public_call("params.inspect_broken_pars")
def inspect_broken_pars(root: Any, *, recursive: bool = False) -> list[BrokenPar]:
    """Inspect root's parameters, optionally its descendants, without setters.

    Only active expression and bind modes are evaluated. A null result is not
    evidence of failure. Utilities and annotations (including their children)
    are excluded. Raises RuntimeError if inspection could not be completed;
    an incomplete scan must not masquerade as a clean tree.
    """
    candidates, _skipped, failed = _scan(root, recursive)
    if failed:
        details = "; ".join(
            f"{item.operator_path}:{item.parameter_name}: {item.detail}" for item in failed
        )
        raise RuntimeError(f"parameter inspection incomplete: {details}")
    return [record for _owner, _par, record in candidates]


@trace_public_call("params.clear_broken_pars")
def clear_broken_pars(root: Any, *, recursive: bool = False) -> ClearBrokenParsReport:
    """Clear only confirmed active failures, in one native undo block.

    Each candidate is rechecked immediately before mutation. Clear its active
    source and set CONSTANT mode, without assigning values, defaults, exports
    or the inactive source. A write failure can leave a partial edit: the
    report says so, later candidates continue, and native undo stays available.
    Script errors are intentionally not cleared by this operation.
    """
    candidates, skipped, failed = _scan(root, recursive)
    changed: list[BrokenPar] = []
    undo: Any = None
    opened = False
    try:
        for owner, par, original in candidates:
            state, current = _check(owner, par, original.operator_path)
            if state == "failed":
                failed.append(current)
                continue
            if state != "broken":
                skipped.append(_issue(original, "no_longer_broken", current.detail))
                continue
            if current.prior_mode != original.prior_mode or current.source != original.source:
                skipped.append(_issue(original, "source_changed", "Mode or active source changed during inspection."))
                continue
            try:
                attribute = "expr" if original.prior_mode == "EXPRESSION" else "bindExpr"
                # Evaluation itself can change its source, mode or identity.
                # Compare the live state, not the snapshot _check captured.
                if (
                    _mode_name(par.mode) != original.prior_mode
                    or (getattr(par, attribute) or "") != original.source
                    or str(par.name) != original.parameter_name
                    or str(owner.path) != original.operator_path
                ):
                    skipped.append(_issue(original, "source_changed", "Parameter identity, mode or active source changed during recheck."))
                    continue
                if getattr(par, "valid", True) is False:
                    raise RuntimeError("parameter was deleted during recheck")
                constant = _constant_mode(par.mode)
                if not opened:
                    undo = _get_undo()
                    if undo is not None:
                        undo.startBlock("Clear broken parameters")
                        opened = True
                setattr(par, attribute, "")
                par.mode = constant
                if _mode_name(par.mode) != "CONSTANT" or getattr(par, attribute) not in (None, ""):
                    raise RuntimeError("parameter did not accept the source/mode repair")
            except Exception as exc:
                failed.append(_issue(original, "repair_failed", f"{_error(exc)}; the edit may be partial."))
                continue
            changed.append(original)
    finally:
        if opened:
            undo.endBlock()
    return ClearBrokenParsReport(tuple(changed), _ordered(skipped), _ordered(failed))


def _scan(root: Any, recursive: bool) -> tuple[list[tuple[Any, Any, BrokenPar]], list[ParIssue], list[ParIssue]]:
    candidates: list[tuple[Any, Any, BrokenPar]] = []
    skipped: list[ParIssue] = []
    failed: list[ParIssue] = []
    owners: list[tuple[str, Any]] = []
    pending = [root]
    seen: set[str] = set()
    while pending:
        owner = pending.pop()
        path = "<unavailable>"
        try:
            path = str(owner.path)
            if path in seen:
                continue
            seen.add(path)
            if getattr(owner, "valid", True) is False:
                raise RuntimeError("operator is no longer valid")
            if bool(getattr(owner, "utility", False)) or str(getattr(owner, "type", "")).lower() in ("annotate", "annotatecomp"):
                continue
            owners.append((path, owner))
            if recursive:
                pending.extend(list(getattr(owner, "children", ())))
        except Exception as exc:
            failed.append(ParIssue(path, "*", "UNKNOWN", "traversal_failed", _error(exc)))
    for path, owner in sorted(owners, key=lambda item: item[0]):
        try:
            if getattr(owner, "valid", True) is False:
                raise RuntimeError("operator was deleted during inspection")
            parameters = sorted(owner.pars(), key=lambda item: str(item.name))
        except Exception as exc:
            failed.append(ParIssue(path, "*", "UNKNOWN", "inspection_failed", _error(exc)))
            continue
        for par in parameters:
            state, record = _check(owner, par, path)
            if state == "broken":
                candidates.append((owner, par, record))
            elif state == "failed":
                failed.append(record)
            else:
                skipped.append(record)
    return candidates, skipped, failed


def _check(owner: Any, par: Any, path: str = "<unavailable>") -> tuple[str, Any]:
    name = "?"
    mode = "UNKNOWN"
    try:
        if getattr(owner, "valid", True) is False:
            raise RuntimeError("operator is no longer valid")
        name = str(par.name)
        if getattr(par, "valid", True) is False:
            raise RuntimeError("parameter is no longer valid")
        mode = _mode_name(par.mode)
        if mode not in ("EXPRESSION", "BIND"):
            return "skipped", ParIssue(path, name, mode, "inactive_mode", "Only active expressions and binds are inspected.")
        attribute = "expr" if mode == "EXPRESSION" else "bindExpr"
        source = getattr(par, attribute) or ""
        if not isinstance(source, str):
            raise TypeError("active source is not a string")
        if mode == "EXPRESSION":
            evaluator = par.eval
            if not callable(evaluator):
                raise TypeError("parameter has no callable eval()")
            try:
                evaluator()
            except Exception as exc:
                return "broken", BrokenPar(path, name, mode, "expression_evaluation_failed", _error(exc), source)
            return "skipped", ParIssue(path, name, mode, "valid_expression", "Expression evaluation succeeded.")
        master = par.bindMaster
        if master is not None:
            if getattr(master, "valid", True) is False:
                return "broken", BrokenPar(path, name, mode, "missing_bind_master", "The bind master is no longer valid.", source)
            return "skipped", ParIssue(path, name, mode, "valid_bind", "A live bind master is present.")
        try:
            syntax = ast.parse(source or "None", mode="eval")
        except SyntaxError as exc:
            return "broken", BrokenPar(path, name, mode, "bind_evaluation_failed", _error(exc), source)
        context_names = {"curPar", "curBlock", "curSeq"}
        if any(
            (isinstance(node, ast.Attribute) and node.attr in context_names)
            or (isinstance(node, ast.Name) and node.id in context_names)
            or (isinstance(node, ast.Constant) and node.value in context_names)
            for node in ast.walk(syntax)
            if not isinstance(node, ast.Constant) or isinstance(node.value, str)
        ):
            return "skipped", ParIssue(path, name, mode, "bind_context_unavailable", "Native parameter/sequence context cannot be reproduced safely.")
        evaluator = owner.evalExpression
        if not callable(evaluator):
            raise TypeError("operator has no callable evalExpression()")
        # OP.evalExpression has no locals argument. Bind expressions can use
        # curPar, so explicitly supply that native parameter context.
        expression = f"(lambda curPar: (\n{source or 'None'}\n))(me.par[{name!r}])"
        try:
            value = evaluator(expression)
        except Exception as exc:
            return "broken", BrokenPar(path, name, mode, "bind_evaluation_failed", _error(exc), source)
        reason = "null_bind" if value is None else "unresolved_bind"
        return "skipped", ParIssue(path, name, mode, reason, "No confirmed bind failure; a missing master alone is insufficient.")
    except Exception as exc:
        return "failed", ParIssue(path, name, mode, "inspection_failed", _error(exc))


def _mode_name(mode: Any) -> str:
    name = getattr(mode, "name", None)
    return str(name if name is not None else mode).rsplit(".", 1)[-1].upper()


def _constant_mode(mode: Any) -> Any:
    constant = getattr(type(mode), "CONSTANT", None)
    if constant is not None:
        return constant
    if isinstance(mode, str):
        return "constant" if mode.islower() else "CONSTANT"
    raise TypeError("parameter mode type has no CONSTANT member")


def _get_undo() -> Any:
    try:
        from td import ui  # type: ignore
    except (ImportError, ModuleNotFoundError):
        return None
    return ui.undo


def _issue(record: BrokenPar, reason: str, detail: str) -> ParIssue:
    return ParIssue(record.operator_path, record.parameter_name, record.prior_mode, reason, detail)


def _ordered(issues: list[ParIssue]) -> tuple[ParIssue, ...]:
    return tuple(sorted(issues, key=lambda item: (item.operator_path, item.parameter_name, item.reason)))


def _error(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"
