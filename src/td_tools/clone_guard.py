"""Guards against TouchDesigner's clone-sync structural-par crash family.

An armed clone (a COMP whose ``par.clone`` resolves to a master with
``par.enablecloning`` on) makes the master's entire custom parameter table
an invisible external consumer: TouchDesigner propagates every structural
par change -- sequence block insert/destroy/move, ``numBlocks`` writes, par
creation, metadata writes -- into the clone synchronously, in the same
frame. This has crashed/frozen TouchDesigner (see ``docs/sequence-safety.md``
"Clone masters"). These helpers detect the condition and refuse structural
work instead of letting it run into that crash family.
"""

from __future__ import annotations

from typing import Any

from .call_debug import trace_public_call

try:
    from td import debug  # type: ignore
except (ImportError, ModuleNotFoundError):
    from .td_mock import debug


class CloneGuardError(RuntimeError):
    """Raised when structural par work is refused because of an armed clone."""


@trace_public_call("clone_guard.find_clones")
def find_clones(master: Any, *, armed_only: bool = True) -> list[Any]:
    """Return clones of ``master`` via the native ``COMP.clones`` reverse lookup.

    Live-verified on TouchDesigner 2025.33070: ``COMP.clones`` only lists
    *actively armed* clones (``enablecloning`` on) -- a disarmed "frozen
    copy" clone with a valid ``clone`` reference disappears from ``.clones``
    the instant it is disarmed, and reappears the instant it is re-armed.
    This differs from the docs.derivative.ca prose ("a list of all
    components cloned to this component"), which does not mention the
    ``enablecloning`` filtering. Because of this, ``armed_only`` currently
    has no live effect -- both branches return whatever ``.clones`` reports,
    which is already armed-only. The flag is kept for API stability and in
    case a future TD build's ``.clones`` semantics change; the
    ``is_armed_clone_of`` re-check below is defense in depth against that.
    Finding *disarmed* clones of a master (e.g. for an audit) is not
    supported by this function -- it would require a project-wide textual
    ``findChildren`` scan, which reintroduces the risk of missing indirect
    clone expressions that the native reverse lookup was chosen to avoid.
    """
    clones = list(getattr(master, "clones", None) or [])
    if not armed_only:
        return clones
    # `clones` came from `master.clones`, so TD has already established each
    # entry is a clone of `master` -- re-verify only the armed state here.
    # Deliberately does not pass `master=` to `is_armed_clone_of`: an extra
    # `.eval() is master` identity re-check would only add a false-negative
    # risk (dropping a real armed clone if `.eval()` ever returns a
    # distinct-but-equal OP wrapper) without adding real safety.
    return [clone for clone in clones if is_armed_clone_of(clone) is not None]


@trace_public_call("clone_guard.is_armed_clone_of")
def is_armed_clone_of(op: Any, master: Any = None) -> Any:
    """Return the resolved clone master when ``op`` is an armed clone, else ``None``.

    An armed clone is a COMP whose ``par.clone`` resolves to another COMP and
    whose ``par.enablecloning`` is on. If ``master`` is given, only match when
    the resolved master is that exact COMP.
    """
    par = getattr(op, "par", None)
    clone_par = getattr(par, "clone", None)
    if clone_par is None:
        return None
    try:
        target = clone_par.eval()
    except (AttributeError, TypeError, ValueError):
        return None
    if target is None or target == "":
        return None
    if master is not None and target is not master:
        return None
    enable = getattr(par, "enablecloning", None)
    if enable is not None:
        try:
            if not enable.eval():
                return None
        except (AttributeError, TypeError, ValueError):
            return None
    return target


@trace_public_call("clone_guard.clone_guard_reason")
def clone_guard_reason(owner: Any) -> str | None:
    """Return a refusal reason for structural par work on ``owner``, or ``None`` if safe.

    Refuses when ``owner`` is itself an armed clone (its par table is owned
    by TouchDesigner's clone sync, not by ``owner``'s own extension) or when
    armed clones of ``owner`` exist (they receive every structural par
    change synchronously, in the same frame the change is made).
    """
    master = is_armed_clone_of(owner)
    if master is not None:
        return f"{_describe(owner)} is an armed clone of {_describe(master)}"
    armed = find_clones(owner, armed_only=True)
    if armed:
        names = ", ".join(_describe(clone) for clone in armed)
        return f"armed clone(s) reference this master: {names}"
    return None


def report_clone_guard_error(owner: Any, message: str, *, warning: bool = False) -> None:
    """Report a clone diagnostic, using a script warning for non-blocking advice.

    Structural sequence refusals retain the default script-error severity.
    BaseEXT initialization passes ``warning=True`` for clone relationships.
    """
    try:
        debug(f"[td_tools.clone_guard] {message}")
    except Exception:
        pass
    report = getattr(owner, "addScriptWarning" if warning else "addScriptError", None)
    if report is not None:
        try:
            report(message)
        except Exception:
            pass


def _describe(op: Any) -> str:
    path = getattr(op, "path", None)
    if isinstance(path, str) and path:
        return path
    name = getattr(op, "name", None)
    if isinstance(name, str) and name:
        return name
    return repr(op)
