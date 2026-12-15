"""Instance-scoped CHOP, DAT, parameter, and keyboard callback helpers.

``NoNodeMixin`` adapts the NoNode concept and event vocabulary from FunctionStore
tools while replacing its class-global state and docked package topology:
https://github.com/function-store/FunctionStore_tools
"""

from __future__ import annotations

import re
from enum import Enum, auto
from fnmatch import fnmatch
from typing import Any, Callable

from .call_debug import trace_public_class

try:
    from td import CHOP, COMP, DAT, OP, Par  # type: ignore
except (ImportError, ModuleNotFoundError):
    from .td_mock import CHOP, COMP, DAT, OP, Par


@trace_public_class
class NoNodeMixin:
    """Register operator callbacks without hand-authored Execute DATs.

    Registries and generated callback routing are isolated per owner COMP.
    ``BaseEXT.par_callback_on`` remains the preferred path for public custom
    parameters on the extension owner; parameter registration here is for any
    operator parameter that needs explicit event routing.
    """

    STORAGE_KEY = "td_tools_nonode_ext"
    CALLBACK_HELPER_SUFFIX = "tdtools_callbacks"
    CALLBACK_TOX_TAG = "tox"
    CALLBACK_EXCLUDE_TAG = "tdxn_exclude"
    CALLBACK_DAT_CONTENT_EXCLUDE_TAG = "tdxn_exclude:dat_content"
    LEGACY_EXCLUDE_TAG = "tdn_exclude"
    CALLBACK_MODULE_NAME = "tdtools_NoNode"
    CHOP_EXEC_PREFIX = "nonodeChop"
    DAT_EXEC_PREFIX = "nonodeDat"
    PAR_EXEC_PREFIX = "nonodePar"
    KEYBOARD_IN_NAME = "nonodeKeyboardIn"
    KEYBOARD_CALLBACKS_NAME = "nonodeKeyboardIn_callbacks"

    class ChopExecType(Enum):
        OffToOn = auto()
        WhileOn = auto()
        OnToOff = auto()
        WhileOff = auto()
        ValueChange = auto()

    class DatExecType(Enum):
        TableChange = auto()
        RowChange = auto()
        ColChange = auto()
        CellChange = auto()
        SizeChange = auto()

    class ParExecType(Enum):
        ValueChange = auto()
        OnPulse = auto()

    _CHOP_EVENT_CALLBACKS = {
        ChopExecType.OffToOn: "onOffToOn",
        ChopExecType.WhileOn: "whileOn",
        ChopExecType.OnToOff: "onOnToOff",
        ChopExecType.WhileOff: "whileOff",
        ChopExecType.ValueChange: "onValueChange",
    }
    _CHOP_EVENT_PARAMETERS = {
        ChopExecType.OffToOn: "offtoon",
        ChopExecType.WhileOn: "whileon",
        ChopExecType.OnToOff: "ontooff",
        ChopExecType.WhileOff: "whileoff",
        ChopExecType.ValueChange: "valuechange",
    }
    _DAT_EVENT_CALLBACKS = {
        DatExecType.TableChange: "onTableChange",
        DatExecType.RowChange: "onRowChange",
        DatExecType.ColChange: "onColChange",
        DatExecType.CellChange: "onCellChange",
        DatExecType.SizeChange: "onSizeChange",
    }
    _DAT_EVENT_PARAMETERS = {
        DatExecType.TableChange: "tablechange",
        DatExecType.RowChange: "rowchange",
        DatExecType.ColChange: "colchange",
        DatExecType.CellChange: "cellchange",
        DatExecType.SizeChange: "sizechange",
    }
    _DAT_EVENT_ARGS = {
        DatExecType.TableChange: "dat",
        DatExecType.RowChange: "dat, rows=rows",
        DatExecType.ColChange: "dat, cols=cols",
        DatExecType.CellChange: "dat, cells=cells, prev=prev",
        DatExecType.SizeChange: "dat",
    }

    def __init__(self, ownerComp: COMP) -> None:
        self.ownerComp = ownerComp
        self.Me = getattr(self, "Me", ownerComp)
        self._nonode_chop_callbacks: dict[NoNodeMixin.ChopExecType, dict[CHOP, dict[str, Callable[..., Any]]]] = {}
        self._nonode_dat_callbacks: dict[NoNodeMixin.DatExecType, dict[DAT, Callable[..., Any]]] = {}
        self._nonode_par_callbacks: dict[NoNodeMixin.ParExecType, dict[OP, dict[str, Callable[..., Any]]]] = {}
        self._nonode_keyboard_callbacks: dict[str, Callable[..., Any]] = {}
        self._reset_existing_execute_dats()
        self._store_nonode_instance_on_owner()

    def RegisterChopExec(
        self,
        event_type: ChopExecType,
        chop: CHOP,
        channels: str | list[str],
        callback: Callable[..., Any],
    ) -> None:
        """Register a CHOP execute callback for an internal CHOP."""
        event_callbacks = self._nonode_chop_callbacks.setdefault(event_type, {})
        channel_callbacks = event_callbacks.setdefault(chop, {})
        for channel in self._split_channels(channels):
            channel_callbacks[channel] = callback
        self._ensure_chop_execute_dat(event_type)

    def DeregisterChopExec(
        self,
        event_type: ChopExecType,
        chop: CHOP | None = None,
        channels: str | list[str] | None = None,
    ) -> None:
        """Deregister CHOP callbacks by event type, watched CHOP, or channel."""
        if event_type not in self._nonode_chop_callbacks:
            return
        if chop is None:
            del self._nonode_chop_callbacks[event_type]
            self._refresh_chop_execute_dat(event_type)
            return
        event_callbacks = self._nonode_chop_callbacks[event_type]
        if chop not in event_callbacks:
            return
        if channels is None:
            del event_callbacks[chop]
        else:
            patterns = self._split_channels(channels)
            for registered in list(event_callbacks[chop]):
                if any(pattern == "*" or fnmatch(registered, pattern) for pattern in patterns):
                    del event_callbacks[chop][registered]
            if not event_callbacks[chop]:
                del event_callbacks[chop]
        if not event_callbacks:
            del self._nonode_chop_callbacks[event_type]
        self._refresh_chop_execute_dat(event_type)

    def RegisterDatExec(self, event_type: DatExecType, dat: DAT, callback: Callable[..., Any]) -> None:
        """Register a DAT execute callback for an internal DAT."""
        event_callbacks = self._nonode_dat_callbacks.setdefault(event_type, {})
        event_callbacks[dat] = callback
        self._ensure_dat_execute_dat(event_type)

    def DeregisterDatExec(self, event_type: DatExecType, dat: DAT | None = None) -> None:
        """Deregister DAT callbacks by event type or watched DAT."""
        if event_type not in self._nonode_dat_callbacks:
            return
        if dat is None:
            del self._nonode_dat_callbacks[event_type]
            self._refresh_dat_execute_dat(event_type)
            return
        event_callbacks = self._nonode_dat_callbacks[event_type]
        event_callbacks.pop(dat, None)
        if not event_callbacks:
            del self._nonode_dat_callbacks[event_type]
        self._refresh_dat_execute_dat(event_type)

    def RegisterParExec(
        self,
        event_type: ParExecType,
        owner: OP | None,
        parameter: Par | str,
        callback: Callable[..., Any],
    ) -> None:
        """Register a value-change or pulse callback on any operator parameter."""
        owner = owner or self.ownerComp
        if isinstance(parameter, str):
            parameter = getattr(getattr(owner, "par", None), parameter, None)
        if parameter is None:
            raise ValueError("NoNode parameter does not exist on the watched operator")
        owner_callbacks = self._nonode_par_callbacks.setdefault(event_type, {}).setdefault(owner, {})
        owner_callbacks[parameter.name] = callback
        self._ensure_par_execute_dat(event_type)

    def DeregisterParExec(
        self,
        event_type: ParExecType,
        owner: OP | None,
        parameter: Par | str | None = None,
    ) -> None:
        """Deregister parameter callbacks by event type, owner, or parameter."""
        event_callbacks = self._nonode_par_callbacks.get(event_type)
        if event_callbacks is None:
            return
        owner = owner or self.ownerComp
        if owner not in event_callbacks:
            return
        if parameter is None:
            del event_callbacks[owner]
        else:
            if isinstance(parameter, str):
                parameter = getattr(getattr(owner, "par", None), parameter, None)
            if parameter is not None:
                event_callbacks[owner].pop(parameter.name, None)
            if not event_callbacks[owner]:
                del event_callbacks[owner]
        if not event_callbacks:
            del self._nonode_par_callbacks[event_type]
        self._refresh_par_execute_dat(event_type)

    def RegisterKeyboardShortcut(self, shortcut: str, callback: Callable[..., Any]) -> None:
        """Register a Keyboard In DAT shortcut callback."""
        self._nonode_keyboard_callbacks[shortcut] = callback
        self._ensure_keyboard_in_dat()

    def DeregisterKeyboardShortcut(self, shortcut: str) -> None:
        """Deregister a keyboard shortcut callback."""
        self._nonode_keyboard_callbacks.pop(shortcut, None)
        self._refresh_keyboard_in_dat()

    def HandleChopExec(self, event_type: ChopExecType, channel: Any, sampleIndex: int, val: Any, prev: Any) -> None:
        """Forward a TD CHOP Execute DAT callback to registered callbacks."""
        chop = getattr(channel, "owner", None)
        if chop is None:
            return
        callbacks = self._nonode_chop_callbacks.get(event_type, {}).get(chop, {})
        executed: set[tuple[str, Callable[..., Any]]] = set()
        for pattern, callback in callbacks.items():
            channel_name = getattr(channel, "name", "")
            if (pattern == "*" or fnmatch(channel_name, pattern)) and (channel_name, callback) not in executed:
                NoNodeMixin._call_by_arity(
                    callback,
                    {
                        0: (),
                        1: (val,),
                        2: (channel, val),
                        3: (channel, sampleIndex, val),
                        4: (channel, sampleIndex, val, prev),
                    },
                )
                executed.add((channel_name, callback))

    def HandleDatExec(
        self,
        event_type: DatExecType,
        dat: DAT,
        rows: int | None = None,
        cols: int | None = None,
        cells: list[Any] | None = None,
        prev: Any = None,
    ) -> None:
        """Forward a TD DAT Execute DAT callback to registered callbacks."""
        callback = self._nonode_dat_callbacks.get(event_type, {}).get(dat)
        if callback is None:
            return
        if event_type == self.DatExecType.RowChange:
            NoNodeMixin._call_by_arity(callback, {0: (), 1: (dat,), 2: (dat, rows)})
        elif event_type == self.DatExecType.ColChange:
            NoNodeMixin._call_by_arity(callback, {0: (), 1: (dat,), 2: (dat, cols)})
        elif event_type == self.DatExecType.CellChange:
            NoNodeMixin._call_by_arity(callback, {0: (), 1: (dat,), 2: (dat, cells), 3: (dat, cells, prev)})
        else:
            NoNodeMixin._call_by_arity(callback, {0: (), 1: (dat,)})

    def HandleParExec(
        self,
        event_type: ParExecType,
        parameter: Par,
        value: Any = None,
        prev: Any = None,
    ) -> None:
        """Forward a TD Parameter Execute DAT callback to its registration."""
        owner = getattr(parameter, "owner", None)
        callback = self._nonode_par_callbacks.get(event_type, {}).get(owner, {}).get(parameter.name)
        if callback is None:
            return
        if event_type == self.ParExecType.OnPulse:
            NoNodeMixin._call_by_arity(callback, {0: (), 1: (parameter,)})
        else:
            NoNodeMixin._call_by_arity(
                callback,
                {0: (), 1: (value,), 2: (parameter, value), 3: (parameter, value, prev)},
            )

    def HandleKeyboardShortcut(self, shortcut: str) -> None:
        """Forward a Keyboard In DAT shortcut callback to its registration."""
        callback = self._nonode_keyboard_callbacks.get(shortcut)
        if callback is not None:
            callback()

    def _store_nonode_instance_on_owner(self) -> None:
        if hasattr(self.ownerComp, "store"):
            self.ownerComp.store(NoNodeMixin.STORAGE_KEY, self)
        if hasattr(self.ownerComp, "storeStartupValue"):
            self.ownerComp.storeStartupValue(NoNodeMixin.STORAGE_KEY, None)

    def _helper_name(self) -> str:
        return f"{self.ownerComp.name}_{self.CALLBACK_HELPER_SUFFIX}"

    def _get_parent(self):
        if hasattr(self.ownerComp, "parent"):
            parent = self.ownerComp.parent()
            if parent is not None:
                return parent
        return self.ownerComp

    def _ensure_callback_helper(self):
        parent = self._get_parent()
        helper = parent.op(self._helper_name()) if hasattr(parent, "op") else None
        if helper is None:
            helper = self._create_child(parent, "baseCOMP", self._helper_name())
        if hasattr(helper, "dock"):
            helper.dock = self.ownerComp
        if hasattr(helper, "nodeX"):
            helper.nodeX = getattr(self.ownerComp, "nodeX", 0) or 0
        if hasattr(helper, "nodeY"):
            helper.nodeY = (getattr(self.ownerComp, "nodeY", 0) or 0) - 200
        self._add_tag(helper, self.CALLBACK_EXCLUDE_TAG)
        self._remove_tag(helper, self.CALLBACK_TOX_TAG)
        self._remove_tag(helper, self.LEGACY_EXCLUDE_TAG)
        return helper

    def _ensure_callback_module(self):
        helper = self._ensure_callback_helper()
        module = helper.op(NoNodeMixin.CALLBACK_MODULE_NAME) if hasattr(helper, "op") else None
        if module is None:
            module = self._create_child(helper, "textDAT", NoNodeMixin.CALLBACK_MODULE_NAME)
        if hasattr(module, "dock"):
            module.dock = helper
        self._position_op(module, 0, -400)
        self._set_dat_text(module, NoNodeMixin._callback_module_code())
        return module

    def _ensure_chop_execute_dat(self, event_type: ChopExecType):
        helper = self._ensure_callback_helper()
        dat_name = self._chop_dat_name(event_type)
        dat = helper.op(dat_name) if hasattr(helper, "op") else None
        if dat is None:
            dat = self._create_child(helper, "chopexecuteDAT", dat_name)
        module = NoNodeMixin._ensure_callback_module(self)
        self._dock_to(dat, module)
        self._position_op(dat, 200 * list(self.ChopExecType).index(event_type), -600)
        self._set_dat_text(dat, self._chop_exec_code(event_type))
        self._set_par(dat, "active", True)
        self._set_par(dat, "chop", self._chop_exec_watch_expr(event_type, dat))
        self._set_par(dat, "chops", self._chop_exec_watch_expr(event_type, dat))
        self._set_par(dat, "channel", self._chop_exec_channel_expr(event_type))
        for par_name in self._CHOP_EVENT_PARAMETERS.values():
            self._set_par(dat, par_name, par_name == self._CHOP_EVENT_PARAMETERS[event_type])
        return dat

    def _ensure_dat_execute_dat(self, event_type: DatExecType):
        helper = self._ensure_callback_helper()
        dat_name = self._dat_dat_name(event_type)
        dat = helper.op(dat_name) if hasattr(helper, "op") else None
        if dat is None:
            dat = self._create_child(helper, "datexecuteDAT", dat_name)
        module = NoNodeMixin._ensure_callback_module(self)
        self._dock_to(dat, module)
        self._position_op(dat, 200 * list(self.DatExecType).index(event_type), -800)
        self._set_dat_text(dat, self._dat_exec_code(event_type))
        self._set_par(dat, "active", True)
        self._set_par(dat, "dat", self._dat_exec_watch_expr(event_type, dat))
        self._set_par(dat, "dats", self._dat_exec_watch_expr(event_type, dat))
        for par_name in self._DAT_EVENT_PARAMETERS.values():
            self._set_par(dat, par_name, par_name == "tablechange")
        return dat

    def _ensure_par_execute_dat(self, event_type: ParExecType):
        helper = self._ensure_callback_helper()
        dat_name = self._par_dat_name(event_type)
        dat = helper.op(dat_name) if hasattr(helper, "op") else None
        if dat is None:
            dat = self._create_child(helper, "parameterexecuteDAT", dat_name)
        module = NoNodeMixin._ensure_callback_module(self)
        self._dock_to(dat, module)
        self._position_op(dat, 200 * list(self.ParExecType).index(event_type), -1000)
        self._set_dat_text(dat, NoNodeMixin._nonode_par_exec_code(self, event_type))
        self._set_par(dat, "active", True)
        self._set_par(dat, "op", list(self._nonode_par_callbacks.get(event_type, {})))
        self._set_par(dat, "ops", list(self._nonode_par_callbacks.get(event_type, {})))
        self._set_par(dat, "pars", self._par_exec_names(event_type))
        self._set_par(dat, "custom", True)
        self._set_par(dat, "builtin", True)
        self._set_par(dat, "valuechange", event_type == self.ParExecType.ValueChange)
        self._set_par(dat, "pulse", event_type == self.ParExecType.OnPulse)
        self._set_par(dat, "onpulse", event_type == self.ParExecType.OnPulse)
        self._set_par(dat, "valueschanged", False)
        return dat

    def _ensure_keyboard_in_dat(self):
        helper = self._ensure_callback_helper()
        callbacks = helper.op(self.KEYBOARD_CALLBACKS_NAME) if hasattr(helper, "op") else None
        if callbacks is None:
            callbacks = self._create_child(helper, "textDAT", self.KEYBOARD_CALLBACKS_NAME)
        self._set_dat_text(callbacks, self._keyboard_callbacks_code())
        keyboard = helper.op(self.KEYBOARD_IN_NAME) if hasattr(helper, "op") else None
        if keyboard is None:
            keyboard = self._create_child(helper, "keyboardinDAT", self.KEYBOARD_IN_NAME)
        module = NoNodeMixin._ensure_callback_module(self)
        self._dock_to(callbacks, module)
        self._dock_to(keyboard, callbacks)
        self._position_op(callbacks, 400, -1000)
        self._position_op(keyboard, 600, -1000)
        self._set_par(keyboard, "active", True)
        self._set_par(keyboard, "callbacks", callbacks)
        self._set_par(keyboard, "shortcuts", " ".join(self._nonode_keyboard_callbacks))
        return keyboard

    def _refresh_chop_execute_dat(self, event_type: ChopExecType) -> None:
        dat = self._existing_helper_child(self._chop_dat_name(event_type))
        if dat is None:
            return
        self._set_par(dat, "chop", self._chop_exec_watch_expr(event_type, dat))
        self._set_par(dat, "chops", self._chop_exec_watch_expr(event_type, dat))
        self._set_par(dat, "channel", self._chop_exec_channel_expr(event_type))
        self._set_par(dat, "active", bool(self._nonode_chop_callbacks.get(event_type)))

    def _refresh_dat_execute_dat(self, event_type: DatExecType) -> None:
        dat = self._existing_helper_child(self._dat_dat_name(event_type))
        if dat is None:
            return
        self._set_par(dat, "dat", self._dat_exec_watch_expr(event_type, dat))
        self._set_par(dat, "dats", self._dat_exec_watch_expr(event_type, dat))
        self._set_par(dat, "active", bool(self._nonode_dat_callbacks.get(event_type)))

    def _refresh_par_execute_dat(self, event_type: ParExecType) -> None:
        dat = self._existing_helper_child(self._par_dat_name(event_type))
        if dat is None:
            return
        self._set_par(dat, "op", list(self._nonode_par_callbacks.get(event_type, {})))
        self._set_par(dat, "ops", list(self._nonode_par_callbacks.get(event_type, {})))
        self._set_par(dat, "pars", self._par_exec_names(event_type))
        self._set_par(dat, "active", bool(self._nonode_par_callbacks.get(event_type)))

    def _refresh_keyboard_in_dat(self) -> None:
        keyboard = self._existing_helper_child(self.KEYBOARD_IN_NAME)
        if keyboard is None:
            return
        self._set_par(keyboard, "shortcuts", " ".join(self._nonode_keyboard_callbacks))
        self._set_par(keyboard, "active", bool(self._nonode_keyboard_callbacks))

    def _reset_existing_execute_dats(self) -> None:
        for event_type in self.ChopExecType:
            dat = self._existing_helper_child(self._chop_dat_name(event_type))
            self._set_par(dat, "chop", "")
            self._set_par(dat, "chops", "")
            self._set_par(dat, "channel", "")
            self._set_par(dat, "active", False)
        for event_type in self.DatExecType:
            dat = self._existing_helper_child(self._dat_dat_name(event_type))
            self._set_par(dat, "dat", "")
            self._set_par(dat, "dats", "")
            self._set_par(dat, "active", False)
        for event_type in self.ParExecType:
            dat = self._existing_helper_child(self._par_dat_name(event_type))
            self._set_par(dat, "op", [])
            self._set_par(dat, "ops", [])
            self._set_par(dat, "pars", "")
            self._set_par(dat, "active", False)
        keyboard = self._existing_helper_child(self.KEYBOARD_IN_NAME)
        self._set_par(keyboard, "shortcuts", "")
        self._set_par(keyboard, "active", False)

    def _existing_callback_helper(self):
        parent = self._get_parent()
        return parent.op(self._helper_name()) if hasattr(parent, "op") else None

    def _existing_helper_child(self, name: str):
        helper = self._existing_callback_helper()
        return helper.op(name) if helper is not None and hasattr(helper, "op") else None

    def _chop_exec_watch_expr(self, event_type: ChopExecType, execute_dat) -> str:
        callbacks = self._nonode_chop_callbacks.get(event_type, {})
        return " ".join(self._watch_path(chop, execute_dat) for chop in callbacks)

    def _chop_exec_channel_expr(self, event_type: ChopExecType) -> str:
        patterns: list[str] = []
        for channel_callbacks in self._nonode_chop_callbacks.get(event_type, {}).values():
            patterns.extend(channel_callbacks.keys())
        return " ".join(dict.fromkeys(patterns))

    def _dat_exec_watch_expr(self, event_type: DatExecType, execute_dat) -> str:
        callbacks = self._nonode_dat_callbacks.get(event_type, {})
        return " ".join(self._watch_path(dat, execute_dat) for dat in callbacks)

    def _par_exec_names(self, event_type: ParExecType) -> str:
        names: list[str] = []
        for parameters in self._nonode_par_callbacks.get(event_type, {}).values():
            names.extend(parameters)
        return " ".join(dict.fromkeys(names))

    def _watch_path(self, op, execute_dat) -> str:
        relative_path = getattr(execute_dat, "relativePath", None)
        if callable(relative_path):
            try:
                return relative_path(op)
            except (AttributeError, TypeError, ValueError):
                pass
        parent = op.parent() if hasattr(op, "parent") else None
        if parent is self.ownerComp:
            return f"../{self.ownerComp.name}/{op.name}"
        if parent is self._get_parent():
            return f"../{op.name}"
        return getattr(op, "path", getattr(op, "name", str(op)))

    def _chop_dat_name(self, event_type: ChopExecType) -> str:
        return f"{self.CHOP_EXEC_PREFIX}{event_type.name}Exec"

    def _dat_dat_name(self, event_type: DatExecType) -> str:
        return f"{self.DAT_EXEC_PREFIX}{event_type.name}Exec"

    def _par_dat_name(self, event_type: ParExecType) -> str:
        return f"{self.PAR_EXEC_PREFIX}{event_type.name}Exec"

    def _chop_exec_code(self, event_type: ChopExecType) -> str:
        callback_name = self._CHOP_EVENT_CALLBACKS[event_type]
        return f'''# Generated by td_tools NoNodeMixin.

def {callback_name}(channel, sampleIndex, val, prev):
    package = mod(me.dock.name)
    package.HandleChopExec(me, "{event_type.name}", channel, sampleIndex, val, prev)
    return
'''

    def _dat_exec_code(self, event_type: DatExecType) -> str:
        if event_type == self.DatExecType.TableChange:
            condition = "True"
            args = "dat"
        elif event_type == self.DatExecType.RowChange:
            condition = "bool(changes)"
            args = 'dat, rows=changes'
        elif event_type == self.DatExecType.ColChange:
            condition = "bool(changes)"
            args = 'dat, cols=changes'
        elif event_type == self.DatExecType.CellChange:
            condition = "bool(changes)"
            args = 'dat, cells=changes, prev=prevDAT'
        else:
            condition = "bool(info is not None and getattr(info, 'sizeChanged', False))"
            args = "dat"
        info_fields = {
            self.DatExecType.RowChange: ("rowsChanged", "rowsAdded", "rowsRemoved"),
            self.DatExecType.ColChange: ("colsChanged", "colsAdded", "colsRemoved"),
            self.DatExecType.CellChange: ("cellsChanged",),
        }.get(event_type, ())
        return f'''# Generated by td_tools NoNodeMixin.

def _changes(info):
    if info is None:
        return []
    values = []
    for name in {info_fields!r}:
        values.extend(getattr(info, name, None) or [])
    unique = []
    for value in values:
        if value not in unique:
            unique.append(value)
    return unique

def onTableChange(dat, prevDAT=None, info=None):
    package = mod(me.dock.name)
    changes = _changes(info)
    if {condition}:
        package.HandleDatExec(me, "{event_type.name}", {args})
    return
'''

    def _nonode_par_exec_code(self, event_type: ParExecType) -> str:
        if event_type == self.ParExecType.OnPulse:
            return f'''# Generated by td_tools NoNodeMixin.

def onPulse(par):
    package = mod(me.dock.name)
    package.HandleParExec(me, "{event_type.name}", par)
    return
'''
        return f'''# Generated by td_tools NoNodeMixin.

def onValueChange(par, prev):
    package = mod(me.dock.name)
    package.HandleParExec(me, "{event_type.name}", par, par.eval(), prev)
    return
'''

    @staticmethod
    def _keyboard_callbacks_code() -> str:
        return '''# Generated by td_tools NoNodeMixin.

def onKey(dat, keyInfo):
    return

def onShortcut(dat, shortcutName, time):
    package = mod(me.dock.name)
    package.HandleKeyboardShortcut(me, shortcutName)
    return
'''

    @classmethod
    def _callback_module_code(cls) -> str:
        return f'''# Generated by td_tools NoNodeMixin.

def _nonode_ext(exec_dat):
    owner = exec_dat.parent().dock
    if owner is None:
        return None
    return owner.fetch("{cls.STORAGE_KEY}", search=False)

def HandleChopExec(exec_dat, event_name, channel, sampleIndex, val, prev):
    ext = _nonode_ext(exec_dat)
    if ext is not None:
        ext.HandleChopExec(ext.ChopExecType[event_name], channel, sampleIndex, val, prev)
    return

def HandleDatExec(exec_dat, event_name, dat, rows=None, cols=None, cells=None, prev=None):
    ext = _nonode_ext(exec_dat)
    if ext is not None:
        ext.HandleDatExec(ext.DatExecType[event_name], dat, rows=rows, cols=cols, cells=cells, prev=prev)
    return

def HandleParExec(exec_dat, event_name, par, value=None, prev=None):
    ext = _nonode_ext(exec_dat)
    if ext is not None:
        ext.HandleParExec(ext.ParExecType[event_name], par, value=value, prev=prev)
    return

def HandleKeyboardShortcut(exec_dat, shortcut_name):
    ext = _nonode_ext(exec_dat)
    if ext is not None:
        ext.HandleKeyboardShortcut(shortcut_name)
    return
'''

    @staticmethod
    def _create_child(parent, op_type_name: str, name: str):
        op_type = globals().get(op_type_name, op_type_name)
        try:
            return parent.create(op_type, name)
        except TypeError:
            return parent.create(op_type_name, name)

    @staticmethod
    def _set_par(op, par_name: str, value: Any) -> None:
        if op is None:
            return
        par = getattr(getattr(op, "par", None), par_name, None)
        if par is not None:
            par.val = value

    @staticmethod
    def _set_dat_text(dat, code: str) -> None:
        if hasattr(dat, "text"):
            dat.text = code
        NoNodeMixin._add_tag(dat, NoNodeMixin.CALLBACK_DAT_CONTENT_EXCLUDE_TAG)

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

    @staticmethod
    def _position_op(op, x: int, y: int) -> None:
        if hasattr(op, "nodeX"):
            op.nodeX = x
        if hasattr(op, "nodeY"):
            op.nodeY = y

    @staticmethod
    def _split_channels(channels: str | list[str]) -> list[str]:
        if isinstance(channels, str):
            return [channel for channel in re.split(r"[,\s]+", channels.strip()) if channel]
        return channels

    @staticmethod
    def _call_by_arity(method: Callable[..., Any], variants: dict[int, tuple[Any, ...]]) -> Any:
        count = method.__code__.co_argcount
        if hasattr(method, "__self__") and method.__self__ is not None:
            count -= 1
        if count in variants:
            return method(*variants[count])
        if not variants:
            return method()
        closest = max(k for k in variants if k <= count)
        return method(*variants[closest])
