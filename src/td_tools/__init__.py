"""TouchDesigner helper library."""

from .call_debug import (
    _reset_call_debug_on_package_load,
    is_call_debug_enabled,
    set_call_debug,
)

_reset_call_debug_on_package_load()

from .base import BaseEXT
from .callbacks import (on_parameter, on_group, on_sequence_member,
                        on_sequence_block, on_value_change, on_pulse)
from .clone_guard import CloneGuardError, clone_guard_reason, find_clones, is_armed_clone_of
from .config import ConfigLoaderEXT
from .nonode import NoNodeMixin
from .parhelper import ParTemplate, SeqTemplate
from .params import BrokenPar, ClearBrokenParsReport, ParIssue, clear_broken_pars, inspect_broken_pars
from .presets import ParameterAdapter, PresetError, PresetLibrary, PresetMixin
from .sequence import MonitorSequence, SequenceInitError, SyncSequenceFromNames, copy_par_metadata
from .stubs import place_typing, stubify_source

__all__ = [
    "BaseEXT",
    "on_parameter",
    "on_group",
    "on_sequence_member",
    "on_sequence_block",
    "on_value_change",
    "on_pulse",
    "BrokenPar",
    "ClearBrokenParsReport",
    "CloneGuardError",
    "ConfigLoaderEXT",
    "NoNodeMixin",
    "MonitorSequence",
    "ParameterAdapter",
    "ParTemplate",
    "ParIssue",
    "PresetError",
    "PresetLibrary",
    "PresetMixin",
    "SeqTemplate",
    "SequenceInitError",
    "SyncSequenceFromNames",
    "clone_guard_reason",
    "clear_broken_pars",
    "copy_par_metadata",
    "find_clones",
    "is_armed_clone_of",
    "is_call_debug_enabled",
    "inspect_broken_pars",
    "place_typing",
    "set_call_debug",
    "stubify_source",
]
