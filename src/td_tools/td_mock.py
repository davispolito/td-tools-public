"""Small TouchDesigner runtime stubs for external Python development.

The mock intentionally covers only the parts td-tools needs for unit tests and
IDE importability. TouchDesigner remains the real runtime.
"""

from __future__ import annotations

import io
import pickle
import posixpath
import sys
import weakref
from dataclasses import dataclass, field
from enum import Enum
from fnmatch import fnmatch
from typing import Any, Iterable, Iterator


class ParMode(Enum):
    CONSTANT = "CONSTANT"
    BIND = "BIND"
    EXPRESSION = "EXPRESSION"


class tdError(Exception):
    """Stand-in for ``td.tdError`` raised by native setters."""


# Par attributes TD lets Python set on custom parameters only (task 0050:
# setting either on a built-in raises ``Custom parameter expected``).
CUSTOM_ONLY_ATTRIBUTES = frozenset({"clampMin", "clampMax"})

# Styles TD 2025.33230 reports for operator-reference parameters (task 0054).
OP_REFERENCE_STYLES = frozenset({"OP", "COMP", "CHOP", "TOP", "SOP", "DAT", "MAT", "POP", "Object", "PanelCOMP"})


def _op_reference_text(par: "Par", target: "OP") -> str:
    """The text TD stores when an operator is assigned to an OP parameter (task 0054 probe).

    TD stores a path relative to the parameter's operator: ``./anim/x`` for a
    descendant, ``snare`` for a sibling, ``../shared/lut`` further out. The mock
    stores the ``./`` form for descendants and the absolute path otherwise;
    both resolve to the same operator.
    """
    owner = par.owner
    owner_path = getattr(owner, "path", None)
    if owner_path is None:
        return target.path
    if target.path == owner_path:
        return "."
    if target.path.startswith(owner_path.rstrip("/") + "/"):
        return "./" + posixpath.relpath(target.path, owner_path)
    return target.path


def _resolve_op_reference_text(par: "Par", text: Any) -> "OP | None":
    """Resolve an OP parameter's text like TD: ``./x`` from the operator, bare paths from its network."""
    if isinstance(text, OP):
        return text
    if not isinstance(text, str) or not text:
        return None
    owner = par.owner
    if owner is None:
        return op(text) if text.startswith("/") else None
    if text.startswith("/") or text == "." or text.startswith("./"):
        return owner.op(text)
    network = owner.parent()
    return network.op(text) if network is not None else None


@dataclass
class Par:
    name: str
    val: Any = None
    label: str | None = None
    default: Any = None
    page: "Page | None" = None
    owner: "COMP | None" = None
    sequence: Any = None
    mode: ParMode = ParMode.CONSTANT
    expr: str = ""
    bindExpr: str = ""
    bindMaster: Any = None
    startSection: bool = False
    isMenu: bool = False
    menuNames: list[str] = field(default_factory=list)
    menuLabels: list[str] = field(default_factory=list)
    min: float | None = None
    max: float | None = None
    normMin: float | None = None
    normMax: float | None = None
    clampMin: bool = False
    clampMax: bool = False
    help: str | None = None
    readOnly: bool = False
    style: str = ""
    # True for parameters created on a custom page (and their sequence
    # blocks); a Par constructed directly models an operator's built-in.
    isCustom: bool = False
    _par_group: "ParGroup | None" = None

    def __post_init__(self) -> None:
        if self.label is None:
            self.label = self.name
        if self.default is None:
            self.default = self.val
        object.__setattr__(self, "_constructed", True)

    def __setattr__(self, name: str, value: Any) -> None:
        # TD: clamp flags are readable on every parameter but settable on
        # custom ones only; a built-in raises even when the value is unchanged.
        if name in CUSTOM_ONLY_ATTRIBUTES and self.__dict__.get("_constructed") \
                and not self.__dict__.get("isCustom", False):
            owner = getattr(self.owner, "path", None)
            raise tdError(
                f"Custom parameter expected. Value:type:Par name:{self.name} owner:{owner} value:{self.val}"
            )
        # Mirror TouchDesigner's menu semantics: `.val` accepts a menu name or
        # index; anything not in menuNames is silently dropped (observed live,
        # task 0036). During dataclass __init__, `val` is assigned before
        # isMenu/menuNames exist, so the getattr defaults pass it through.
        # TD bind semantics: assigning val while bound pushes to the master and
        # leaves the local constant alone; eval() reads the master. A master in
        # expression mode is switched to constant mode by the write (task 0054
        # probe), as by any val assignment below.
        if name == "val" and getattr(self, "mode", None) is ParMode.BIND \
                and getattr(self, "bindMaster", None) is not None:
            self.bindMaster.val = value
            return
        # TD: assigning val switches an expression parameter to constant mode
        # (the expression text stays). An operator assigned to an OP parameter
        # is stored as path text.
        if name == "val" and self.__dict__.get("_constructed"):
            if getattr(self, "mode", None) is ParMode.EXPRESSION:
                object.__setattr__(self, "mode", ParMode.CONSTANT)
            if isinstance(value, OP) and self.isOP:
                value = _op_reference_text(self, value)
        if name == "val" and getattr(self, "isMenu", False):
            menu_names = getattr(self, "menuNames", None) or []
            if isinstance(value, int) and not isinstance(value, bool):
                if 0 <= value < len(menu_names):
                    value = menu_names[value]
                else:
                    return
            elif value not in menu_names:
                return
        object.__setattr__(self, name, value)

    @property
    def parGroup(self) -> "ParGroup":
        if self._par_group is None:
            self._par_group = ParGroup(self.name, [self], page=self.page, owner=self.owner)
        return self._par_group

    @property
    def isOP(self) -> bool:
        """True for operator-reference styles, like TD's ``Par.isOP``."""
        return self.style in OP_REFERENCE_STYLES

    def eval(self) -> Any:
        if self.mode is ParMode.BIND and self.bindMaster is not None:
            return self.bindMaster.eval()
        if self.isOP:
            # The mock does not evaluate expressions: every mode resolves val.
            return _resolve_op_reference_text(self, self.val)
        return self.val


class ParGroup:
    def __init__(
        self,
        name: str,
        pars: Iterable[Par],
        *,
        label: str | None = None,
        page: "Page | None" = None,
        owner: "COMP | None" = None,
    ) -> None:
        self.name = name
        self.label = label or name
        self.page = page
        self.owner = owner
        self._pars = list(pars)
        for par in self._pars:
            par._par_group = self

    @property
    def val(self) -> list[Any]:
        return [par.val for par in self._pars]

    @val.setter
    def val(self, values: Iterable[Any]) -> None:
        for par, value in zip(self._pars, values):
            par.val = value

    def eval(self) -> list[Any]:
        return [par.eval() for par in self._pars]

    def pars(self, pattern: str = "*") -> list[Par]:
        return [par for par in self._pars if fnmatch(par.name, pattern)]

    def __iter__(self) -> Iterator[Par]:
        return iter(self._pars)

    def __getitem__(self, index: int) -> Par:
        return self._pars[index]

    def __len__(self) -> int:
        return len(self._pars)


class _Namespace:
    def __init__(self) -> None:
        self._items: dict[str, Any] = {}

    def add(self, name: str, item: Any) -> None:
        self._items[name] = item
        setattr(self, name, item)

    def get(self, name: str, default: Any = None) -> Any:
        return self._items.get(name, default)

    def values(self) -> list[Any]:
        return list(self._items.values())

    def remove(self, name: str) -> None:
        self._items.pop(name, None)
        if hasattr(self, name):
            delattr(self, name)

    def __getitem__(self, name: str) -> Any:
        return self._items[name]

    def __contains__(self, name: str) -> bool:
        return name in self._items


class Page:
    def __init__(self, owner: "COMP", name: str) -> None:
        self.owner = owner
        self.name = name
        self.pars: list[Par] = []
        self._active_sequence: "Sequence | None" = None

    def appendSequence(self, name: str, label: str | None = None) -> "ParGroup":
        header = self._create_par(name, label=label, par_type="Sequence", sequence_member=False)
        sequence = Sequence(name, self.owner, self, header)
        header.sequence = sequence
        header.style = "Sequence"
        self.owner.seq.add(name, sequence)
        self._active_sequence = sequence
        return header.parGroup

    # Operator-reference parameters report the style TD 2025.33230 reports.
    def appendOP(self, name: str, label: str | None = None) -> "Par":
        return self._create_par(name, label=label, par_type="OP")

    def appendCOMP(self, name: str, label: str | None = None) -> "Par":
        return self._create_par(name, label=label, par_type="COMP")

    def appendCHOP(self, name: str, label: str | None = None) -> "Par":
        return self._create_par(name, label=label, par_type="CHOP")

    def appendTOP(self, name: str, label: str | None = None) -> "Par":
        return self._create_par(name, label=label, par_type="TOP")

    def appendSOP(self, name: str, label: str | None = None) -> "Par":
        return self._create_par(name, label=label, par_type="SOP")

    def appendDAT(self, name: str, label: str | None = None) -> "Par":
        return self._create_par(name, label=label, par_type="DAT")

    def appendMAT(self, name: str, label: str | None = None) -> "Par":
        return self._create_par(name, label=label, par_type="MAT")

    def appendPOP(self, name: str, label: str | None = None) -> "Par":
        return self._create_par(name, label=label, par_type="POP")

    def appendOBJ(self, name: str, label: str | None = None) -> "Par":
        return self._create_par(name, label=label, par_type="Object")

    def appendPanelCOMP(self, name: str, label: str | None = None) -> "Par":
        return self._create_par(name, label=label, par_type="PanelCOMP")

    def appendFloat(self, name: str, label: str | None = None, size: int = 1) -> "Par | ParGroup":
        return self.appendPar(name, label=label, size=size, par_type='Float')

    def appendInt(self, name: str, label: str | None = None, size: int = 1) -> "Par | ParGroup":
        return self.appendPar(name, label=label, size=size, par_type='Int')

    def appendStr(self, name: str, label: str | None = None) -> "Par":
        return self._create_par(name, label=label, par_type="Str")

    def appendMenu(self, name: str, label: str | None = None) -> "Par":
        return self._create_par(name, label=label, par_type="Menu")

    def appendStrMenu(self, name: str, label: str | None = None) -> "Par":
        return self._create_par(name, label=label, par_type="StrMenu")

    def appendToggle(self, name: str, label: str | None = None) -> "Par":
        return self._create_par(name, label=label, par_type="Toggle")

    def appendPulse(self, name: str, label: str | None = None) -> "Par":
        return self._create_par(name, label=label, par_type="Pulse")

    def appendFile(self, name: str, label: str | None = None) -> "Par":
        return self._create_par(name, label=label, par_type="File")

    def appendFolder(self, name: str, label: str | None = None) -> "Par":
        return self._create_par(name, label=label, par_type="Folder")

    def appendXY(self, name: str, label: str | None = None) -> "ParGroup":
        return self.appendPar(name, label=label, size=2, par_type="XY")

    def appendXYZ(self, name: str, label: str | None = None) -> "ParGroup":
        return self.appendPar(name, label=label, size=3, par_type='XYZ')

    def appendXYZW(self, name: str, label: str | None = None) -> "ParGroup":
        return self.appendPar(name, label=label, size=4, par_type="XYZW")

    def appendUV(self, name: str, label: str | None = None) -> "ParGroup":
        return self.appendPar(name, label=label, size=2, par_type="UV")

    def appendUVW(self, name: str, label: str | None = None) -> "ParGroup":
        return self.appendPar(name, label=label, size=3, par_type="UVW")

    def appendRGB(self, name: str, label: str | None = None) -> "ParGroup":
        return self.appendPar(name, label=label, size=3, par_type='RGB')

    def appendRGBA(self, name: str, label: str | None = None) -> "ParGroup":
        return self.appendPar(name, label=label, size=4, par_type="RGBA")

    def appendPar(
        self,
        name: str,
        *,
        label: str | None = None,
        par: Par | None = None,
        par_type: str | None = None,
        size: int = 1,
    ) -> Par | ParGroup:
        if par is not None:
            par_type = "Menu" if par.isMenu else par_type
            size = max(size, len(par.parGroup))
        if self._active_sequence is not None:
            return self._active_sequence._append_member(
                name,
                label=label,
                par_type=par_type,
                size=size,
            )
        if size > 1:
            suffixes = "xyzwuvrgba"[:size]
            created = [
                self._create_par(f"{name}{suffix}", label=label, par_type=par_type)
                for suffix in suffixes
            ]
            component_groups = [par.parGroup for par in created]
            group = ParGroup(name, created, label=label, page=self, owner=self.owner)
            for component in component_groups:
                self.owner.customParGroups.remove(component)
                self.owner.parGroup.remove(component.name)
            self.owner.customParGroups.append(group)
            self.owner.parGroup.add(name, group)
            return group
        return self._create_par(name, label=label, par_type=par_type)

    def _create_par(
        self,
        name: str,
        *,
        label: str | None = None,
        par_type: str | None = None,
        sequence_member: bool = True,
    ) -> Par:
        if self._active_sequence is not None and sequence_member:
            created = self._active_sequence._append_member(name, label=label, par_type=par_type, size=1)
            return created[0] if isinstance(created, ParGroup) else created
        par = Par(name=name, label=label, page=self, owner=self.owner, isCustom=True)
        if par_type == "Menu":
            par.isMenu = True
        if par_type is not None:
            par.style = par_type
        self.pars.append(par)
        self.owner._register_par(par)
        return par


@dataclass
class _SequenceMember:
    name: str
    label: str | None
    par_type: str | None
    size: int
    template: list[Par] = field(default_factory=list)


class SequenceBlock:
    def __init__(self, sequence: "Sequence", index: int, groups: list[ParGroup]) -> None:
        self.sequence = sequence
        self.index = index
        self._groups = groups
        self.par = _Namespace()
        self.parGroup = _Namespace()
        self._refresh_names()

    def _refresh_names(self) -> None:
        self.par = _Namespace()
        self.parGroup = _Namespace()
        for member, group in zip(self.sequence._schema, self._groups):
            old_group_name = group.name
            group_name = self.sequence._full_name(self.index, member.name)
            if old_group_name != group_name:
                self.sequence.owner.parGroup.remove(old_group_name)
                group.name = group_name
                self.sequence.owner.parGroup.add(group_name, group)
            self.parGroup.add(member.name, group)
            self.parGroup.add(group_name, group)
            for component, par in enumerate(group):
                suffix = self.sequence._component_suffix(member, component)
                full_name = self.sequence._full_name(self.index, suffix)
                self.sequence.owner._rename_par(par, full_name)
                self.par.add(suffix, par)
                self.par.add(full_name, par)

    def __iter__(self) -> Iterator["ParGroup"]:
        # Like TD 2023.10000+, iterating a block yields ParGroups, not Pars.
        return iter(self._groups)

    def __len__(self) -> int:
        return len(self._groups)


class Sequence:
    def __init__(self, name: str, owner: "COMP", page: Page, sequence_par: Par) -> None:
        self.name = name
        self.owner = owner
        self.page = page
        self.sequencePar = sequence_par
        self._schema: list[_SequenceMember] = []
        self._blocks: list[SequenceBlock] = [SequenceBlock(self, 0, [])]
        self._block_size = 0
        self.maxBlocks: int | None = None
        self.blockName = "Blockname"

    @property
    def blockSize(self) -> int:
        return self._block_size

    @blockSize.setter
    def blockSize(self, value: int) -> None:
        if value < 0 or value > len(self._schema):
            raise ValueError(f"Invalid sequence block size: {value}")
        self._block_size = value
        if value < len(self._schema):
            removed = self._schema[value:]
            self._schema = self._schema[:value]
            for block in self._blocks:
                for group in block._groups[value:]:
                    self.owner._unregister_group(group)
                block._groups = block._groups[:value]
                block._refresh_names()
            for member in removed:
                member.template.clear()
        self.page._active_sequence = None

    @property
    def blocks(self) -> list[SequenceBlock]:
        return list(self._blocks)

    @property
    def numBlocks(self) -> int:
        return len(self._blocks)

    @numBlocks.setter
    def numBlocks(self, value: int) -> None:
        if value < 1:
            raise ValueError("Minimum size is 1 block")
        while len(self._blocks) < value:
            index = len(self._blocks)
            groups = [self._create_group(member, index) for member in self._schema[: self._block_size]]
            self._blocks.append(SequenceBlock(self, index, groups))
        while len(self._blocks) > value:
            self.destroyBlock(len(self._blocks) - 1)

    def _append_member(
        self,
        name: str,
        *,
        label: str | None,
        par_type: str | None,
        size: int,
    ) -> Par | ParGroup:
        member = _SequenceMember(name, label, par_type, size)
        self._schema.append(member)
        created: list[ParGroup] = []
        for block in self._blocks:
            group = self._create_group(member, block.index)
            block._groups.append(group)
            block._refresh_names()
            created.append(group)
        member.template = list(created[0])
        self._block_size = len(self._schema)
        return created[0][0] if size == 1 else created[0]

    def _create_group(self, member: _SequenceMember, index: int) -> ParGroup:
        pars: list[Par] = []
        for component in range(member.size):
            suffix = self._component_suffix(member, component)
            par = Par(
                name=self._full_name(index, suffix),
                label=member.label,
                page=self.page,
                owner=self.owner,
                sequence=self,
                style=member.par_type or "",
                isCustom=True,
            )
            if member.par_type == "Menu":
                par.isMenu = True
            if member.template:
                self._copy_par(member.template[component], par)
            self.page.pars.append(par)
            pars.append(par)
        group = ParGroup(
            self._full_name(index, member.name),
            pars,
            label=member.label,
            page=self.page,
            owner=self.owner,
        )
        for par in pars:
            self.owner._register_par(par)
        self.owner.parGroup.add(group.name, group)
        if group not in self.owner.customParGroups:
            self.owner.customParGroups.append(group)
        return group

    @staticmethod
    def _copy_par(source: Par, target: Par) -> None:
        for attr in (
            "default",
            "min",
            "max",
            "normMin",
            "normMax",
            "clampMin",
            "clampMax",
            "help",
            "readOnly",
            "isMenu",
            "style",
        ):
            setattr(target, attr, getattr(source, attr))
        # Menu fields must land before val — a menu par rejects values that
        # are not yet in menuNames (task 0036).
        target.menuNames = list(source.menuNames)
        target.menuLabels = list(source.menuLabels)
        target.val = source.default

    def _component_suffix(self, member: _SequenceMember, component: int) -> str:
        if member.size == 1:
            return member.name
        return f"{member.name}{'xyzwuvrgba'[component]}"

    def _full_name(self, index: int, suffix: str) -> str:
        if suffix.lower().startswith(self.name.lower()):
            suffix = suffix[len(self.name) :]
        return f"{self.name}{index}{suffix.lower()}"

    def insertBlock(self, block: int) -> SequenceBlock:
        if not 0 <= block < len(self._blocks):
            raise IndexError(block)
        groups = [self._create_group(member, block) for member in self._schema[: self._block_size]]
        created = SequenceBlock(self, block, groups)
        self._blocks.insert(block, created)
        self._refresh_blocks(block)
        return created

    def destroyBlock(self, block: int | SequenceBlock) -> None:
        index = block.index if isinstance(block, SequenceBlock) else block
        if len(self._blocks) <= 1:
            raise ValueError("Minimum size is 1 block")
        removed = self._blocks.pop(index)
        for group in removed._groups:
            self.owner._unregister_group(group)
        self._refresh_blocks(index)

    def moveBlock(self, blockFrom: int | SequenceBlock, blockTo: int, num: int = 1) -> None:
        source = blockFrom.index if isinstance(blockFrom, SequenceBlock) else blockFrom
        moving = self._blocks[source : source + num]
        del self._blocks[source : source + num]
        blockTo = min(blockTo, len(self._blocks))
        for offset, item in enumerate(moving):
            self._blocks.insert(blockTo + offset, item)
        self._refresh_blocks(min(source, blockTo))

    def _refresh_blocks(self, start: int = 0) -> None:
        for index in range(start, len(self._blocks)):
            self._blocks[index].index = index
            self._blocks[index]._refresh_names()

    def __iter__(self) -> Iterator[SequenceBlock]:
        return iter(self._blocks)

    def __getitem__(self, index: int | str) -> SequenceBlock:
        if isinstance(index, str):
            for block in self._blocks:
                key = block.par.get(self.blockName)
                if key is not None and key.eval() == index:
                    return block
            raise KeyError(index)
        return self._blocks[index]

    def __len__(self) -> int:
        return len(self._blocks)


class PageCollection(list[Page]):
    def __getitem__(self, key: int | str) -> Page:
        if isinstance(key, int):
            return super().__getitem__(key)
        for page in self:
            if page.name == key:
                return page
        raise KeyError(key)


class OP:
    def __init__(self, name: str = "op") -> None:
        self.name = name
        self.tags: list[str] = []
        self.children: dict[str, OP] = {}
        self._parent: "OP | None" = None
        self.par = _Namespace()
        self.nodeX = 0
        self.nodeY = 0
        self.dock: "OP | None" = None
        self.showDocked = True
        self.totalCooks = 0

    def cook(self, force: bool = False, recurse: bool = False) -> None:
        """Model TD's cook() by counting invocations."""
        self.totalCooks += 1

    def parent(self, level: int = 1) -> "OP | None":
        result: "OP | None" = self
        for _ in range(level):
            result = getattr(result, "_parent", None)
            if result is None:
                return None
        return result

    @property
    def path(self) -> str:
        parts: list[str] = []
        current: "OP | None" = self
        while current is not None:
            parts.append(current.name)
            current = current._parent
        return "/" + "/".join(reversed(parts))

    def destroy(self) -> None:
        """Remove this operator and its children from the mock network."""
        for child in list(self.children.values()):
            child.destroy()
        if self._parent is not None:
            self._parent.children.pop(self.name, None)
        self._parent = None
        self.dock = None

    def relativePath(self, target: "OP") -> str:
        parent = self.parent()
        start = parent.path if parent is not None else self.path
        return posixpath.relpath(target.path, start=start)

    def op(self, name: str) -> "OP | None":
        if not isinstance(name, str) or not name:
            return None
        current: "OP | None" = self
        if name.startswith("/"):
            # Absolute paths resolve from the top of this operator's network.
            top = self
            while top._parent is not None:
                top = top._parent
            if name.rstrip("/") == top.path:
                return top
            prefix = top.path.rstrip("/") + "/"
            if not name.startswith(prefix):
                return None
            current, name = top, name[len(prefix):]
        elif "/" not in name and name not in {".", ".."}:
            return self.children.get(name)
        # Relative paths (``a/b/c``, ``../x``, ``./y``) resolve like TD's OP.op().
        for part in name.split("/"):
            if current is None:
                return None
            if part in {"", "."}:
                continue
            current = current._parent if part == ".." else current.children.get(part)
        return current


class COMP(OP):
    family = "COMP"

    def __init__(self, name: str = "comp") -> None:
        super().__init__(name)
        self.par = _Namespace()
        self.parGroup = _Namespace()
        self.seq = _Namespace()
        self.pages = PageCollection()
        self.customPages = PageCollection()
        self.customPars: list[Par] = []
        self.customParGroups: list[ParGroup] = []
        self.currentPage: Page | None = None
        self.storage: dict[str, Any] = {}
        self.storage_startup: dict[str, Any] = {}
        # Plain list -- unlike real TD, setting `.par.clone`/`.par.enablecloning`
        # on another mock COMP does NOT update this automatically. Tests that
        # simulate an armed clone must set both the clone's par.clone/
        # par.enablecloning AND append it to the master's `.clones` by hand.
        self.clones: list["COMP"] = []

    def appendCustomPage(self, name: str) -> Page:
        page = Page(self, name)
        self.pages.append(page)
        self.customPages.append(page)
        self.currentPage = page
        return page

    def create(self, op_type, name: str) -> OP:
        type_name = getattr(op_type, "__name__", str(op_type))
        if "parameterexecute" in type_name.lower():
            child = DAT(name)
            child.type = "parameterexecuteDAT"
            for par_name in (
                "active",
                "op",
                "ops",
                "pars",
                "valuechange",
                "pulse",
                "onpulse",
                "valueschanged",
                "custom",
                "builtin",
            ):
                child.par.add(par_name, Par(par_name, False, owner=self))
        elif "parameterdat" in type_name.lower():
            child = DAT(name)
            child.type = "parameterDAT"
            for par_name in (
                "active", "ops", "parameters", "pages", "value", "basename",
                "custom", "builtin", "page", "pargroupname", "sequence", "blockindex",
                "numblocks", "style", "eval", "constant", "expression", "export",
                "bind", "mode", "menuindex",
            ):
                child.par.add(par_name, Par(par_name, False, owner=self))
        elif "chopexecute" in type_name.lower():
            child = DAT(name)
            child.type = "chopexecuteDAT"
            for par_name in (
                "active",
                "chop",
                "chops",
                "channel",
                "offtoon",
                "whileon",
                "ontooff",
                "whileoff",
                "valuechange",
            ):
                child.par.add(par_name, Par(par_name, False, owner=self))
        elif "datexecute" in type_name.lower():
            child = DAT(name)
            child.type = "datexecuteDAT"
            for par_name in ("active", "dat", "dats", "tablechange", "rowchange", "colchange", "cellchange", "sizechange"):
                child.par.add(par_name, Par(par_name, False, owner=self))
        elif "keyboardin" in type_name.lower():
            child = DAT(name)
            child.type = "keyboardinDAT"
            for par_name in ("active", "shortcuts", "callbacks"):
                child.par.add(par_name, Par(par_name, False, owner=self))
        elif "text" in type_name.lower():
            child = DAT(name)
            child.type = "textDAT"
        elif type_name.lower().endswith("dat"):
            child = DAT(name)
            child.type = type_name
        elif "comp" in type_name.lower():
            child = COMP(name)
            child.type = type_name
        else:
            child = OP(name)
            child.type = type_name
        child._parent = self
        self.children[name] = child
        return child

    def pars(self, pattern: str = "*") -> list[Par]:
        return [par for par in self.customPars if fnmatch(par.name, pattern)]

    def store(self, key: str, value: Any) -> None:
        self.storage[key] = value

    def storeStartupValue(self, key: str, value: Any) -> None:
        self.storage_startup[key] = value

    def fetch(self, key: str, default: Any = None, search: bool = True) -> Any:
        return self.storage.get(key, default)

    def savedStorage(self) -> dict[str, Any]:
        """Mock only: the storage a .toe/.tox save and reload restores (see ``saved_storage``)."""
        return saved_storage(self)

    def _register_par(self, par: Par) -> None:
        self.par.add(par.name, par)
        self.parGroup.add(par.parGroup.name, par.parGroup)
        if par.parGroup not in self.customParGroups:
            self.customParGroups.append(par.parGroup)
        if par not in self.customPars:
            self.customPars.append(par)

    def _rename_par(self, par: Par, name: str) -> None:
        if par.name == name:
            return
        self.par.remove(par.name)
        par.name = name
        self.par.add(name, par)

    def _unregister_group(self, group: ParGroup) -> None:
        self.parGroup.remove(group.name)
        if group in self.customParGroups:
            self.customParGroups.remove(group)
        for par in list(group):
            self.par.remove(par.name)
            if par in self.customPars:
                self.customPars.remove(par)
            if par in par.page.pars:
                par.page.pars.remove(par)


class TOP(OP):
    family = "TOP"


class CHOP(OP):
    family = "CHOP"


@dataclass
class Cell:
    val: str

    def __str__(self) -> str:
        return self.val


class DAT(OP):
    family = "DAT"

    def __init__(self, name: str = "dat") -> None:
        super().__init__(name)
        self.text = ""
        self._rows: list[list[str]] = []

    # Minimal Table DAT surface used by td_tools.presets.TableAdapter.
    @property
    def numRows(self) -> int:
        return len(self._rows)

    @property
    def numCols(self) -> int:
        return max((len(row) for row in self._rows), default=0)

    def rows(self) -> list[list[Cell]]:
        return [[Cell(str(value)) for value in row] for row in self._rows]

    def clear(self) -> None:
        self._rows = []

    def appendRow(self, values: Iterable[Any]) -> int:
        self._rows.append([str(value) for value in values])
        return len(self._rows) - 1


_root = COMP("/")
me: COMP | None = None
iop = _Namespace()
project = _Namespace()
ui = _Namespace()


# -- storage persistence ---------------------------------------------------------
#
# TD 2025.33230 (task 0051 live probes, .tox save + loadTox): startup values are
# saved apart from the storage dictionary and always come back. Every other key
# is pickled as ONE blob. Pickling an extension instance succeeds, but its class
# lives in a DAT module ("/project1/owner/OwnerExt") that is not importable while
# a file loads, so unpickling fails and TD drops the whole blob: the COMP
# reloads with its startup values only. ``saved_storage`` reproduces that.

_NATIVE_REFERENCES: "weakref.WeakValueDictionary[int, Any]" = weakref.WeakValueDictionary()


def _native_reference(key: int) -> Any:
    return _NATIVE_REFERENCES.get(key)


def _importable_while_loading(module: str) -> bool:
    """True for the standard library, td_tools and installed packages.

    Everything else is project code. In TD that is an extension class defined
    in a DAT; in unit tests the test modules stand in for those DATs.
    """
    top = module.split(".", 1)[0]
    if top in sys.stdlib_module_names or top in {"builtins", "td_tools"}:
        return True
    path = str(getattr(sys.modules.get(module), "__file__", "") or "")
    return "site-packages" in path or "dist-packages" in path


class _StoragePickler(pickle.Pickler):
    def reducer_override(self, obj: Any) -> Any:
        # TD pickles operators and parameters; the mock keeps its stand-ins as
        # in-process references instead of pickling their object graphs.
        if isinstance(obj, (OP, Par, ParGroup, Page, Sequence, SequenceBlock)):
            _NATIVE_REFERENCES[id(obj)] = obj
            return _native_reference, (id(obj),)
        return NotImplemented


class _StorageUnpickler(pickle.Unpickler):
    def find_class(self, module: str, name: str) -> Any:
        if not _importable_while_loading(module):
            raise pickle.UnpicklingError(
                f"{module}.{name} is project code, not importable while a file loads"
            )
        return super().find_class(module, name)


def _reload_blob(values: dict[str, Any]) -> dict[str, Any]:
    try:
        buffer = io.BytesIO()
        _StoragePickler(buffer).dump(values)
        buffer.seek(0)
        return _StorageUnpickler(buffer).load()
    except Exception:
        return {}


def saved_storage(owner: Any) -> dict[str, Any]:
    """The storage dictionary ``owner`` would have after a save and reload.

    Keys with a startup value come back as that value, also when the rest is
    lost. All other keys round-trip as one pickled blob; a value that cannot be
    pickled, or whose class is project code (an instance of an extension class,
    see ``_importable_while_loading``), loses the whole blob, as in TD. Store an
    extension instance only together with ``storeStartupValue(key, None)``.
    Mock-only helper; not a TD API.
    """
    storage = dict(getattr(owner, "storage", {}))
    startup = dict(getattr(owner, "storage_startup", {}))
    restored = _reload_blob({key: value for key, value in storage.items() if key not in startup})
    restored.update(_reload_blob(startup))
    return restored


def op(path: str) -> OP | None:
    if path in {"/", ""}:
        return _root
    return _root.op(path.strip("/"))


def parent(level: int = 1) -> COMP:
    return _root


def debug(*args: Any, **kwargs: Any) -> None:
    print(*args, **kwargs)


def run(*args: Any, **kwargs: Any) -> None:
    return None


class _Tdu:
    @staticmethod
    def match(patterns: str, values: Iterable[str]) -> bool:
        pats = [pat for pat in patterns.split() if pat]
        return any(fnmatch(value, pat) for pat in pats for value in values)


tdu = _Tdu()


class _TDF:
    pass


TDF = _TDF()


class _DependDict(dict):
    def setItem(self, key: Any, value: Any, raw: bool = False) -> None:
        self[key] = value

    def getRaw(self) -> dict[Any, Any]:
        return dict(self)

    def getDependency(self, key: Any) -> Any:
        return self[key]


class _TDStoreTools:
    DependDict = _DependDict


TDStoreTools = _TDStoreTools()
