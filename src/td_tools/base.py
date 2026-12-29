"""Base extension helpers for TouchDesigner components."""

from __future__ import annotations

import re
import inspect
from contextlib import contextmanager
from fnmatch import fnmatch
from typing import Any, Callable, Iterator

from .call_debug import set_call_debug, trace_public_class
from .clone_guard import find_clones, is_armed_clone_of, report_clone_guard_error

try:
    from td import COMP, OP, Par, run  # type: ignore
    from tdutils.TDDefinitions import ParMode  # type: ignore
except (ImportError, ModuleNotFoundError):
    from .td_mock import COMP, OP, Par, ParMode, run


@trace_public_class(exclude={"SetCallDebug"})
class BaseEXT:
    """Base class for TouchDesigner extension classes.

    `BaseEXT` gives an extension direct Python properties for custom parameters
    and centralizes callback dispatch so each extension does not need docked
    parameter execute DATs.
    """

    #: Opt-in declaration for subclasses that create or change parameter
    #: sequences. ``True`` promises that ``__init__`` does no structural
    #: sequence work. Both ``SeqTemplate.createPar`` and ``SyncSequenceFromNames`` refuse changes (raising
    #: ``SequenceInitError``) when a change is attempted inside that extension's
    #: ``__init__`` and nothing has been mutated. Do such work in a deferred
    #: ``postInit``. Read from the class, so it is stateless and inherited.
    network_generating = False

    sequence_pattern = re.compile(r"(\w+?)(\d+)(.+)")
    STORAGE_KEY = "td_tools_base_ext"
    EXCEPT_PAGES_STATIC = ["Version Ctrl", "About", "Info"]
    PAR_EXEC_SUFFIX = "extParExec"
    PAR_GROUP_EXEC_SUFFIX = "extParGroupExec"
    SEQ_EXEC_SUFFIX = "extSeqParExec"
    CALLBACK_HELPER_SUFFIX = "tdtools_callbacks"
    CALLBACK_MODULE_NAME = "tdtools_BaseEXT"
    PACKAGE_NAME = "tdtools_callbacks"
    PACKAGE_SUFFIX = PACKAGE_NAME
    PACKAGE_MODULE_NAME = "BaseEXTCallbacks"
    CALLBACK_TOX_TAG = "tox"
    CALLBACK_EXCLUDE_TAG = "tdxn_exclude"
    CALLBACK_DAT_CONTENT_EXCLUDE_TAG = "tdxn_exclude:dat_content"
    LEGACY_PACKAGE_EXCLUDE_TAG = "tdn_exclude"
    CALLBACK_DAT_MODES = {"sibling", "package"}
    CALLBACK_DAT_OFFSETS = {
        "extParExec": (0, -200),
        "extParGroupExec": (200, -200),
        "extSeqParExec": (400, -200),
    }

    def __init__(
        self,
        myop: COMP,
        *,
        par_callback_on: bool = False,
        expose_public: bool = False,
        defer_ready: bool = True,
        enable_properties: bool = True,
        enable_parGroups: bool = True,
        enable_seq: bool = True,
        par_properties: list[str] | None = None,
        par_callbacks: list[str] | None = None,
        except_properties: list[str] | None = None,
        except_sequences: list[str] | None = None,
        except_callbacks: list[str] | None = None,
        except_pages: list[str] | None = None,
        general_callback_enable: bool = True,
        direct_extension_callbacks: bool = False,
        callback_dat_mode: str = "sibling",
        enable_stubs: bool = False,
    ) -> None:
        self.Me = myop
        self.ownerComp = myop
        self._clone_guard_blocked = False
        clone_master = is_armed_clone_of(self.ownerComp)
        if clone_master is not None:
            report_clone_guard_error(
                self.ownerComp,
                f"{getattr(self.ownerComp, 'path', self.ownerComp)} is an armed clone "
                f"of {getattr(clone_master, 'path', clone_master)}; structural par "
                "changes on its master propagate here synchronously",
                warning=True,
            )
        if callback_dat_mode not in self.CALLBACK_DAT_MODES:
            raise ValueError(f"callback_dat_mode must be one of {sorted(self.CALLBACK_DAT_MODES)!r}")
        self._par_callback_on = par_callback_on
        self._callback_dat_mode = callback_dat_mode
        self._expose_public = expose_public
        self._enable_parGroups = enable_parGroups
        self._enable_seq = enable_seq
        self._par_properties = par_properties or ["*"]
        self._par_callbacks = par_callbacks or ["*"]
        self._except_properties = except_properties or []
        self._except_sequences = except_sequences or []
        self._except_callbacks = except_callbacks or []
        self._except_pages = self.EXCEPT_PAGES_STATIC + (except_pages or [])
        self._general_callback_enable = general_callback_enable
        self._direct_extension_callbacks = direct_extension_callbacks
        self._stubs_enabled = enable_stubs
        self._properties_enabled = enable_properties
        self._callback_dispatch_cache: dict[Any, Any] = {}
        self._refresh_callback_declarations()
        self.__dict__.pop("_parameter_rosters", None)
        self.__dict__.pop("_schema_observer_text", None)
        if not hasattr(self, "_suspend_depth"):
            self._suspend_depth = 0
            self._suspended_callback_actives: list[tuple[Any, Any]] = []
        self._remove_legacy_schema_observers()
        self._store_instance_on_owner()
        if enable_properties:
            self._install_custom_par_properties()
        if par_callback_on:
            self._enable_callbacks()
        else:
            self._disable_callbacks()
        if self._suspend_depth:
            saved_ids = {id(dat) for dat, _active in self._suspended_callback_actives}
            for dat in self._callback_watchers():
                if id(dat) not in saved_ids:
                    self._suspended_callback_actives.append((dat, self._active_state(dat.par.active)))
                dat.par.active.mode = ParMode.CONSTANT
                self._set_dat_active(dat, False)
        if enable_stubs:
            self.UpdateStubs()
        if defer_ready and hasattr(self, "OnExtensionsReady"):
            run("me.OnExtensionsReady()", delayFrames=1, fromOP=self.Me)
        armed_clones = find_clones(self.ownerComp, armed_only=True)
        if armed_clones:
            names = ", ".join(getattr(c, "path", c) for c in armed_clones)
            report_clone_guard_error(
                self.ownerComp,
                f"armed clone(s) reference this master: {names}; structural "
                "par work (sequence changes, par creation, metadata writes) "
                "on this COMP will propagate into them synchronously",
                warning=True,
            )

    @property
    def IsCloneGuardBlocked(self) -> bool:
        """Compatibility status; clone relationships no longer block initialization."""
        return self._clone_guard_blocked

    def GetPage(self, name: str):
        try:
            return self.Me.customPages[name]
        except (KeyError, AttributeError):
            return self.Me.appendCustomPage(name)

    def SetCallDebug(self, enabled: bool | None) -> None:
        """Set or clear this extension instance's call-debug override."""
        set_call_debug(enabled, target=self)

    @contextmanager
    def SuspendCallbacks(self) -> Iterator[None]:
        """Temporarily deactivate this extension's generated callback DATs.

        This prevents Python callback dispatch while sequence structure changes.
        It does not protect against TouchDesigner's background renderer touching
        operators invalidated by other structural network mutations.
        """
        if self._suspend_depth == 0:
            self._suspended_selector_state = self._selector_state()
            saved: list[tuple[Any, Any]] = []
            for dat in self._callback_watchers():
                active = getattr(getattr(dat, "par", None), "active", None)
                if active is None:
                    continue
                saved.append((dat, self._active_state(active)))
                # Detach first: a val write in BIND mode changes the master.
                active.mode = ParMode.CONSTANT
                self._set_dat_active(dat, False)
            self._suspended_callback_actives = saved
        self._suspend_depth += 1
        try:
            yield
        finally:
            self._suspend_depth -= 1
            if self._suspend_depth == 0:
                saved = self._suspended_callback_actives
                self._suspended_callback_actives = []
                try:
                    self._suspend_refresh_selectors = (
                        self._suspended_selector_state != self._selector_state()
                    )
                    self.HandleCustomParsChanged()
                finally:
                    self.__dict__.pop('_suspended_selector_state', None)
                    self.__dict__.pop('_suspend_refresh_selectors', None)
                    for dat, state in saved:
                        if getattr(dat, 'valid', True):
                            self._restore_active(dat.par.active, state)

    @staticmethod
    def _active_state(par) -> tuple:
        return (par.mode, par.val, par.expr, par.bindExpr)

    @staticmethod
    def _restore_active(par, state: tuple) -> None:
        mode, value, expression, binding = state
        par.mode = ParMode.CONSTANT
        par.val = value
        if par.expr != expression:
            par.expr = expression
        if par.bindExpr != binding:
            par.bindExpr = binding
        par.mode = mode

    def _selector_state(self) -> tuple:
        """Plain schema/filter snapshot scoped to a suspension, never a cook cache."""
        return (
            tuple((p.name, p.style, getattr(p.page, 'name', None),
                   self._should_include_callback(p), bool(p.sequence))
                  for p in self.Me.customPars),
            tuple(tuple(p.name for p in group.pars()) for group in self.Me.customParGroups),
        )

    def EnableStubs(self) -> None:
        """Enable typing stub generation and regenerate stubs immediately."""
        self._stubs_enabled = True
        self.UpdateStubs()

    def DisableStubs(self) -> None:
        """Disable typing stub generation."""
        self._stubs_enabled = False

    def UpdateStubs(self) -> None:
        """Regenerate this extension's ``.pyi`` typing stub.

        Writes ``typings/custom_typings/td_tools/{ClassName}.pyi`` in the
        project folder and registers it in the tdi-extending
        ``typings/__builtins__.pyi``. The stub includes the runtime-generated
        ``evalX``/``parX`` property surface. No-op outside TouchDesigner or
        when the extension source cannot be located.
        """
        if not self._stubs_enabled:
            return
        from . import stubs

        folder = stubs.project_folder()
        if folder is None:
            return
        source = stubs.extension_source(self, self.ownerComp)
        if source is None:
            return
        class_name = self.__class__.__name__
        try:
            stub_text = stubs.stubify_source(source)
            stub_text = stubs.inject_class_attributes(
                stub_text, class_name, self._stub_property_attributes()
            )
        except SyntaxError:
            return
        stub_text = stubs._add_typing_imports(stub_text)
        stubs.place_typing(stub_text, class_name, folder)

    def _stub_property_attributes(self) -> list[tuple[str, str]]:
        """Describe generated eval/par properties as (name, type) pairs."""
        from . import stubs

        eval_prefix = "Eval" if self._expose_public else "eval"
        par_prefix = "Par" if self._expose_public else "par"
        eval_group_prefix = "EvalGroup" if self._expose_public else "evalGroup"
        par_group_prefix = "ParGroup" if self._expose_public else "parGroup"
        attributes: list[tuple[str, str]] = []
        seen_groups: set[str] = set()
        for par in getattr(self.Me, "customPars", []):
            if not self._should_include_property(par):
                continue
            eval_type = stubs.eval_type_for_style(getattr(par, "style", ""))
            attributes.append((f"{eval_prefix}{par.name}", eval_type))
            attributes.append((f"{par_prefix}{par.name}", "Par"))
            group = getattr(par, "parGroup", None)
            if self._enable_parGroups and group is not None and len(group) > 1 and group.name not in seen_groups:
                seen_groups.add(group.name)
                attributes.append((f"{eval_group_prefix}{group.name}", "list[Any]"))
                attributes.append((f"{par_group_prefix}{group.name}", "ParGroup"))
        return attributes

    def _callback_watchers(self) -> list[Any]:
        if self._callback_dat_mode == "package":
            container = self._get_callback_package()
            names = (
                self.PAR_EXEC_SUFFIX,
                self.PAR_GROUP_EXEC_SUFFIX,
                self.SEQ_EXEC_SUFFIX,
            )
        else:
            container = self._get_existing_callback_helper()
            names = (self.PAR_EXEC_SUFFIX, self.PAR_GROUP_EXEC_SUFFIX, self.SEQ_EXEC_SUFFIX)
        if container is None or not hasattr(container, "op"):
            watchers: list[Any] = []
        else:
            watchers = [dat for name in names if (dat := container.op(name)) is not None]

        helper = self._get_existing_callback_helper()
        children = getattr(helper, "children", []) if helper is not None else []
        if isinstance(children, dict):
            children = children.values()
        for dat in children:
            name = getattr(dat, "name", "")
            is_nonode_exec = name.startswith(("nonodeChop", "nonodeDat", "nonodePar")) and name.endswith("Exec")
            if (is_nonode_exec or name == "nonodeKeyboardIn") and dat not in watchers:
                watchers.append(dat)
        return watchers

    def _install_custom_par_properties(self) -> None:
        groups: set[str] = set()
        for par in self.Me.customPars:
            if not self._should_include_property(par):
                continue
            self._create_eval_property(par.name)
            self._create_par_property(par.name)
            group = par.parGroup
            if self._enable_parGroups and len(group) > 1 and group.name not in groups:
                groups.add(group.name)
                self._create_eval_group_property(group.name)
                self._create_par_group_property(group.name)

    def _remove_legacy_schema_observers(self) -> None:
        """Remove observers generated by earlier BaseEXT versions on reinit."""
        package = self._get_callback_package()
        if package is None:
            return
        for name in ("extParPropDatExec", "extParameter"):
            dat = package.op(name)
            if dat is not None:
                if hasattr(self, "_suspended_callback_actives"):
                    self._suspended_callback_actives = [
                        item for item in self._suspended_callback_actives if item[0] != dat
                    ]
                self._set_dat_active(dat, False)
                dat.destroy()

    def _prime_exec_dat(self, dat) -> None:
        """Cook a new Parameter Execute DAT once so it starts watching pulses.

        TD drops pulses fired before the DAT's first cook; value changes cook it
        themselves, pulses do not (task 0046). While TD is still constructing
        the extension, that cook reads the owner's unfinished extension. TD then
        reports a cook dependency loop and the DAT delivers nothing, so the cook
        waits one frame (task 0066).
        """
        if getattr(self.ownerComp, "extensionsReady", True):
            self._cook_exec_dat(dat)
        else:
            run("args[0](args[1])", self._cook_exec_dat, dat, delayFrames=1)

    @staticmethod
    def _cook_exec_dat(dat) -> None:
        cook = getattr(dat, "cook", None)
        if cook is None or not getattr(dat, "valid", True):
            return
        try:
            cook(force=True)
        except TypeError:
            cook()

    @staticmethod
    def _set_par_expr(dat, name: str, expression: str) -> None:
        par = getattr(dat.par, name)
        # TD may keep an identical expression cached after Python list edits.
        par.mode = ParMode.CONSTANT
        par.expr = expression
        par.mode = ParMode.EXPRESSION

    def _create_eval_property(self, par_name: str) -> None:
        prop_name = f"{'Eval' if self._expose_public else 'eval'}{par_name}"

        def getter(instance: "BaseEXT") -> Any:
            return getattr(instance.Me.par, par_name).eval()

        def setter(instance: "BaseEXT", value: Any) -> None:
            getattr(instance.Me.par, par_name).val = value

        setattr(self.__class__, prop_name, property(getter, setter))

    def _create_par_property(self, par_name: str) -> None:
        prop_name = f"{'Par' if self._expose_public else 'par'}{par_name}"

        def getter(instance: "BaseEXT") -> Par:
            return getattr(instance.Me.par, par_name)

        def setter(instance: "BaseEXT", value: Any) -> None:
            par = getattr(instance.Me.par, par_name)
            if _can_set_par_value(par):
                par.val = value

        setattr(self.__class__, prop_name, property(getter, setter))

    def _create_eval_group_property(self, group_name: str) -> None:
        prop_name = f"{'EvalGroup' if self._expose_public else 'evalGroup'}{group_name}"

        def getter(instance: "BaseEXT") -> list[Any]:
            return getattr(instance.Me.parGroup, group_name).eval()

        def setter(instance: "BaseEXT", values: list[Any]) -> None:
            group = getattr(instance.Me.parGroup, group_name)
            for par, value in zip(group, values):
                par.val = value

        setattr(self.__class__, prop_name, property(getter, setter))

    def _create_par_group_property(self, group_name: str) -> None:
        prop_name = f"{'ParGroup' if self._expose_public else 'parGroup'}{group_name}"

        def getter(instance: "BaseEXT"):
            return getattr(instance.Me.parGroup, group_name)

        def setter(instance: "BaseEXT", values: list[Any]) -> None:
            group = getattr(instance.Me.parGroup, group_name)
            for par, value in zip(group, values):
                if _can_set_par_value(par):
                    par.val = value

        setattr(self.__class__, prop_name, property(getter, setter))

    def dispatch_par_value_change(self, par: Par, prev: Any = None) -> None:
        if _is_retired_par(par) or not self._should_include_callback(par):
            return
        match = self.sequence_pattern.match(par.name) if getattr(par, "sequence", None) else None
        if match:
            seq_name, seq_index, par_name = match.groups()
            if not self._enable_seq or seq_name in self._except_sequences:
                return
            method = self._get_sequence_parameter_callback(seq_name, par_name)
            if method:
                idx = int(seq_index)
                val = par.eval()
                self._call_by_arity(
                    method,
                    {
                        1: (idx,),
                        2: (idx, val),
                        3: (par, idx, val),
                        4: (par, idx, val, prev),
                    },
                )
            return

        method = getattr(self, f"{'OnPar' if self._expose_public else 'onPar'}{par.name}", None)
        if method:
            val = par.eval()
            self._call_by_arity(method, {1: (val,), 2: (par, val), 3: (par, val, prev)})
            return

        method = getattr(self, f"{'OnValueChange' if self._expose_public else 'onValueChange'}", None)
        if method and self._general_callback_enable:
            self._call_by_arity(method, {1: (par,), 2: (par, par.eval()), 3: (par, par.eval(), prev)})

    def dispatch_par_pulse(self, par: Par) -> None:
        if _is_retired_par(par) or not self._should_include_callback(par):
            return
        match = self.sequence_pattern.match(par.name) if getattr(par, "sequence", None) else None
        if match:
            seq_name, seq_index, par_name = match.groups()
            if not self._enable_seq or seq_name in self._except_sequences:
                return
            method = self._get_sequence_parameter_callback(seq_name, par_name)
            if method:
                idx = int(seq_index)
                self._call_by_arity(method, {1: (idx,), 2: (idx, par)})
            return

        method = getattr(self, f"{'OnPar' if self._expose_public else 'onPar'}{par.name}", None)
        if method:
            self._call_by_arity(method, {0: (), 1: (par,)})
            return

        method = getattr(self, f"{'OnPulse' if self._expose_public else 'onPulse'}", None)
        if method and self._general_callback_enable:
            self._call_by_arity(method, {0: (), 1: (par,)})

    def dispatch_par_values_changed(self, changes: list[tuple[Par, Any]]) -> None:
        # One snapshot: a handler may mutate the list TD handed us or retire a
        # later entry, and both passes must see the same entries. Each pass
        # re-checks validity per entry at the point of use.
        changes = tuple(changes)
        for par, prev in changes:
            self.dispatch_par_value_change(par, prev)
        self.dispatch_par_group_values_changed(changes)

    def dispatch_seq_values_changed(self, changes: list[tuple[Par, Any]]) -> None:
        called: set[str] = set()
        for par, _prev in tuple(changes):
            if _is_retired_par(par) or not self._should_include_callback(par):
                continue
            match = self.sequence_pattern.match(par.name) if getattr(par, "sequence", None) else None
            if not match:
                continue
            seq_name, seq_index, _par_name = match.groups()
            if not self._enable_seq or seq_name in self._except_sequences:
                continue
            key = f"{seq_name}{seq_index}"
            if key in called:
                continue
            called.add(key)
            method = getattr(self, f"{'OnSeq' if self._expose_public else 'onSeq'}{seq_name}N", None)
            if method:
                self._call_by_arity(method, {1: (int(seq_index),)})

    def dispatch_par_group_values_changed(self, changes: list[tuple[Par, Any]]) -> None:
        called: set[str] = set()
        for par, _prev in tuple(changes):
            if _is_retired_par(par) or not self._should_include_callback(par):
                continue
            group = getattr(par, "parGroup", None)
            if group is None or len(group) <= 1 or group.name in called:
                continue
            called.add(group.name)
            method = getattr(self, f"{'OnParGroup' if self._expose_public else 'onParGroup'}{group.name}", None)
            if method:
                self._call_by_arity(method, {1: (group.eval(),), 2: (group, group.eval())})

    def HandleParValueChange(self, par: Par, prev: Any = None) -> None:
        """Forward a TD Parameter Execute DAT value-change callback."""
        self.dispatch_par_value_change(par, prev)

    def HandleParValuesChanged(self, changes: list[tuple[Par, Any]]) -> None:
        """Forward a TD Parameter Execute DAT values-changed callback."""
        self.dispatch_par_values_changed(changes)

    def HandleParGroupValuesChanged(self, changes: list[tuple[Par, Any]]) -> None:
        """Forward a TD Parameter Execute DAT group values-changed callback."""
        self.dispatch_par_group_values_changed(changes)

    def HandleSeqValuesChanged(self, changes: list[tuple[Par, Any]]) -> None:
        """Forward a TD Parameter Execute DAT sequence values-changed callback."""
        self.dispatch_seq_values_changed(changes)

    def HandleParPulse(self, par: Par) -> None:
        """Forward a TD Parameter Execute DAT pulse callback."""
        self.dispatch_par_pulse(par)

    def HandleCustomParsChanged(self) -> None:
        """Explicitly refresh properties and selectors after parameter/filter edits.

        There is no schema watcher. New properties require this call, reinit, or
        the outer exit of SuspendCallbacks. Callback filters are also checked
        during dispatch; this call invalidates the native selector expressions.
        """
        if self._suspend_depth:
            return
        self._callback_dispatch_cache.clear()
        self._refresh_callback_declarations()
        if self._properties_enabled:
            self._install_custom_par_properties()
        if not getattr(self, '_suspend_refresh_selectors', True):
            return
        if self._callback_dat_mode == "package":
            package = self._get_callback_package()
            if package is not None:
                for name, expression in self._package_selection_expressions():
                    dat = package.op(name)
                    if dat is not None:
                        self._set_par_expr(dat, "pars", expression)
                        self._prime_exec_dat(dat)
            return
        helper = self._get_existing_callback_helper()
        if helper is not None and hasattr(helper, "op"):
            for suffix, expression in self._sibling_selection_expressions():
                dat = helper.op(self._dat_name(suffix))
                if dat is not None:
                    self._set_par_expr(dat, "pars", expression)
                    self._prime_exec_dat(dat)

    def _store_instance_on_owner(self) -> None:
        if hasattr(self.ownerComp, "store"):
            self.ownerComp.store(self.STORAGE_KEY, self)
        if hasattr(self.ownerComp, "storeStartupValue"):
            self.ownerComp.storeStartupValue(self.STORAGE_KEY, None)

    def _should_include_property(self, par: Par) -> bool:
        page = getattr(par, "page", None)
        page_name = getattr(page, "name", "")
        if not _matches_any(self._par_properties, par.name):
            return False
        if _matches_any(self._except_pages, page_name):
            return False
        if _matches_any(self._except_properties, par.name):
            return False
        sequence_match = self.sequence_pattern.match(par.name)
        if sequence_match and (not self._enable_seq or sequence_match.group(1) in self._except_sequences):
            return False
        return True

    def _should_include_callback(self, par: Par) -> bool:
        page = getattr(par, "page", None)
        page_name = getattr(page, "name", "")
        if not _matches_any(self._par_callbacks, par.name):
            return False
        if _matches_any(self._except_pages, page_name):
            return False
        if _matches_any(self._except_callbacks, par.name):
            return False
        return True

    def _get_sequence_parameter_callback(self, seq_name: str, par_name: str):
        prefix = "OnSeq" if self._expose_public else "onSeq"
        candidates = [par_name]
        seq_prefix = seq_name.lower()
        if par_name.lower().startswith(seq_prefix):
            stripped = par_name[len(seq_name) :]
            if stripped:
                candidates.append(stripped)
        for candidate in candidates:
            exact = getattr(self, f"{prefix}{seq_name}N{candidate}", None)
            if exact is not None:
                return exact
            capitalized = getattr(self, f"{prefix}{seq_name}N{candidate.capitalize()}", None)
            if capitalized is not None:
                return capitalized
        return None

    def _dat_name(self, suffix: str) -> str:
        return suffix

    def _helper_name(self) -> str:
        return f"{self.ownerComp.name}_{self.CALLBACK_HELPER_SUFFIX}"

    def _package_name(self) -> str:
        return self.PACKAGE_NAME

    def _get_parent(self):
        """Return ownerComp's parent container for generated helper placement."""
        if hasattr(self.ownerComp, "parent"):
            p = self.ownerComp.parent()
            if p is not None:
                return p
        return self.ownerComp

    def _enable_callbacks(self) -> None:
        if self._callback_dat_mode == "package":
            self._enable_package_callbacks()
            return
        self._enable_sibling_callbacks()

    def _enable_sibling_callbacks(self) -> None:
        par_exec = self._ensure_parameter_execute_dat(self.PAR_EXEC_SUFFIX, self._par_exec_code())
        self._position_callback_dat(par_exec, self.PAR_EXEC_SUFFIX)
        if not self._direct_extension_callbacks:
            self._dock_dat(par_exec)
        self._configure_parameter_execute(
            par_exec,
            active=True,
            valuechange=True,
            pulse=True,
            valueschanged=False,
        )
        self._set_par_expr(par_exec, "pars", self._sibling_par_exec_pars_expr())
        self._prime_exec_dat(par_exec)
        if self._direct_extension_callbacks:
            self._disable_group_and_seq_callbacks()
            return
        if self._enable_parGroups:
            group_exec = self._ensure_parameter_execute_dat(self.PAR_GROUP_EXEC_SUFFIX, self._par_group_exec_code())
            self._position_callback_dat(group_exec, self.PAR_GROUP_EXEC_SUFFIX)
            self._dock_dat(group_exec)
            self._configure_parameter_execute(
                group_exec,
                active=True,
                valuechange=False,
                pulse=False,
                valueschanged=True,
            )
            self._set_par_expr(group_exec, "pars", self._sibling_par_group_exec_pars_expr())
            self._prime_exec_dat(group_exec)
        else:
            helper = self._get_existing_callback_helper()
            self._set_dat_active(helper.op(self._dat_name(self.PAR_GROUP_EXEC_SUFFIX)), False)
        if self._enable_seq:
            seq_exec = self._ensure_parameter_execute_dat(self.SEQ_EXEC_SUFFIX, self._seq_exec_code())
            self._position_callback_dat(seq_exec, self.SEQ_EXEC_SUFFIX)
            self._dock_dat(seq_exec)
            self._configure_parameter_execute(
                seq_exec,
                active=True,
                valuechange=False,
                pulse=False,
                valueschanged=True,
            )
            self._set_par_expr(seq_exec, "pars", self._sibling_seq_exec_pars_expr())
            self._prime_exec_dat(seq_exec)
        else:
            helper = self._get_existing_callback_helper()
            self._set_dat_active(helper.op(self._dat_name(self.SEQ_EXEC_SUFFIX)), False)

    def _dock_dat(self, dat) -> None:
        if hasattr(dat, "dock"):
            dat.dock = self._ensure_callback_module()

    def _disable_callbacks(self) -> None:
        if self._callback_dat_mode == "package":
            package = self._get_callback_package()
            self._disable_package_callbacks(package)
            return
        parent = self._get_parent()
        helper = self._get_existing_callback_helper()
        old_sibling_helper = parent.op(self._helper_name()) if hasattr(parent, "op") else None
        self._set_dat_active(helper.op(self._dat_name(self.PAR_EXEC_SUFFIX)) if helper is not None else None, False)
        self._set_dat_active(helper.op(self._dat_name(self.PAR_GROUP_EXEC_SUFFIX)) if helper is not None else None, False)
        self._set_dat_active(helper.op(self._dat_name(self.SEQ_EXEC_SUFFIX)) if helper is not None else None, False)
        self._set_dat_active(old_sibling_helper.op(self._dat_name(self.PAR_EXEC_SUFFIX)) if old_sibling_helper is not None else None, False)
        self._set_dat_active(
            old_sibling_helper.op(self._dat_name(self.PAR_GROUP_EXEC_SUFFIX)) if old_sibling_helper is not None else None,
            False,
        )
        self._set_dat_active(old_sibling_helper.op(self._dat_name(self.SEQ_EXEC_SUFFIX)) if old_sibling_helper is not None else None, False)
        self._set_dat_active(parent.op(f"{self.ownerComp.name}_{self.PAR_EXEC_SUFFIX}") if hasattr(parent, "op") else None, False)
        self._set_dat_active(parent.op(f"{self.ownerComp.name}_{self.PAR_GROUP_EXEC_SUFFIX}") if hasattr(parent, "op") else None, False)
        self._set_dat_active(parent.op(f"{self.ownerComp.name}_{self.SEQ_EXEC_SUFFIX}") if hasattr(parent, "op") else None, False)

    def _disable_group_and_seq_callbacks(self) -> None:
        helper = self._get_existing_callback_helper()
        self._set_dat_active(helper.op(self._dat_name(self.PAR_GROUP_EXEC_SUFFIX)) if helper is not None else None, False)
        self._set_dat_active(helper.op(self._dat_name(self.SEQ_EXEC_SUFFIX)) if helper is not None else None, False)

    def _ensure_parameter_execute_dat(self, suffix: str, code: str):
        name = self._dat_name(suffix)
        helper = self._ensure_callback_helper()
        dat = helper.op(name) if hasattr(helper, "op") else None
        if dat is None:
            dat = self._create_dat(helper, "parameterexecuteDAT", name)
        self._set_dat_text(dat, code)
        return dat

    def _ensure_callback_helper(self):
        parent = self._get_parent()
        helper = parent.op(self._helper_name()) if hasattr(parent, "op") else None
        if helper is None:
            helper = self._create_dat(parent, "baseCOMP", self._helper_name())
        if hasattr(helper, "dock"):
            helper.dock = self.ownerComp
        if hasattr(helper, "showDocked"):
            # Generated infrastructure: keep it inside the owner's dock, not on the canvas.
            helper.showDocked = False
        if hasattr(helper, "nodeX"):
            helper.nodeX = getattr(self.ownerComp, "nodeX", 0) or 0
        if hasattr(helper, "nodeY"):
            helper.nodeY = (getattr(self.ownerComp, "nodeY", 0) or 0) - 200
        self._add_tag(helper, self.CALLBACK_EXCLUDE_TAG)
        self._remove_tag(helper, self.CALLBACK_TOX_TAG)
        self._remove_tag(helper, self.LEGACY_PACKAGE_EXCLUDE_TAG)
        return helper

    def _ensure_callback_module(self):
        helper = self._ensure_callback_helper()
        module = helper.op(self.CALLBACK_MODULE_NAME) if hasattr(helper, "op") else None
        if module is None:
            module = self._create_dat(helper, "textDAT", self.CALLBACK_MODULE_NAME)
        if hasattr(module, "dock"):
            module.dock = helper
        if hasattr(module, "nodeX"):
            module.nodeX = 0
        if hasattr(module, "nodeY"):
            module.nodeY = 0
        self._set_dat_text(module, self._callback_module_code())
        return module

    def _get_existing_callback_helper(self):
        parent = self._get_parent()
        return parent.op(self._helper_name()) if hasattr(parent, "op") else None

    def _create_dat(self, parent, op_type_name: str, name: str):
        return self._create_child(parent, op_type_name, name)

    @staticmethod
    def _create_child(parent, op_type_name: str, name: str):
        op_type = globals().get(op_type_name, op_type_name)
        try:
            return parent.create(op_type, name)
        except TypeError:
            return parent.create(op_type_name, name)

    def _configure_parameter_execute(
        self,
        dat,
        *,
        active: bool,
        valuechange: bool,
        pulse: bool,
        valueschanged: bool,
        pars: str | None = None,
    ) -> None:
        self._set_par(dat, "active", active)
        self._set_par(dat, "op", self.ownerComp)
        self._set_par(dat, "ops", self.ownerComp)
        if pars is not None:
            self._set_par(dat, "pars", pars)
        self._set_par(dat, "custom", True)
        self._set_par(dat, "builtin", False)
        self._set_par(dat, "valuechange", valuechange)
        self._set_par(dat, "onpulse", pulse)
        self._set_par(dat, "pulse", pulse)
        self._set_par(dat, "valueschanged", valueschanged)

    @staticmethod
    def _set_dat_active(dat, active: bool) -> None:
        if dat is not None:
            BaseEXT._set_par(dat, "active", active)

    @staticmethod
    def _set_par(op, par_name: str, value: Any) -> None:
        par = getattr(getattr(op, "par", None), par_name, None)
        if par is not None:
            par.val = value

    @staticmethod
    def _set_dat_text(dat, code: str) -> None:
        if hasattr(dat, "text") and dat.text != code:
            dat.text = code
        BaseEXT._add_tag(dat, BaseEXT.CALLBACK_DAT_CONTENT_EXCLUDE_TAG)

    def _position_callback_dat(self, dat, suffix: str) -> None:
        dx, dy = self.CALLBACK_DAT_OFFSETS[suffix]
        if hasattr(dat, "nodeX"):
            dat.nodeX = dx
        if hasattr(dat, "nodeY"):
            dat.nodeY = dy

    def _get_callback_package(self):
        return self.ownerComp.op(self._package_name()) if hasattr(self.ownerComp, "op") else None

    def _ensure_callback_package(self):
        package = self._get_callback_package()
        if package is None:
            package = self._create_child(self.ownerComp, "baseCOMP", self._package_name())
        if hasattr(package, "dock"):
            package.dock = None
        self._add_tag(package, self.CALLBACK_EXCLUDE_TAG)
        self._remove_tag(package, self.CALLBACK_TOX_TAG)
        self._remove_tag(package, self.LEGACY_PACKAGE_EXCLUDE_TAG)
        return package

    def _enable_package_callbacks(self) -> None:
        package = self._ensure_callback_package()
        module = self._ensure_package_text_dat(package, self.PACKAGE_MODULE_NAME, self._package_module_code())
        self._position_package(package)

        par_exec = self._ensure_package_parameter_execute_dat(package, self.PAR_EXEC_SUFFIX, self._package_par_exec_code())
        self._dock_to(par_exec, module)
        self._configure_parameter_execute(par_exec, active=True, valuechange=True, pulse=True, valueschanged=False)
        self._set_par_expr(par_exec, "pars", self._package_par_exec_pars_expr())
        self._prime_exec_dat(par_exec)

        if self._enable_parGroups:
            group_exec = self._ensure_package_parameter_execute_dat(
                package, self.PAR_GROUP_EXEC_SUFFIX, self._package_par_group_exec_code()
            )
            self._dock_to(group_exec, module)
            self._configure_parameter_execute(group_exec, active=True, valuechange=False, pulse=False, valueschanged=True)
            self._set_par_expr(group_exec, "pars", self._package_par_group_exec_pars_expr())
            self._prime_exec_dat(group_exec)
        else:
            self._set_dat_active(package.op(self.PAR_GROUP_EXEC_SUFFIX) if hasattr(package, "op") else None, False)

        if self._enable_seq:
            seq_exec = self._ensure_package_parameter_execute_dat(package, self.SEQ_EXEC_SUFFIX, self._package_seq_exec_code())
            self._dock_to(seq_exec, module)
            self._configure_parameter_execute(seq_exec, active=True, valuechange=False, pulse=False, valueschanged=True)
            self._set_par_expr(seq_exec, "pars", self._package_seq_exec_pars_expr())
            self._prime_exec_dat(seq_exec)
        else:
            self._set_dat_active(package.op(self.SEQ_EXEC_SUFFIX) if hasattr(package, "op") else None, False)

    def _disable_package_callbacks(self, package) -> None:
        if package is None or not hasattr(package, "op"):
            return
        for name in (
            self.PAR_EXEC_SUFFIX,
            self.PAR_GROUP_EXEC_SUFFIX,
            self.SEQ_EXEC_SUFFIX,
        ):
            self._set_dat_active(package.op(name), False)

    def _ensure_package_text_dat(self, package, name: str, code: str):
        dat = package.op(name) if hasattr(package, "op") else None
        if dat is None:
            dat = self._create_child(package, "textDAT", name)
        self._set_dat_text(dat, code)
        return dat

    def _ensure_package_parameter_execute_dat(self, package, suffix: str, code: str):
        dat = package.op(suffix) if hasattr(package, "op") else None
        if dat is None:
            dat = self._create_child(package, "parameterexecuteDAT", suffix)
        self._set_dat_text(dat, code)
        return dat

    @staticmethod
    def _dock_to(op, target) -> None:
        if hasattr(op, "dock"):
            op.dock = target

    @staticmethod
    def _add_tag(op, tag: str) -> None:
        tags = getattr(op, "tags", None)
        if tags is None or tag in tags:
            return
        try:
            tags.append(tag)
        except AttributeError:
            try:
                tags.add(tag)
            except AttributeError:
                pass

    @staticmethod
    def _remove_tag(op, tag: str) -> None:
        tags = getattr(op, "tags", None)
        if tags is None or tag not in tags:
            return
        try:
            tags.remove(tag)
        except (AttributeError, KeyError, ValueError):
            pass

    def _position_package(self, package) -> None:
        if hasattr(package, "nodeX"):
            package.nodeX = 0
        if hasattr(package, "nodeY"):
            package.nodeY = -200

    # Sibling/direct selectors resolve the extension through owner storage, so
    # they do not depend on a module dock (direct mode has none).
    _SIBLING_EXT_LOOKUP = "me.par.op.eval().fetch('td_tools_base_ext', None, search=False)"

    @classmethod
    def _sibling_par_exec_pars_expr(cls) -> str:
        return ("tdu.tryExcept(lambda: ' '.join(_par.name for _par in me.par.op.eval().customPars "
                f"if {cls._SIBLING_EXT_LOOKUP}._should_include_callback(_par)), '')")

    @classmethod
    def _sibling_par_group_exec_pars_expr(cls) -> str:
        return ("tdu.tryExcept(lambda: ' '.join(_par.name "
                "for _group in me.par.op.eval().customParGroups if len(_group) > 1 "
                "for _par in _group.pars() "
                f"if {cls._SIBLING_EXT_LOOKUP}._should_include_callback(_par)), '')")

    @classmethod
    def _sibling_seq_exec_pars_expr(cls) -> str:
        return ("tdu.tryExcept(lambda: ' '.join(_par.name for _par in me.par.op.eval().customPars "
                f"if {cls._SIBLING_EXT_LOOKUP}.sequence_pattern.match(_par.name)), '')")

    def _sibling_selection_expressions(self) -> tuple[tuple[str, str], ...]:
        return (
            (self.PAR_EXEC_SUFFIX, self._sibling_par_exec_pars_expr()),
            (self.PAR_GROUP_EXEC_SUFFIX, self._sibling_par_group_exec_pars_expr()),
            (self.SEQ_EXEC_SUFFIX, self._sibling_seq_exec_pars_expr()),
        )

    def _par_exec_code(self) -> str:
        if self._direct_extension_callbacks:
            return self._direct_extension_par_exec_code()
        return self.__class__._base_ext_par_exec_code()

    @classmethod
    def _base_ext_par_exec_code(cls) -> str:
        return f'''# Generated by td_tools BaseEXT.

def onValueChange(par, prev):
    package = mod(me.dock.name)
    package.HandleParValueChange(me, par, prev)
    return

def onPulse(par):
    package = mod(me.dock.name)
    package.HandleParPulse(me, par)
    return
'''

    @staticmethod
    def _direct_extension_par_exec_code() -> str:
        return '''# Generated by td_tools BaseEXT direct extension callbacks.

def onValueChange(par, val, prev):
    comp = op(me.par.op)
    if hasattr(comp, par.name):
        getattr(comp, par.name)()
    return

def onPulse(par):
    comp = op(me.par.op)
    if hasattr(comp, par.name):
        getattr(comp, par.name)()
    return

def onExpressionChange(par, val, prev):
    comp = op(me.par.op)
    if hasattr(comp, par.name):
        getattr(comp, par.name)(par, val, prev)
    return

def onExportChange(par, val, prev):
    comp = op(me.par.op)
    if hasattr(comp, par.name):
        getattr(comp, par.name)(par, val, prev)
    return

def onEnableChange(par, val, prev):
    return
'''

    @classmethod
    def _par_group_exec_code(cls) -> str:
        return f'''# Generated by td_tools BaseEXT.

def onValueChange(par, prev):
    return

def onValuesChanged(changes):
    package = mod(me.dock.name)
    package.HandleParValuesChanged(me, changes)
    return

def onPulse(par):
    return
'''

    @classmethod
    def _seq_exec_code(cls) -> str:
        return f'''# Generated by td_tools BaseEXT.

def onValueChange(par, prev):
    return

def onValuesChanged(changes):
    package = mod(me.dock.name)
    package.HandleSeqValuesChanged(me, changes)
    return

def onPulse(par):
    return
'''

    @classmethod
    def _callback_module_code(cls) -> str:
        return f'''# Generated by td_tools BaseEXT.

def _base_ext(exec_dat):
    owner = exec_dat.par.op.eval()
    if owner is None:
        return None
    return owner.fetch("{cls.STORAGE_KEY}", search=False)

def HandleParValueChange(exec_dat, par, prev):
    ext = _base_ext(exec_dat)
    if ext is not None:
        ext.HandleParValueChange(par, prev)
    return

def HandleParValuesChanged(exec_dat, changes):
    ext = _base_ext(exec_dat)
    if ext is not None:
        ext.HandleParValuesChanged(changes)
    return

def HandleSeqValuesChanged(exec_dat, changes):
    ext = _base_ext(exec_dat)
    if ext is not None:
        ext.HandleSeqValuesChanged(changes)
    return

def HandleParPulse(exec_dat, par):
    ext = _base_ext(exec_dat)
    if ext is not None:
        ext.HandleParPulse(par)
    return
'''

    @classmethod
    def _package_module_code(cls) -> str:
        return f'''# Generated by td_tools BaseEXT.

class BaseEXTCallbacks:
    @staticmethod
    def _base_ext(owner_comp):
        return owner_comp.fetch("{cls.STORAGE_KEY}", None, search=False)

    @classmethod
    def OnValueChange(cls, owner_comp, par, prev):
        ext = cls._base_ext(owner_comp)
        if ext is not None:
            ext.HandleParValueChange(par, prev)

    @classmethod
    def OnPulse(cls, owner_comp, par):
        ext = cls._base_ext(owner_comp)
        if ext is not None:
            ext.HandleParPulse(par)

    @classmethod
    def OnValuesChanged(cls, owner_comp, changes):
        ext = cls._base_ext(owner_comp)
        if ext is not None:
            ext.HandleParGroupValuesChanged(changes)

    @classmethod
    def OnSeqValuesChanged(cls, owner_comp, changes):
        ext = cls._base_ext(owner_comp)
        if ext is not None:
            ext.HandleSeqValuesChanged(changes)

'''

    @staticmethod
    def _package_par_exec_code() -> str:
        return '''# Generated by td_tools BaseEXT.

def onValueChange(par, prev):
    package = mod(me.dock.name)
    package.BaseEXTCallbacks.OnValueChange(me.par.op.eval(), par, prev)
    return

def onPulse(par):
    package = mod(me.dock.name)
    package.BaseEXTCallbacks.OnPulse(me.par.op.eval(), par)
    return
'''

    @staticmethod
    def _package_par_group_exec_code() -> str:
        return '''# Generated by td_tools BaseEXT.

def onValueChange(par, prev):
    return

def onValuesChanged(changes):
    package = mod(me.dock.name)
    package.BaseEXTCallbacks.OnValuesChanged(me.par.op.eval(), changes)
    return

def onPulse(par):
    return
'''

    @staticmethod
    def _package_seq_exec_code() -> str:
        return '''# Generated by td_tools BaseEXT.

def onValueChange(par, prev):
    return

def onValuesChanged(changes):
    package = mod(me.dock.name)
    package.BaseEXTCallbacks.OnSeqValuesChanged(me.par.op.eval(), changes)
    return

def onPulse(par):
    return
'''

    def _package_selection_expressions(self) -> tuple[tuple[str, str], ...]:
        return (
            (self.PAR_EXEC_SUFFIX, self._package_par_exec_pars_expr()),
            (self.PAR_GROUP_EXEC_SUFFIX, self._package_par_group_exec_pars_expr()),
            (self.SEQ_EXEC_SUFFIX, self._package_seq_exec_pars_expr()),
        )

    @staticmethod
    def _package_par_exec_pars_expr() -> str:
        return ("tdu.tryExcept(lambda: ' '.join(_par.name for _par in me.par.op.eval().customPars "
                "if mod(me.dock.name).BaseEXTCallbacks._base_ext(me.par.op.eval())"
                "._should_include_callback(_par)), '')")

    @staticmethod
    def _package_par_group_exec_pars_expr() -> str:
        return ("tdu.tryExcept(lambda: ' '.join(_par.name "
                "for _group in me.par.op.eval().customParGroups if len(_group) > 1 "
                "for _par in _group.pars() "
                "if mod(me.dock.name).BaseEXTCallbacks._base_ext(me.par.op.eval())"
                "._should_include_callback(_par)), '')")

    @staticmethod
    def _package_seq_exec_pars_expr() -> str:
        return ("tdu.tryExcept(lambda: ' '.join(_par.name for _par in me.par.op.eval().customPars "
                "if mod(me.dock.name).BaseEXTCallbacks._base_ext(me.par.op.eval())"
                ".sequence_pattern.match(_par.name)), '')")

    def _call_by_arity(self, method: Callable[..., Any], variants: dict[int, tuple[Any, ...]]) -> Any:
        """Resolve signatures once; do not retry a handler that raises TypeError."""
        target = getattr(method, '__func__', method)
        receiver = getattr(method, '__self__', None)
        key = (id(target), id(receiver), tuple(variants))
        cached = self._callback_dispatch_cache.get(key)
        if cached is None or cached[0] is not target or cached[1] is not receiver:
            try:
                signature = inspect.signature(method)
            except (ValueError, TypeError) as exc:
                raise TypeError(f'Unsupported callback signature for {method!r}') from exc
            positional = [p for p in signature.parameters.values() if p.kind in
                          (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
            variadic = any(p.kind == p.VAR_POSITIONAL for p in signature.parameters.values())
            candidates = sorted(variants, reverse=True)
            if not variadic:
                candidates = [n for n in candidates if n <= len(positional)]
            count = None
            for n in candidates:
                try:
                    signature.bind(*variants[n])
                except TypeError:
                    continue
                count = n
                break
            if count is None:
                name = getattr(method, '__qualname__', type(method).__name__)
                raise TypeError(f'Unsupported callback signature {name}{signature}; '
                                f'available positional payload lengths: {tuple(variants)}')
            if len(self._callback_dispatch_cache) >= 512:
                self._callback_dispatch_cache.clear()
            self._callback_dispatch_cache[key] = (target, receiver, count)
        else:
            count = cached[2]
        return method(*variants[count])

    def _refresh_callback_declarations(self) -> None:
        """Rebuild instance aliases; conventional methods always win."""
        from .callbacks import _MARKERS
        previous = self.__dict__.pop('_harvested_callback_aliases', {})
        for name, method in previous.items():
            if self.__dict__.get(name) is method:
                del self.__dict__[name]
        aliases: dict[str, Any] = {}
        issues: list[str] = []
        names: set[str] = set()
        marked: list[tuple[str, Any]] = []
        for cls in type(self).__mro__:
            for name, descriptor in vars(cls).items():
                if name in names:
                    continue
                names.add(name)
                func = descriptor.__func__ if isinstance(descriptor, (staticmethod, classmethod)) else descriptor
                if getattr(func, _MARKERS, ()):
                    marked.append((name, func))
        if not marked:
            self._harvested_callback_aliases = {}
            self._callback_declaration_issues = ()
            return
        pars = {p.name: p for p in self.ownerComp.customPars}
        groups = {g.name: g for g in self.ownerComp.customParGroups}
        sequences = {getattr(p.sequence, 'name', '') for p in pars.values()
                     if getattr(p, 'sequence', None) is not None}
        prefix = 'On' if self._expose_public else 'on'
        declarations: dict[str, list[Any]] = {}
        conventional_members: dict[str, Any] = {}
        # Static inspection honors overrides without evaluating properties.
        for name, func in marked:
            for kind, target in getattr(func, _MARKERS, ()):
                valid = True
                if kind == 'parameter':
                    alias = prefix + 'Par' + target
                    valid = target in pars
                elif kind == 'group':
                    alias = prefix + 'ParGroup' + target
                    valid = target in groups and len(groups[target]) > 1
                elif kind == 'member':
                    sequence, member = target
                    alias = prefix + 'Seq' + sequence + 'N' + member.lower()
                    conventional_members[alias] = self._get_sequence_parameter_callback(sequence, member.lower())
                    valid = any(getattr(p, 'sequence', None) is not None and
                                (m := self.sequence_pattern.match(p.name)) and
                                m.group(1) == sequence and m.group(3).lower() == member.lower()
                                for p in pars.values())
                elif kind == 'block':
                    alias = prefix + 'Seq' + target + 'N'
                    valid = target in sequences
                else:
                    alias = prefix + ('ValueChange' if kind == 'value' else 'Pulse')
                if not valid:
                    issues.append(f'Missing callback target {target!r} for {name}')
                    continue
                method = getattr(self, name)
                declarations.setdefault(alias, []).append(method)
        for alias, methods in declarations.items():
            if len(methods) > 1:
                issues.append(f'Duplicate callback declarations for {alias}')
            conventional = conventional_members.get(alias) or getattr(self, alias, None)
            if conventional is not None:
                if conventional != methods[0]:
                    issues.append(f'Callback collision for {alias}; conventional method wins')
                continue
            if len(methods) > 1:
                continue
            aliases[alias] = methods[0]
            setattr(self, alias, methods[0])
        self._harvested_callback_aliases = aliases
        self._callback_declaration_issues = tuple(issues)
        for issue in issues:
            warning = getattr(self.ownerComp, 'addScriptWarning', None)
            if warning is not None:
                warning(issue)


def _is_retired_par(par: Par) -> bool:
    """True for a Par TouchDesigner has deleted (``Par.valid`` is False).

    A callback can still be handed a Par whose sequence block or owner was
    removed, for example from a ``changes`` list queued before the structure
    changed. Reading any other native attribute of it raises ``tdError``, so
    callback entry points must call this first. A validity check that itself
    raises ``tdError`` also means retired; any other exception propagates. An
    object with no ``valid`` attribute (test doubles) counts as live.
    """
    try:
        return not getattr(par, "valid", True)
    except Exception as exc:
        if type(exc).__name__ == "tdError":
            return True
        raise


def _can_set_par_value(par: Par) -> bool:
    mode = getattr(par, "mode", None)
    if mode is None:
        return True
    mode_name = getattr(mode, "name", None) or getattr(mode, "value", None) or str(mode)
    return str(mode_name).split(".")[-1] in {"BIND", "CONSTANT"}


def _matches_any(patterns: list[str], value: str) -> bool:
    return any(fnmatch(value, pattern) for pattern in patterns)
