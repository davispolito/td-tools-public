"""YAML project configuration for TouchDesigner extensions, plus a state layer.

``config.yaml`` is hand-authored and only ever read (``load_yaml_config``,
``apply_config``, ``project_config``). Settings that td-tools *writes*, such as
each preset owner's last preset, live in ``config.state.yaml`` beside it: one
top-level section per mode (``vars.mode`` after ``${VAR}`` substitution;
``default`` when unset), each holding ``project:`` settings and ``ops:``
settings keyed by operator path. The module-level state API needs no COMP and
no initialization order; it resolves files from ``project.folder``.
"""

from __future__ import annotations

import copy
import os
import re
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any

from .call_debug import trace_public_call, trace_public_class

try:
    import yaml  # type: ignore
    _YAML_AVAILABLE = True
except ImportError:
    _YAML_AVAILABLE = False

try:
    from td import run  # type: ignore
except ImportError:
    from .td_mock import run

try:
    from td import debug  # type: ignore
except ImportError:
    from .td_mock import debug

from .base import BaseEXT


def _substitute_env_vars(value: Any, env: dict[str, str]) -> Any:
    """Recursively substitute ${VAR} patterns using the provided env dict."""
    if isinstance(value, str):
        return re.sub(r'\$\{([^}]+)\}', lambda m: env.get(m.group(1), m.group(0)), value)
    if isinstance(value, dict):
        return {k: _substitute_env_vars(v, env) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute_env_vars(item, env) for item in value]
    return value


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge override into base, returning a new dict. Does not mutate inputs."""
    result: dict[str, Any] = dict(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


@trace_public_call("config.load_yaml_config")
def load_yaml_config(
    path: str | Path,
    *,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Load a TD project config.yaml and return the merged config dict.

    Steps:
    1. Parse YAML from disk.
    2. Substitute ${VAR} patterns using os.environ overlaid with env.
    3. Deep-merge ``default:`` with the active environment section
       (resolved from ``vars.mode``).

    Args:
        path: Path to config.yaml.
        env: Optional env var overrides layered on top of os.environ.

    Returns:
        Merged config dict ready to pass to apply_config().

    Raises:
        ImportError: If PyYAML is not installed (``pip install pyyaml``).
        FileNotFoundError: If the config file does not exist.
    """
    if not _YAML_AVAILABLE:
        raise ImportError(
            "PyYAML is required for load_yaml_config. "
            "Install with: pip install pyyaml"
        )

    effective_env: dict[str, str] = {**os.environ, **(env or {})}

    raw = Path(path).read_text(encoding="utf-8")
    data: dict[str, Any] = yaml.safe_load(raw) or {}
    data = _substitute_env_vars(data, effective_env)

    default: dict[str, Any] = data.get("default") or {}
    mode: str = str((data.get("vars") or {}).get("mode", ""))
    env_section: dict[str, Any] = data.get(mode) or {} if mode else {}

    merged = _deep_merge(default, env_section)
    merged["_mode"] = mode
    return merged


@trace_public_call("config.apply_config")
def apply_config(
    config: dict[str, Any],
    *,
    op_fn: Any = None,
    project: Any = None,
    ui: Any = None,
) -> None:
    """Apply a merged config dict to the TouchDesigner runtime.

    Handles three config sections:
    - ``td``: sets attributes on project/ui objects
    - ``vars``: stores key/value pairs on the root op (``op('/')``)
    - ``ops``: sets parameter values on named ops

    Args:
        config: Merged config from load_yaml_config().
        op_fn: Callable resolving an op path string to an op object.
               Defaults to TD's built-in op(), falling back to td_mock.
        project: TD project object. Defaults to TD's project or td_mock.
        ui: TD ui object. Defaults to TD's ui or td_mock.
    """
    if op_fn is None or project is None or ui is None:
        try:
            import td as _td  # type: ignore
            op_fn = op_fn if op_fn is not None else _td.op
            project = project if project is not None else _td.project
            ui = ui if ui is not None else _td.ui
        except (ImportError, ModuleNotFoundError):
            from . import td_mock as _mock
            op_fn = op_fn if op_fn is not None else _mock.op
            project = project if project is not None else _mock.project
            ui = ui if ui is not None else _mock.ui

    td_section: dict[str, Any] = config.get("td") or {}
    for key, val in (td_section.get("project") or {}).items():
        try:
            setattr(project, key, val)
        except Exception:
            pass
    for key, val in (td_section.get("ui") or {}).items():
        try:
            setattr(ui, key, val)
        except Exception:
            pass

    root = op_fn("/")
    if root is not None:
        for key, val in (config.get("vars") or {}).items():
            root.store(key, val)

    for path, spec in (config.get("ops") or {}).items():
        target = op_fn(path)
        if target is None:
            continue
        for par_name, par_spec in (spec.get("par") or {}).items():
            par = getattr(target.par, par_name, None)
            if par is None:
                continue
            if isinstance(par_spec, dict):
                if "val" in par_spec:
                    par.val = par_spec["val"]
                if "expr" in par_spec:
                    par.expr = par_spec["expr"]
            else:
                par.val = par_spec


# -- state layer (task 0052) -----------------------------------------------------

CONFIG_FILENAME = "config.yaml"
STATE_FILENAME = "config.state.yaml"
DEFAULT_MODE = "default"
STATE_HEADER = (
    "# Machine-written by td_tools.config (set_op_state / set_project_state).\n"
    "# Hand-authored settings belong in config.yaml. Top-level sections are modes\n"
    "# (vars.mode in config.yaml; 'default' when unset); each holds project: and ops:.\n"
)
_PLACEHOLDER = re.compile(r"\$\{[^}]*\}")
_LOCK_ATTEMPTS = 20
_LOCK_INTERVAL = 0.01

_state_path_override: Path | None = None
# path -> ((inode, mtime_ns, size), parsed data); None signature = file absent.
_yaml_cache: dict[str, tuple[tuple[int, int, int] | None, Any]] = {}


class ConfigStateError(Exception):
    """The state file or config.yaml cannot be resolved, read or written."""


def _project_folder() -> Path | None:
    """``project.folder`` in TouchDesigner, ``td_mock.project.folder`` outside."""
    try:
        import td as _td  # type: ignore
        folder = getattr(getattr(_td, "project", None), "folder", None)
    except (ImportError, ModuleNotFoundError):
        from . import td_mock as _mock
        folder = getattr(_mock.project, "folder", None)
    return Path(str(folder)) if folder else None


def _config_file() -> Path | None:
    folder = _project_folder()
    return folder / CONFIG_FILENAME if folder is not None else None


def _clear_caches() -> None:
    """Forget every cached config.yaml/state read; the next read goes to disk."""
    _yaml_cache.clear()


def _signature(stat: os.stat_result) -> tuple[int, int, int]:
    return (stat.st_ino, stat.st_mtime_ns, stat.st_size)


def _read_yaml_cached(path: Path) -> Any:
    """Parsed YAML of ``path`` (``None`` when absent), cached by inode/mtime/size."""
    key = str(path)
    try:
        current = _signature(os.stat(path))
    except FileNotFoundError:
        _yaml_cache[key] = (None, None)
        return None
    except OSError as exc:
        raise ConfigStateError(f"Cannot read {path}: {exc}") from exc
    cached = _yaml_cache.get(key)
    if cached is not None and cached[0] == current:
        return cached[1]
    if not _YAML_AVAILABLE:
        raise ConfigStateError(f"PyYAML is required to read {path.name} (pip install pyyaml)")
    try:
        with open(path, "rb") as handle:
            signature = _signature(os.fstat(handle.fileno()))
            raw = handle.read()
    except FileNotFoundError:
        _yaml_cache[key] = (None, None)
        return None
    except OSError as exc:
        raise ConfigStateError(f"Cannot read {path}: {exc}") from exc
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise ConfigStateError(f"{path.name} is not valid YAML: {exc}") from exc
    _yaml_cache[key] = (signature, data)
    return data


def _resolve_mode(data: Any) -> str:
    """The active mode from parsed config.yaml data, ``default`` when unset.

    ``vars.mode`` after ``${VAR}`` substitution from ``os.environ``, exactly as
    ``load_yaml_config`` resolves it, except that an empty value or one still
    holding an unresolved ``${VAR}`` placeholder (``MODE`` unset) is ``default``.
    """
    variables = data.get("vars") if isinstance(data, dict) else None
    raw = variables.get("mode") if isinstance(variables, dict) else None
    if raw is None:
        return DEFAULT_MODE
    mode = str(_substitute_env_vars(raw, dict(os.environ))).strip()
    if not mode or _PLACEHOLDER.search(mode):
        return DEFAULT_MODE
    return mode


@trace_public_call("config.current_mode")
def current_mode() -> str:
    """Return the active mode that keys the state file.

    Read from ``project.folder/config.yaml`` on every call (cached by file
    mtime): ``vars.mode`` after ``${VAR}`` substitution. Returns ``"default"``
    when there is no project folder, no config.yaml, no ``vars.mode``, or the
    value is empty or an unresolved placeholder (``${MODE}`` with MODE unset).

    Raises:
        ConfigStateError: config.yaml exists but cannot be read or parsed.
    """
    path = _config_file()
    if path is None:
        return DEFAULT_MODE
    return _resolve_mode(_read_yaml_cached(path))


@trace_public_call("config.project_config")
def project_config() -> dict[str, Any]:
    """Return config.yaml merged for the active mode, without a config COMP.

    ``default:`` deep-merged with the section named by ``current_mode()``, after
    ``${VAR}`` substitution, like ``load_yaml_config``. Empty when there is no
    project folder or no config.yaml. Cached by file mtime; never applies
    anything to the runtime.

    Raises:
        ConfigStateError: config.yaml exists but cannot be read or parsed.
    """
    path = _config_file()
    if path is None:
        return {}
    data = _read_yaml_cached(path)
    if not isinstance(data, dict):
        return {}
    data = _substitute_env_vars(data, dict(os.environ))
    mode = _resolve_mode(data)
    default = data.get("default") if isinstance(data.get("default"), dict) else {}
    section = data.get(mode) if mode != DEFAULT_MODE and isinstance(data.get(mode), dict) else {}
    return copy.deepcopy(_deep_merge(default, section))


@trace_public_call("config.state_path")
def state_path() -> Path | None:
    """Return the state file path, or ``None`` when it cannot be resolved.

    ``project.folder/config.state.yaml`` unless ``set_state_path`` overrode it.
    A relative override resolves from the project folder.
    """
    override = _state_path_override
    if override is not None:
        if override.is_absolute():
            return override
        folder = _project_folder()
        return folder / override if folder is not None else override.resolve()
    folder = _project_folder()
    return folder / STATE_FILENAME if folder is not None else None


@trace_public_call("config.set_state_path")
def set_state_path(path: str | os.PathLike[str] | None) -> None:
    """Override the state file for this process; ``None`` restores the default."""
    global _state_path_override
    _state_path_override = Path(path).expanduser() if path is not None else None
    _clear_caches()


def _require_state_path() -> Path:
    path = state_path()
    if path is None:
        raise ConfigStateError(f"no project folder to hold {STATE_FILENAME}")
    if not _YAML_AVAILABLE:
        raise ConfigStateError(f"PyYAML is required for {STATE_FILENAME} (pip install pyyaml)")
    return path


def _validate_state(data: Any, path: Path) -> dict[str, Any]:
    """Check the state layout: modes -> {project: {...}, ops: {path: {...}}}."""
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigStateError(f"{path.name} must be a mapping of mode sections")
    for mode, section in data.items():
        if section is None:
            continue
        if not isinstance(section, dict):
            raise ConfigStateError(f"{path.name}: mode section {mode!r} must be a mapping")
        for name in ("project", "ops"):
            value = section.get(name)
            if value is not None and not isinstance(value, dict):
                raise ConfigStateError(f"{path.name}: {mode}.{name} must be a mapping")
        for op_path, entry in (section.get("ops") or {}).items():
            if entry is not None and not isinstance(entry, dict):
                raise ConfigStateError(f"{path.name}: {mode}.ops.{op_path} must be a mapping")
    return data


def _load_state() -> dict[str, Any]:
    path = _require_state_path()
    return _validate_state(_read_yaml_cached(path), path)


def _state_mode(mode: str | None) -> str:
    if mode is None:
        return current_mode()
    if not isinstance(mode, str) or not mode.strip():
        raise ValueError("mode must be a nonempty string")
    return mode.strip()


def _op_key(op_or_path: Any) -> str:
    """The ``ops:`` key for an operator or path: its absolute path string."""
    path = op_or_path if isinstance(op_or_path, str) else getattr(op_or_path, "path", None)
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError(f"expected an operator or an absolute operator path, got {op_or_path!r}")
    return path


def _state_key(key: Any) -> str:
    if not isinstance(key, str) or not key:
        raise ValueError("state key must be a nonempty string")
    return key


def _plain(value: Any, where: str) -> Any:
    """Copy ``value`` as YAML-safe plain data (tuples become lists) or raise TypeError."""
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, (list, tuple)):
        return [_plain(item, where) for item in value]
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"{where}: mapping keys must be strings, got {key!r}")
            result[key] = _plain(item, where)
        return result
    raise TypeError(f"{where}: {type(value).__name__} is not plain YAML data")


def _section(data: dict[str, Any], mode: str, name: str) -> dict[str, Any]:
    section = data.get(mode)
    if not isinstance(section, dict):
        section = data[mode] = {}
    table = section.get(name)
    if not isinstance(table, dict):
        table = section[name] = {}
    return table


@contextmanager
def _state_lock(lock: IO[bytes], path: Path) -> Iterator[None]:
    """Hold the state writer lock (``fcntl``/``msvcrt``, same scheme as PresetLibrary).

    Nonblocking attempts are retried for about 0.2 s before giving up.
    """
    try:
        import fcntl
    except ImportError:  # Windows
        import msvcrt

        for attempt in range(_LOCK_ATTEMPTS):
            try:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as exc:
                if attempt == _LOCK_ATTEMPTS - 1:
                    raise ConfigStateError(f"Another writer is updating {path.name}") from exc
                time.sleep(_LOCK_INTERVAL)
        try:
            yield
        finally:
            try:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        return
    for attempt in range(_LOCK_ATTEMPTS):
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError as exc:
            if attempt == _LOCK_ATTEMPTS - 1:
                raise ConfigStateError(f"Another writer is updating {path.name}") from exc
            time.sleep(_LOCK_INTERVAL)
    yield
    # Closing the lock file releases flock; a process exit releases it as well.


def _encode_state(data: dict[str, Any]) -> bytes:
    body = yaml.safe_dump(data, default_flow_style=False, sort_keys=True, allow_unicode=True) if data else ""
    return (STATE_HEADER + body).encode("utf-8")


def _fsync_directory(directory: Path) -> None:
    if os.name == "nt":
        return
    try:
        descriptor = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _update_state(mutate: Callable[[dict[str, Any]], None]) -> bool:
    """Apply ``mutate`` to the on-disk state under the writer lock; True if written.

    The file is re-read inside the lock (never from the cache), so concurrent
    writers of other keys are preserved. A file that does not parse is never
    overwritten. The new content is staged to a temp file beside it, read back,
    then moved into place with ``os.replace``. Nothing is written when the
    mutation changes nothing.
    """
    path = _require_state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_name(f".{path.name}.lock")
        # Keep the lock inode: deleting it permits concurrent locks on different inodes.
        with lock_path.open("a+b") as lock, _state_lock(lock, path):
            try:
                with open(path, "rb") as handle:
                    raw: bytes | None = handle.read()
            except FileNotFoundError:
                raw = None
            if raw is None:
                current: dict[str, Any] = {}
            else:
                try:
                    parsed = yaml.safe_load(raw.decode("utf-8"))
                except (yaml.YAMLError, UnicodeDecodeError) as exc:
                    raise ConfigStateError(f"{path.name} is not valid YAML; not overwriting it: {exc}") from exc
                current = _validate_state(parsed, path)
            updated = copy.deepcopy(current)
            mutate(updated)
            if updated == current:
                return False
            payload = _encode_state(updated)
            descriptor, filename = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
            temporary: Path | None = Path(filename)
            try:
                with os.fdopen(descriptor, "wb") as output:
                    output.write(payload)
                    output.flush()
                    os.fsync(output.fileno())
                readback = temporary.read_bytes()
                if readback != payload or (yaml.safe_load(readback.decode("utf-8")) or {}) != updated:
                    raise ConfigStateError(f"Staged {path.name} read-back did not match")
                os.replace(temporary, path)
                temporary = None
            finally:
                if temporary is not None:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        pass
            _yaml_cache[str(path)] = (_signature(os.stat(path)), copy.deepcopy(updated))
            _fsync_directory(path.parent)
            return True
    except OSError as exc:
        raise ConfigStateError(f"Cannot write {path}: {exc}") from exc


@trace_public_call("config.get_op_state")
def get_op_state(op_or_path: Any, key: str, default: Any = None, *, mode: str | None = None) -> Any:
    """Return the ``key`` setting stored for one operator in the active mode.

    ``op_or_path`` is an operator (its ``path`` is used) or an absolute path.
    Returns a copy of the stored value (``None`` when stored as null) or
    ``default`` when the key is absent. ``mode`` reads another mode's section.

    Raises:
        ConfigStateError: no project folder, no PyYAML, or an unreadable file.
    """
    path_key, name = _op_key(op_or_path), _state_key(key)
    section = _load_state().get(_state_mode(mode)) or {}
    entry = (section.get("ops") or {}).get(path_key) or {}
    return copy.deepcopy(entry[name]) if name in entry else default


@trace_public_call("config.set_op_state")
def set_op_state(op_or_path: Any, key: str, value: Any, *, mode: str | None = None) -> bool:
    """Store ``value`` (plain YAML data) as the ``key`` setting of one operator.

    Written to the active mode's ``ops:`` section; ``None`` is stored as an
    explicit null. Returns True when the file changed. config.yaml is never
    written.

    Raises:
        ConfigStateError: the state file cannot be resolved, read or written.
        TypeError: ``value`` is not plain YAML data.
    """
    return set_op_states([(op_or_path, key, value)], mode=mode)


@trace_public_call("config.set_op_states")
def set_op_states(items: Iterable[tuple[Any, str, Any]], *, mode: str | None = None) -> bool:
    """Store several ``(op_or_path, key, value)`` settings in one locked write.

    Same rules as ``set_op_state``; all items land in the same mode section.
    Returns True when the file changed.
    """
    changes = [(_op_key(target), _state_key(key), _plain(value, f"{target!r}.{key}"))
               for target, key, value in items]
    if not changes:
        return False
    active = _state_mode(mode)

    def mutate(data: dict[str, Any]) -> None:
        ops = _section(data, active, "ops")
        for path_key, name, value in changes:
            entry = ops.get(path_key)
            if not isinstance(entry, dict):
                entry = ops[path_key] = {}
            entry[name] = value

    return _update_state(mutate)


@trace_public_call("config.get_project_state")
def get_project_state(key: str, default: Any = None, *, mode: str | None = None) -> Any:
    """Return the project-wide ``key`` setting of the active mode, or ``default``."""
    name = _state_key(key)
    section = _load_state().get(_state_mode(mode)) or {}
    table = section.get("project") or {}
    return copy.deepcopy(table[name]) if name in table else default


@trace_public_call("config.set_project_state")
def set_project_state(key: str, value: Any, *, mode: str | None = None) -> bool:
    """Store a project-wide ``key`` setting for the active mode; True when written."""
    name = _state_key(key)
    plain = _plain(value, f"project.{name}")
    active = _state_mode(mode)

    def mutate(data: dict[str, Any]) -> None:
        _section(data, active, "project")[name] = plain

    return _update_state(mutate)


@trace_public_class
class ConfigLoaderEXT(BaseEXT):
    """BaseEXT subclass that loads and applies a project config.yaml.

    Usage in a TD extension DAT::

        from td_tools.config import ConfigLoaderEXT

        class MyConfigEXT(ConfigLoaderEXT):
            pass

    Or use directly::

        ext = ConfigLoaderEXT(ownerComp)

    Call ``ownerComp.ext.ConfigLoaderEXT.Reload()`` to reload the config at
    runtime, or pulse a custom Reload parameter wired to ``onParReload``.

    The state layer is promoted too (``CurrentMode``, ``StatePath``,
    ``GetOpState``, ``SetOpState``, ``GetProjectState``, ``SetProjectState``).
    They call the module functions, which work without this COMP; ``Reload``
    drops the cached config/state reads, so a changed mode is picked up.

    **VS Code Setup (opt-in).** Unless ``vscode_controls=False``, init adds a
    ``VS Code`` page with a ``Vscodesetup`` toggle (default off), a
    ``Vscoderefresh`` pulse and a read-only ``Vscodestatus``. The page needs
    parameter callbacks, so init also creates BaseEXT's generated callback
    package inside this COMP (``tdtools_callbacks``); pass
    ``vscode_controls=False`` to keep a project exactly as before. With the
    toggle off nothing is generated and nothing is written. Turning it on, a
    ``Reload``, a reinit and the refresh pulse each run :meth:`SetupVSCode`
    (idempotent: unchanged files are not rewritten). Turning it off stops the
    refreshing and leaves existing files in place; td-tools never deletes the
    workspace, ``typings/`` or stubs, never edits extension source and never
    installs packages.
    """

    VSCODE_PAGE = "VS Code"

    def __init__(
        self,
        ownerComp,
        config_path: str | Path | None = None,
        *,
        vscode_controls: bool = True,
    ) -> None:
        self.ownerComp = ownerComp
        self._config_path = Path(config_path) if config_path is not None else None
        self._config: dict[str, Any] = {}
        self._vscode_controls = vscode_controls
        self._ensureVscodeControls()
        # During native construction the watched COMP is still cooking.
        # Install the watchers after initialization to avoid a dependency loop.
        super().__init__(ownerComp, defer_ready=False)
        run("args[0].postInit()", self, delayFrames=1)

    def onInitTD(self) -> None:
        run("args[0].postInit()", self, delayFrames=5)

    def postInit(self) -> None:
        self._initBaseEXT()
        self.Reload()

    def _initBaseEXT(self) -> None:
        """Run BaseEXT init with callbacks only when the VS Code controls exist."""
        if self._vscode_controls:
            super().__init__(
                self.ownerComp,
                defer_ready=False,
                par_callback_on=True,
                except_callbacks=["Vscodestatus"],
                callback_dat_mode="package",
            )
        else:
            super().__init__(self.ownerComp, defer_ready=False)

    def _ensureVscodeControls(self) -> None:
        """Create the VS Code page and parameters; existing ones are left alone."""
        if not self._vscode_controls:
            return
        from .parhelper import ParTemplate

        owner = self.ownerComp
        page = next((p for p in owner.customPages if p.name == self.VSCODE_PAGE), None)
        if page is None:
            page = owner.appendCustomPage(self.VSCODE_PAGE)
        ParTemplate(
            "Vscodesetup",
            par_type="Toggle",
            label="VS Code Setup",
            default=0,
            help=(
                "Opt in to editor completion: writes the project .code-workspace, typings/ and "
                "extension stubs. Off by default; nothing is written while off. Turning it off "
                "stops refreshing and leaves existing files in place."
            ),
        ).createPar(page)
        ParTemplate(
            "Vscoderefresh",
            par_type="Pulse",
            label="Refresh VS Code Setup",
            help=(
                "Run the VS Code setup again now, for example after adding custom parameters. "
                "Does nothing while VS Code Setup is off."
            ),
        ).createPar(page)
        ParTemplate(
            "Vscodestatus",
            par_type="Str",
            label="VS Code Status",
            default="",
            readOnly=True,
            help=(
                "Result of the last VS Code setup run, including how many manual steps remain. "
                "The full report is in the Textport and in storage key 'vscode_setup'."
            ),
        ).createPar(page)

    def onParVscodesetup(self, val) -> None:
        """Toggle callback: enabling runs the setup, disabling stops refreshing."""
        if val:
            self.SetupVSCode()
        else:
            self._reportVSCode("VS Code Setup is off; existing workspace, typings and stubs were left in place.")

    def onParVscoderefresh(self) -> None:
        """Refresh pulse: run the setup again while the toggle is on."""
        self._refreshVSCodeIfEnabled()

    def SetupVSCode(self, *, dry_run: bool = False):
        """Run the VS Code setup now, whatever the toggle says; return the report.

        Resolves TD's interpreter and the project environment, refreshes
        ``typings/`` and the stubs of every BaseEXT extension at or below this
        COMP's parent, and updates ``<project>.code-workspace``
        (:func:`td_tools.devtools.setup_vscode`). ``dry_run=True`` writes
        nothing. Returns the :class:`~td_tools.devtools.SetupReport`, or None
        when setup could not start (the reason goes to ``Vscodestatus``).
        """
        from . import devtools

        try:
            report = devtools.setup_vscode(
                _project_folder(),
                scope=self.ownerComp.parent(),
                dry_run=dry_run,
            )
        except Exception as exc:
            self._reportVSCode(f"VS Code Setup failed: {type(exc).__name__}: {exc}")
            return None
        # Setup diagnostics can contain absolute paths from this machine.
        self.ownerComp.storeStartupValue("vscode_setup", None)
        self.ownerComp.store("vscode_setup", report.summary())
        debug(report.summary())
        self._reportVSCode(self._vscodeStatusText(report))
        return report

    @staticmethod
    def _vscodeStatusText(report) -> str:
        prefix = "Preview: " if report.dry_run else ""
        if not report.ok:
            state = "needs attention"
        elif report.changed:
            state = "would update" if report.dry_run else "updated"
        else:
            state = "up to date"
        pending = len(report.problems) + len(report.manual_steps)
        suffix = f"; {pending} note(s), see Textport or storage 'vscode_setup'" if pending else ""
        return f"{prefix}{state}{suffix}"

    def _reportVSCode(self, text: str) -> None:
        par = getattr(self.ownerComp.par, "Vscodestatus", None)
        if par is not None:
            par.val = text
        else:
            debug(text)

    def _refreshVSCodeIfEnabled(self) -> None:
        if not self._vscode_controls:
            return
        toggle = getattr(self.ownerComp.par, "Vscodesetup", None)
        if toggle is not None and int(toggle.eval()):
            self.SetupVSCode()

    def Reload(self) -> None:
        """Load config.yaml and apply it to the TD runtime.

        With the VS Code Setup toggle on, also refreshes the editor setup.
        """
        self._loadConfig()
        self._refreshVSCodeIfEnabled()

    def _loadConfig(self) -> None:
        path = self._config_path
        if path is None:
            try:
                from td import project as _project  # type: ignore
                path = Path(_project.folder) / "config.yaml"
            except (ImportError, ModuleNotFoundError):
                debug("ConfigLoaderEXT: no config_path provided and not running in TD")
                return

        try:
            self._config = load_yaml_config(path)
        except ImportError as exc:
            debug(f"ConfigLoaderEXT: {exc}")
            return
        except FileNotFoundError:
            debug(f"ConfigLoaderEXT: config file not found: {path}")
            return

        apply_config(self._config)
        self.ownerComp.store("config", self._config)
        # Mode or files may have changed: the next state read goes to disk.
        _clear_caches()

    def CurrentMode(self) -> str:
        """The mode that keys the state file (``"default"`` when unset)."""
        return current_mode()

    def StatePath(self) -> Path | None:
        """The state file path (``project.folder/config.state.yaml`` by default)."""
        return state_path()

    def GetOpState(self, op_or_path: Any, key: str, default: Any = None, *, mode: str | None = None) -> Any:
        """``get_op_state``: one operator's ``key`` setting in the active mode."""
        return get_op_state(op_or_path, key, default, mode=mode)

    def SetOpState(self, op_or_path: Any, key: str, value: Any, *, mode: str | None = None) -> bool:
        """``set_op_state``: store one operator's ``key`` setting; True when written."""
        return set_op_state(op_or_path, key, value, mode=mode)

    def GetProjectState(self, key: str, default: Any = None, *, mode: str | None = None) -> Any:
        """``get_project_state``: a project-wide setting in the active mode."""
        return get_project_state(key, default, mode=mode)

    def SetProjectState(self, key: str, value: Any, *, mode: str | None = None) -> bool:
        """``set_project_state``: store a project-wide setting; True when written."""
        return set_project_state(key, value, mode=mode)

    @property
    def Config(self) -> dict[str, Any]:
        """Return the last loaded config dict, or empty dict if not yet loaded."""
        return self.ownerComp.fetch("config", {}, search=False)

    @property
    def Mode(self) -> str:
        """Return the active environment mode string (e.g. 'dev', 'production')."""
        return self.Config.get("_mode", "")
