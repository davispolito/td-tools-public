"""Declarative custom parameter helpers.

The parameter-authoring approach is informed by FunctionStore tools'
QuickExt/ExtUtils patterns: https://github.com/function-store/FunctionStore_tools
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .call_debug import trace_public_class

try:
    from td import Par  # type: ignore
except (ImportError, ModuleNotFoundError):
    from .td_mock import Par


class _Omitted:
    def __repr__(self) -> str:
        return '<omitted>'


_OMITTED = _Omitted()


@trace_public_class
@dataclass
class ParTemplate:
    name: str
    par_type: str = "Float"
    label: str | None = None
    default: Any = None
    min: float | None = None
    max: float | None = None
    normMin: float | None = None
    normMax: float | None = None
    clampMin: bool | _Omitted = _OMITTED
    clampMax: bool | _Omitted = _OMITTED
    menuNames: list[str] | _Omitted = _OMITTED
    menuLabels: list[str] | _Omitted = _OMITTED
    size: int = 1
    help: str | None = None
    readOnly: bool | None = None

    def __post_init__(self) -> None:
        self._declared = {name for name in ('clampMin', 'clampMax', 'menuNames', 'menuLabels')
                          if getattr(self, name) is not _OMITTED}
        for name in ('clampMin', 'clampMax'):
            if getattr(self, name) is _OMITTED:
                setattr(self, name, False)
        for name in ('menuNames', 'menuLabels'):
            if getattr(self, name) is _OMITTED:
                setattr(self, name, [])

    def createPar(self, page):
        par, _pars = self._create(page)
        return par

    def createPars(self, page) -> list[Par]:
        """Create a parameter and return its individual Par objects.

        An empty list means the parameter already existed and was left intact.
        """
        _par, pars = self._create(page)
        return pars

    def _create(self, page):
        owner = getattr(page, 'owner', None)
        if owner is not None:
            existing_names = {p.name for p in owner.customPars}
            if self.name in existing_names or getattr(getattr(owner, 'parGroup', None), self.name, None) is not None:
                return None, []
        defaults = self._member_defaults()
        par = self._append(page)
        pars = self._as_par_list(par)
        for index, item in enumerate(pars):
            self._apply_common(item, defaults[index] if len(defaults) > 1 else defaults[0])
        return par, pars

    def ensurePar(self, page: Any) -> Any:
        """Create or refresh declared metadata; return the live Par/ParGroup.

        Omitted fields preserve existing metadata. Existing values, modes and
        routing state are never assigned. Unsafe menu/clamp changes raise before
        any metadata write. Caller owns callback suspension.
        """
        pars = self.ensurePars(page)
        return pars[0] if len(pars) == 1 else pars[0].parGroup

    def ensurePars(self, page: Any) -> list[Par]:
        """Ensure a parameter and return all live members, including existing."""
        defaults = self._member_defaults()
        owner = getattr(page, 'owner', None)
        if owner is None:
            raise TypeError('ensurePars requires a parameter page with an owner')
        # A tuplet is a COMP-wide name, even when it lives on another page.
        existing = [p for p in owner.customPars
                    if getattr(p, 'tupletName', p.parGroup.name) == self.name]
        if not existing:
            # Reject a colliding individual member instead of native replace=True.
            if any(p.name == self.name for p in owner.customPars):
                raise ValueError(f'Parameter name collision: {self.name}')
            return self.createPars(page)
        expected = self._size_for_type()
        if len(existing) != expected:
            raise ValueError(f'Parameter group size mismatch for {self.name}: '
                             f'expected {expected}, found {len(existing)}')
        family = {'rgb': {'rgb', 'rgba'}, 'xy': {'xy', 'xyzw'},
                  'xyz': {'xyz', 'xyzw'}, 'uv': {'uv', 'uvw'},
                  'string': {'str'}}.get(self.par_type.lower(), {self.par_type.lower()})
        if any(str(p.style).lower() not in family for p in existing):
            raise ValueError(f'Parameter style mismatch for {self.name}: declared {self.par_type}, '
                             f'found {existing[0].style}; refusing replacement')
        plans = []
        for i, par in enumerate(existing):
            attrs = {key: getattr(self, key) for key in
                     ('label', 'help', 'min', 'max', 'normMin', 'normMax', 'readOnly')
                     if getattr(self, key) is not None}
            attrs.update({key: getattr(self, key) for key in ('clampMin', 'clampMax') if key in self._declared})
            if self.default is not None:
                attrs['default'] = defaults[i]
            if self.par_type.lower() in ('menu', 'strmenu'):
                if 'menuNames' in self._declared:
                    attrs['menuNames'] = list(self.menuNames)
                    # Explicit names imply corresponding labels unless separately declared.
                    attrs['menuLabels'] = list(self.menuLabels or self.menuNames)
                elif 'menuLabels' in self._declared:
                    attrs['menuLabels'] = list(self.menuLabels)
                names = attrs.get('menuNames', list(par.menuNames))
                labels = attrs.get('menuLabels', list(par.menuLabels))
                if len(labels) != len(names):
                    raise ValueError(f'Menu label count mismatch for {self.name}')
                if self.par_type.lower() == 'menu':
                    current = par.eval()
                    old_names = list(par.menuNames)
                    # Native Menu stores an index. Even a reorder changes current state.
                    if names != old_names and (current not in names or
                            names.index(current) != old_names.index(current)):
                        raise ValueError(f'Menu metadata would change selected item for {par.name}')
                    if 'default' in attrs:
                        default = attrs['default']
                        if (isinstance(default, int) and not 0 <= default < len(names)) or (
                                not isinstance(default, int) and default not in names):
                            raise ValueError(f'Invalid menu default for {par.name}')
            if any(key in attrs for key in ('min', 'max', 'clampMin', 'clampMax')):
                value = par.eval()
                for limit, clamp, compare in (('min', 'clampMin', lambda a, b: a < b),
                                               ('max', 'clampMax', lambda a, b: a > b)):
                    bound = attrs.get(limit, getattr(par, limit))
                    enabled = attrs.get(clamp, getattr(par, clamp))
                    if enabled and bound is not None and compare(value, bound):
                        raise ValueError(f'Metadata would clamp live value for {par.name}')
            if attrs.get('min', getattr(par, 'min', None)) is not None and attrs.get('max', getattr(par, 'max', None)) is not None:
                if attrs.get('min', par.min) > attrs.get('max', par.max):
                    raise ValueError(f'Invalid range for {par.name}')
            plans.append((par, attrs))
        # All members validated first. Never write val/mode/expr/bind/export/page/order.
        for par, attrs in plans:
            # Disable a clamp before reducing its bound; enabling happens last.
            ordered = [(k, v) for k, v in attrs.items() if k in ('clampMin', 'clampMax') and not v]
            ordered += [(k, v) for k, v in attrs.items() if k not in ('clampMin', 'clampMax')]
            ordered += [(k, v) for k, v in attrs.items() if k in ('clampMin', 'clampMax') and v]
            for key, value in ordered:
                if getattr(par, key) != value:
                    setattr(par, key, value)
        return existing

    def _member_defaults(self) -> list[Any]:
        size = self._size_for_type()
        if isinstance(self.default, (tuple, list)):
            if len(self.default) != size:
                raise ValueError(f'Default member count for {self.name}: expected {size}, found {len(self.default)}')
            return list(self.default)
        return [self.default] * size

    @staticmethod
    def _as_par_list(par) -> list[Par]:
        if isinstance(par, Par):
            return [par]
        try:
            return list(par)
        except TypeError:
            return [par]

    def _append(self, page):
        par_type = self.par_type.lower()
        size = self._size_for_type()
        method_names = {
            "sequence": "appendSequence",
            "float": "appendFloat",
            "int": "appendInt",
            "str": "appendStr",
            "string": "appendStr",
            "menu": "appendMenu",
            "strmenu": "appendStrMenu",
            "toggle": "appendToggle",
            "pulse": "appendPulse",
            "momentary": "appendMomentary",
            "xy": "appendXY",
            "xyz": "appendXYZ",
            "xyzw": "appendXYZW",
            "uv": "appendUV",
            "uvw": "appendUVW",
            "rgb": "appendRGB",
            "rgba": "appendRGBA",
            "file": "appendFile",
            "folder": "appendFolder",
            "op": "appendOP",
            "comp": "appendCOMP",
            "chop": "appendCHOP",
            "top": "appendTOP",
            "sop": "appendSOP",
            "dat": "appendDAT",
            "mat": "appendMAT",
        }
        method_name = method_names.get(par_type)
        if method_name and hasattr(page, method_name):
            method = getattr(page, method_name)
            if method_name in {"appendFloat", "appendInt"}:
                return method(self.name, label=self.label, size=size)
            return method(self.name, label=self.label)
        if par_type == "sequence":
            raise ValueError("Sequence parameters require page.appendSequence()")
        if hasattr(page, "appendPar"):
            return page.appendPar(
                self.name,
                label=self.label,
                par_type=self.par_type,
                size=size,
            )
        raise ValueError(f"Unsupported TouchDesigner parameter type: {self.par_type}")

    def _size_for_type(self) -> int:
        type_sizes = {
            "XY": 2,
            "XYZ": 3,
            "XYZW": 4,
            "UV": 2,
            "UVW": 3,
            "RGB": 3,
            "RGBA": 4,
        }
        if not isinstance(self.size, int) or isinstance(self.size, bool) or self.size < 1:
            raise ValueError('Parameter size must be a positive integer')
        fixed = type_sizes.get(self.par_type.upper())
        if fixed is not None and self.size not in (1, fixed):
            raise ValueError(f'{self.par_type} has fixed group size {fixed}')
        if fixed is None and self.par_type.lower() not in ('float', 'int') and self.size != 1:
            raise ValueError(f'{self.par_type} does not accept a sized numeric group')
        return fixed or self.size

    def _apply_common(self, par: Par, default: Any = _OMITTED) -> None:
        # Menu fields must be applied before the default: TD silently drops a
        # `.val` assignment that is not in the par's current menuNames, so a
        # fresh menu par (empty menu) would keep index 0 while `.default`
        # reads back correctly (task 0036).
        if self.par_type.lower() in ("menu", "strmenu"):
            par.menuNames = list(self.menuNames)
            par.menuLabels = list(self.menuLabels or self.menuNames)
        if default is _OMITTED:
            default = self.default
        if default is not None:
            par.val = default
            par.default = default
        if self.min is not None:
            par.min = self.min
        if self.max is not None:
            par.max = self.max
        if self.normMin is not None:
            par.normMin = self.normMin
        elif self.min is not None:
            par.normMin = self.min
        if self.normMax is not None:
            par.normMax = self.normMax
        elif self.max is not None:
            par.normMax = self.max
        par.clampMin = self.clampMin
        par.clampMax = self.clampMax
        if self.help:
            par.help = self.help
        if self.readOnly is not None:
            par.readOnly = self.readOnly


@trace_public_class
@dataclass
class SeqTemplate:
    """Declarative schema for a native TouchDesigner parameter sequence."""

    name: str
    blocks: list[ParTemplate]
    label: str | None = None
    help: str | None = None
    numBlocks: int = 1

    def createPar(self, page):
        if self.numBlocks < 1:
            raise ValueError("Sequence numBlocks must be at least 1")
        owner = getattr(page, "owner", None)
        existing = getattr(getattr(owner, "seq", None), self.name, None) if owner is not None else None
        if existing is not None:
            self._validate_schema(existing)
            return None

        from .sequence import _refuse_if_extension_initializing

        _refuse_if_extension_initializing(owner, "SeqTemplate.createPar")
        header = ParTemplate(
            self.name,
            par_type="Sequence",
            label=self.label,
            help=self.help,
        ).createPar(page)
        sequence = getattr(owner.seq, self.name)
        for block in self.blocks:
            created = block.createPars(page)
            if not created:
                raise RuntimeError(f"Sequence member {block.name!r} was not created")
        sequence.blockSize = len(self.blocks)
        sequence.numBlocks = self.numBlocks
        return header

    def _validate_schema(self, sequence) -> None:
        expected = [self._normalize_suffix(block.name) for block in self.blocks]
        actual = self._schema_suffixes(sequence)
        if actual != expected:
            raise ValueError(
                f"Sequence {self.name!r} schema mismatch: expected {expected!r}, found {actual!r}"
            )

    def _normalize_suffix(self, name: str) -> str:
        if name.lower().startswith(self.name.lower()):
            name = name[len(self.name) :]
        return name.lower()

    def _schema_suffixes(self, sequence) -> list[str]:
        schema = getattr(sequence, "_schema", None)
        if schema is not None:
            return [self._normalize_suffix(member.name) for member in schema[: sequence.blockSize]]
        if getattr(sequence, "numBlocks", 0) < 1:
            return []
        block = sequence[0]
        groups = getattr(block, "parGroup", None)
        try:
            values = list(groups.values())
        except AttributeError:
            try:
                values = list(groups)
            except TypeError:
                values = []
        result: list[str] = []
        seen: set[str] = set()
        prefix = f"{self.name}0".lower()
        for group in values:
            group_name = getattr(group, "name", "")
            normalized = group_name.lower()
            if normalized.startswith(prefix):
                normalized = normalized[len(prefix) :]
            normalized = self._normalize_suffix(normalized)
            if normalized and normalized not in seen:
                seen.add(normalized)
                result.append(normalized)
        return result
