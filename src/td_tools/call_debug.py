"""Opt-in debug tracing for the supported td_tools public API."""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from functools import wraps
from typing import Any, TypeVar, cast, overload

try:
    from td import debug as _td_debug  # type: ignore
except (ImportError, ModuleNotFoundError):
    from .td_mock import debug as _td_debug


F = TypeVar("F", bound=Callable[..., Any])
C = TypeVar("C", bound=type[Any])

_TARGET_OVERRIDE = "_td_tools_call_debug_override"
_active_target: ContextVar[object | None] = ContextVar("td_tools_call_debug_target", default=None)
_global_enabled = False
_debug_sink: Callable[[str], None] = _td_debug
_registered_calls: set[str] = set()
_secret_name = re.compile(r"(?:password|passwd|secret|token|api[_-]?key|credential)", re.IGNORECASE)


SUPPORTED_PUBLIC_CALLS = (
    "BaseEXT.__init__",
    "BaseEXT.GetPage",
    "BaseEXT.SuspendCallbacks",
    "BaseEXT.EnableStubs",
    "BaseEXT.DisableStubs",
    "BaseEXT.UpdateStubs",
    "BaseEXT.dispatch_par_value_change",
    "BaseEXT.dispatch_par_pulse",
    "BaseEXT.dispatch_par_values_changed",
    "BaseEXT.dispatch_seq_values_changed",
    "BaseEXT.dispatch_par_group_values_changed",
    "BaseEXT.HandleParValueChange",
    "BaseEXT.HandleParValuesChanged",
    "BaseEXT.HandleParGroupValuesChanged",
    "BaseEXT.HandleSeqValuesChanged",
    "BaseEXT.HandleParPulse",
    "BaseEXT.HandleCustomParsChanged",
    "ConfigLoaderEXT.__init__",
    "ConfigLoaderEXT.onInitTD",
    "ConfigLoaderEXT.postInit",
    "ConfigLoaderEXT.Reload",
    "ConfigLoaderEXT.SetupVSCode",
    "ConfigLoaderEXT.onParVscodesetup",
    "ConfigLoaderEXT.onParVscoderefresh",
    "ConfigLoaderEXT.CurrentMode",
    "ConfigLoaderEXT.StatePath",
    "ConfigLoaderEXT.GetOpState",
    "ConfigLoaderEXT.SetOpState",
    "ConfigLoaderEXT.GetProjectState",
    "ConfigLoaderEXT.SetProjectState",
    "NoNodeMixin.__init__",
    "NoNodeMixin.RegisterChopExec",
    "NoNodeMixin.DeregisterChopExec",
    "NoNodeMixin.RegisterDatExec",
    "NoNodeMixin.DeregisterDatExec",
    "NoNodeMixin.RegisterParExec",
    "NoNodeMixin.DeregisterParExec",
    "NoNodeMixin.RegisterKeyboardShortcut",
    "NoNodeMixin.DeregisterKeyboardShortcut",
    "NoNodeMixin.HandleChopExec",
    "NoNodeMixin.HandleDatExec",
    "NoNodeMixin.HandleParExec",
    "NoNodeMixin.HandleKeyboardShortcut",
    "PresetLibrary.__init__",
    "PresetLibrary.load",
    "PresetLibrary.refresh_if_changed",
    "PresetLibrary.adopt_tables",
    "PresetLibrary.catalog",
    "PresetLibrary.get",
    "PresetLibrary.modified_keys",
    "PresetLibrary.is_modified",
    "PresetLibrary.save_as",
    "PresetLibrary.save",
    "ParameterTransaction.__init__",
    "ParameterTransaction.preflight",
    "ParameterTransaction.begin",
    "ParameterTransaction.ready",
    "ParameterTransaction.verify",
    "ParameterTransaction.rollback",
    "ParameterTransaction.commit",
    "ParameterTransaction.release",
    "ParameterAdapter.__init__",
    "ParameterAdapter.sequences",
    "ParameterAdapter.parameters",
    "ParameterAdapter.capture",
    "ParameterAdapter.transaction",
    "TableTransaction.__init__",
    "TableTransaction.preflight",
    "TableTransaction.begin",
    "TableTransaction.ready",
    "TableTransaction.verify",
    "TableTransaction.rollback",
    "TableTransaction.commit",
    "TableTransaction.release",
    "TableAdapter.__init__",
    "TableAdapter.tables",
    "TableAdapter.capture",
    "TableAdapter.transaction",
    "PresetMixin.__init__",
    "PresetMixin.CapturePreset",
    "PresetMixin.SavePresetAs",
    "PresetMixin.SavePreset",
    "PresetMixin.RecallPreset",
    "PresetMixin.RefreshPresetStatus",
    "ParTemplate.__init__",
    "ParTemplate.createPar",
    "ParTemplate.createPars",
    "ParTemplate.ensurePar",
    "ParTemplate.ensurePars",
    "callbacks.on_parameter",
    "callbacks.on_group",
    "callbacks.on_sequence_member",
    "callbacks.on_sequence_block",
    "callbacks.on_value_change",
    "callbacks.on_pulse",
    "SeqTemplate.__init__",
    "SeqTemplate.createPar",
    "BrokenPar.__init__",
    "ParIssue.__init__",
    "ClearBrokenParsReport.__init__",
    "params.inspect_broken_pars",
    "params.clear_broken_pars",
    "clone_guard.find_clones",
    "clone_guard.is_armed_clone_of",
    "clone_guard.clone_guard_reason",
    "config.load_yaml_config",
    "config.apply_config",
    "config.current_mode",
    "config.project_config",
    "config.state_path",
    "config.set_state_path",
    "config.get_op_state",
    "config.set_op_state",
    "config.set_op_states",
    "config.get_project_state",
    "config.set_project_state",
    "sequence.SyncSequenceFromNames",
    "MonitorSequence.__init__",
    "MonitorSequence.update",
    "sequence.copy_par_metadata",
    "devtools.td_python_executable",
    "devtools.workspace_path",
    "devtools.workspace_document",
    "devtools.write_workspace",
    "devtools.setup_vscode",
    "devtools.main",
    "stubs.ensure_typings",
    "stubs.write_extension_stub",
    "stubs.annotation_attributes",
    "stubs.plan_class_annotations",
    "stubs.annotate_class_source",
    "stubs.stubify_source",
    "stubs.inject_class_attributes",
    "stubs.extension_source",
    "stubs.project_folder",
    "stubs.place_typing",
)


def set_call_debug(enabled: bool | None, *, target: object | None = None) -> None:
    """Set global tracing or a tri-state override for one target.

    Passing ``None`` clears a target override. Global state accepts only bools.
    """
    global _global_enabled
    if target is None:
        if not isinstance(enabled, bool):
            raise TypeError("global call debug state must be bool")
        _global_enabled = enabled
        return
    if enabled is None:
        try:
            delattr(target, _TARGET_OVERRIDE)
        except AttributeError:
            pass
        return
    if not isinstance(enabled, bool):
        raise TypeError("target call debug state must be bool or None")
    try:
        setattr(target, _TARGET_OVERRIDE, enabled)
    except (AttributeError, TypeError) as exc:
        raise TypeError("call debug target must support Python attributes") from exc


def is_call_debug_enabled(*, target: object | None = None) -> bool:
    """Return the effective tracing state for a target or current call scope."""
    effective_target = target if target is not None else _active_target.get()
    override = _target_override(effective_target)
    return _global_enabled if override is None else override


def trace_public_call(
    name: str,
    *,
    target_resolver: Callable[[tuple[Any, ...], dict[str, Any]], object | None] | None = None,
    constructor: bool = False,
) -> Callable[[F], F]:
    """Decorate one supported call without changing its visible signature."""
    def decorator(func: F) -> F:
        _registered_calls.add(name)
        signature = inspect.signature(func)

        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            target = target_resolver(args, kwargs) if target_resolver is not None else None
            inherited_target = _active_target.get()
            effective_target = target if target is not None else inherited_target
            enabled = _global_enabled if constructor else _effective_enabled(effective_target)
            if enabled:
                _emit_call(name, signature, args, kwargs)
            token = _active_target.set(target) if target is not None else None
            try:
                return func(*args, **kwargs)
            finally:
                if token is not None:
                    _active_target.reset(token)

        return cast(F, wrapper)

    return decorator


@overload
def trace_public_class(
    cls: C,
    *,
    class_target_attr: str | None = None,
    exclude: set[str] | None = None,
) -> C: ...


@overload
def trace_public_class(
    cls: None = None,
    *,
    class_target_attr: str | None = None,
    exclude: set[str] | None = None,
) -> Callable[[C], C]: ...


def trace_public_class(
    cls: C | None = None,
    *,
    class_target_attr: str | None = None,
    exclude: set[str] | None = None,
) -> C | Callable[[C], C]:
    """Trace constructors and public methods defined directly on a class."""
    excluded = exclude or set()

    def decorate(target_cls: C) -> C:
        for method_name, descriptor in list(vars(target_cls).items()):
            if method_name in excluded:
                continue
            if method_name != "__init__" and method_name.startswith("_"):
                continue
            call_name = f"{target_cls.__name__}.{method_name}"
            if inspect.isfunction(descriptor):
                resolver = _first_arg_target
                wrapped = trace_public_call(
                    call_name,
                    target_resolver=resolver,
                    constructor=method_name == "__init__",
                )(descriptor)
                setattr(target_cls, method_name, wrapped)
            elif isinstance(descriptor, classmethod):
                resolver = _classmethod_target_resolver(descriptor.__func__, class_target_attr)
                wrapped = trace_public_call(call_name, target_resolver=resolver)(descriptor.__func__)
                setattr(target_cls, method_name, classmethod(wrapped))
            elif isinstance(descriptor, staticmethod):
                wrapped = trace_public_call(call_name)(descriptor.__func__)
                setattr(target_cls, method_name, staticmethod(wrapped))
        return target_cls

    if cls is None:
        return decorate
    return decorate(cls)


def registered_public_calls() -> tuple[str, ...]:
    """Return the instrumented call inventory for verification and tooling."""
    return tuple(sorted(_registered_calls))


def _first_arg_target(args: tuple[Any, ...], _kwargs: dict[str, Any]) -> object | None:
    return args[0] if args else None


def _classmethod_target_resolver(
    func: Callable[..., Any],
    class_target_attr: str | None,
) -> Callable[[tuple[Any, ...], dict[str, Any]], object | None]:
    parameters = tuple(inspect.signature(func).parameters)
    extension_index = parameters.index("extension_self") if "extension_self" in parameters else None

    def resolve(args: tuple[Any, ...], kwargs: dict[str, Any]) -> object | None:
        if "extension_self" in kwargs:
            return kwargs["extension_self"]
        if extension_index is not None and extension_index < len(args):
            return args[extension_index]
        cls = args[0] if args else None
        return getattr(cls, class_target_attr, None) if cls is not None and class_target_attr else None

    return resolve


def _target_override(target: object | None) -> bool | None:
    if target is None:
        return None
    value = getattr(target, _TARGET_OVERRIDE, None)
    return value if isinstance(value, bool) else None


def _effective_enabled(target: object | None) -> bool:
    override = _target_override(target)
    return _global_enabled if override is None else override


def _emit_call(
    name: str,
    signature: inspect.Signature,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> None:
    try:
        bound = signature.bind_partial(*args, **kwargs)
        values = []
        for parameter_name, value in bound.arguments.items():
            if parameter_name in {"self", "cls"}:
                continue
            values.append(f"{parameter_name}={_format_argument(parameter_name, value)}")
        suffix = _truncate(f"({', '.join(values)})", 480)
    except Exception:
        suffix = "(<arguments unavailable>)"
    try:
        _debug_sink(f"[td_tools.call] {name}{suffix}")
    except Exception:
        pass


def _format_argument(name: str, value: Any) -> str:
    if _secret_name.search(name):
        return "<redacted>"
    if name == "par":
        # Validity first: a retired Par must not be touched by isinstance(),
        # .name, or repr(). A throwing ``valid`` propagates to _emit_call's
        # arguments-unavailable fallback.
        if getattr(value, "valid", True) is False:
            return "<retired Par>"
    if value is None or isinstance(value, (bool, int, float)):
        return repr(value)
    if isinstance(value, str):
        return _truncate(repr(value), 96)
    if isinstance(value, bytes):
        return f"<bytes len={len(value)}>"
    if isinstance(value, Mapping):
        return f"<{type(value).__name__} len={len(value)}>"
    if isinstance(value, (list, tuple, set, frozenset)):
        return f"<{type(value).__name__} len={len(value)}>"
    object_name = getattr(value, "name", None)
    if isinstance(object_name, str):
        return f"{type(value).__name__}({_truncate(repr(object_name), 64)})"
    if callable(value):
        callable_name = getattr(value, "__qualname__", getattr(value, "__name__", type(value).__name__))
        return f"<callable {callable_name}>"
    try:
        return _truncate(repr(value), 96)
    except Exception:
        return f"<{type(value).__name__} repr unavailable>"


def _truncate(value: str, limit: int) -> str:
    return value if len(value) <= limit else f"{value[: limit - 3]}..."


def _set_debug_sink(sink: Callable[[str], None]) -> None:
    global _debug_sink
    _debug_sink = sink


def _reset_call_debug_on_package_load() -> None:
    global _global_enabled, _debug_sink
    _global_enabled = False
    _debug_sink = _td_debug
    _active_target.set(None)
