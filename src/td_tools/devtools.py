"""VS Code workspace setup for TouchDesigner projects.

Creates or updates a ``.code-workspace`` file so VS Code with Python/Pylance
uses TouchDesigner's Python interpreter and the project's ``typings/`` folder
(written by :mod:`td_tools.stubs`). Pure standard library, importable and
testable outside TouchDesigner.

Ownership boundary:

- td-tools owns only ``python.defaultInterpreterPath`` and
  ``python.analysis.stubPath``, adds the project folder entry, and appends
  missing ``python.analysis.extraPaths`` entries.
- Every other folder, setting, and existing ``extraPaths`` entry is kept.
- This module never installs packages, downloads typings, launches an editor,
  or syncs DATs. TouchDesigner's environment manager (tdPyEnvManager) keeps
  ownership of side environments; pass their ``site-packages`` folders as
  ``extra_paths``.

:func:`setup_vscode` is the one-call flow behind ConfigLoader's opt-in
``Vscodesetup`` toggle: resolve prerequisites, refresh ``typings/`` and the
extension stubs, update the workspace, and return a :class:`SetupReport` that
lists problems and the manual steps left. It never edits extension source,
global VS Code settings, or files outside the project folder.

Command line (outside TouchDesigner)::

    python -m td_tools.devtools PROJECT_FOLDER --python /path/to/td/python3 \
        [--extra-path PATH ...] [--destination PATH] [--dry-run]
"""

from __future__ import annotations

import argparse
import copy
import difflib
import importlib.util
import json
import os
import re
import sys
import tempfile
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import stubs
from .call_debug import trace_public_call

TDI_MINIMUM_BUILD = 30000  # Derivative documents TDI from TD 2025.30000.
BASE_EXT_STORAGE_KEY = "td_tools_base_ext"
WORKSPACE_SUFFIX = ".code-workspace"
TYPINGS_DIRNAME = "typings"
INTERPRETER_SETTING = "python.defaultInterpreterPath"
STUB_PATH_SETTING = "python.analysis.stubPath"
EXTRA_PATHS_SETTING = "python.analysis.extraPaths"
_WORKSPACE_FOLDER_VARIABLE = "${workspaceFolder}"

PathLike = str | os.PathLike[str]


class WorkspaceError(Exception):
    """The workspace cannot be built or written without losing data."""


@dataclass(frozen=True)
class WorkspaceResult:
    """Outcome of :func:`write_workspace`.

    ``changed`` is True when the document differs from the file on disk.
    ``written`` is True only when the file was actually written (never for a
    dry run). ``diff`` is a unified diff of the file text; empty when unchanged.
    """

    path: Path
    changed: bool
    written: bool
    diff: str


@trace_public_call("devtools.td_python_executable")
def td_python_executable() -> str | None:
    """Return TouchDesigner's ``app.pythonExecutable``, or None outside TD."""
    try:
        import td  # type: ignore
    except (ImportError, ModuleNotFoundError):
        return None
    executable = getattr(getattr(td, "app", None), "pythonExecutable", None)
    return str(executable) if executable else None


@trace_public_call("devtools.workspace_path")
def workspace_path(project_folder: PathLike, *, destination: PathLike | None = None) -> Path:
    """Return the workspace file path for a project.

    With no ``destination``: ``{project_folder}/{folder name}.code-workspace``.
    A ``destination`` ending in ``.code-workspace`` is used as-is. An existing
    directory gets ``{folder name}.code-workspace`` inside it. Anything else
    raises :class:`WorkspaceError`.
    """
    project = _require_project(project_folder)
    default_name = f"{project.name}{WORKSPACE_SUFFIX}"
    if destination is None:
        return project / default_name
    target = Path(destination).expanduser()
    if target.suffix == WORKSPACE_SUFFIX:
        return target.absolute()
    if target.is_dir():
        return target.absolute() / default_name
    raise WorkspaceError(
        f"destination must be an existing folder or end in {WORKSPACE_SUFFIX}: {target}"
    )


@trace_public_call("devtools.workspace_document")
def workspace_document(
    project_folder: PathLike,
    *,
    destination: PathLike | None = None,
    python_path: PathLike | None = None,
    extra_paths: Iterable[PathLike] = (),
    existing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a workspace document merged into ``existing`` (not mutated).

    - ``folders``: adds the project folder (relative to the workspace file)
      unless an entry already resolves to it. Other entries are kept in order.
    - ``python.defaultInterpreterPath``: ``python_path`` if given, otherwise
      TD's ``app.pythonExecutable`` when called inside TouchDesigner,
      otherwise the existing value is left unchanged.
    - ``python.analysis.stubPath``: the project ``typings`` folder. An existing
      different value raises :class:`WorkspaceError` instead of being replaced.
    - ``python.analysis.extraPaths``: existing entries kept in order; missing
      ``extra_paths`` appended. Duplicates are compared by normalized path.

    For ``stubPath`` and ``extraPaths`` comparison only, a leading bare
    ``${workspaceFolder}`` means the project folder; existing strings are kept
    verbatim. Other VS Code variables (including ``${workspaceFolder:Name}``)
    are compared as literal text.

    Raises :class:`WorkspaceError` for a missing project folder or a
    malformed ``existing`` document (including ``folders`` or ``settings``
    set to ``null``).
    """
    project = _require_project(project_folder)
    workspace_file = workspace_path(project, destination=destination)
    document = _validated_copy(existing)

    folders = document.setdefault("folders", [])
    if not any(_folder_matches(entry, project, workspace_file.parent) for entry in folders):
        folders.append({"path": _relative_folder(project, workspace_file.parent)})

    settings = document.setdefault("settings", {})
    interpreter = python_path if python_path is not None else td_python_executable()
    if interpreter is not None:
        interpreter_text = str(interpreter).strip()
        if not interpreter_text:
            raise WorkspaceError("python_path must not be empty")
        settings[INTERPRETER_SETTING] = interpreter_text

    typings = (project / TYPINGS_DIRNAME).as_posix()
    current_stub_path = settings.get(STUB_PATH_SETTING)
    if current_stub_path is not None and not _same_path(current_stub_path, typings, project):
        raise WorkspaceError(
            f"{STUB_PATH_SETTING} is already set to {current_stub_path!r}; "
            f"td-tools needs {typings!r}. Remove or change the existing value first."
        )
    if current_stub_path is None:
        settings[STUB_PATH_SETTING] = typings

    if isinstance(extra_paths, (str, os.PathLike)):
        raise WorkspaceError("extra_paths must be a list of paths, not a single path")
    merged = settings.get(EXTRA_PATHS_SETTING)
    merged = list(merged) if merged is not None else []
    added = False
    for raw in extra_paths:
        text = Path(raw).expanduser().as_posix()
        if not any(_same_path(entry, text, project) for entry in merged):
            merged.append(text)
            added = True
    if added or EXTRA_PATHS_SETTING in settings:
        settings[EXTRA_PATHS_SETTING] = merged
    return document


@trace_public_call("devtools.write_workspace")
def write_workspace(
    project_folder: PathLike,
    *,
    destination: PathLike | None = None,
    python_path: PathLike | None = None,
    extra_paths: Iterable[PathLike] = (),
    dry_run: bool = False,
) -> WorkspaceResult:
    """Create or update the project's ``.code-workspace`` file.

    Reads the existing file (strict JSON), merges with
    :func:`workspace_document`, and writes atomically only when the parsed
    content changes. A file that is not strict JSON (for example JSONC with
    comments or trailing commas) raises :class:`WorkspaceError` and is left
    untouched, because rewriting it would drop the comments. A workspace path
    that is a symbolic link (including a dangling one) also raises
    :class:`WorkspaceError`; neither the link nor its target is changed.
    """
    path = workspace_path(project_folder, destination=destination)
    if not path.parent.is_dir():
        raise WorkspaceError(f"workspace folder does not exist: {path.parent}")
    if path.is_symlink():
        raise WorkspaceError(
            f"{path} is a symbolic link; td-tools does not write through or replace links. "
            "Point --destination at the real file or remove the link first."
        )
    original_text: str | None = None
    existing: dict[str, Any] | None = None
    if path.exists():
        original_text = path.read_text(encoding="utf-8")
        try:
            existing = json.loads(original_text)
        except json.JSONDecodeError as exc:
            raise WorkspaceError(
                f"{path} is not strict JSON ({exc}); fix or remove comments/trailing commas first"
            ) from exc
    document = workspace_document(
        project_folder,
        destination=path,
        python_path=python_path,
        extra_paths=extra_paths,
        existing=existing,
    )
    if existing is not None and document == existing:
        return WorkspaceResult(path=path, changed=False, written=False, diff="")

    new_text = json.dumps(document, indent="\t", ensure_ascii=False) + "\n"
    diff = "".join(
        difflib.unified_diff(
            (original_text or "").splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"{path} (current)" if original_text is not None else "/dev/null",
            tofile=str(path),
        )
    )
    if not dry_run:
        _atomic_write(path, new_text)
    return WorkspaceResult(path=path, changed=True, written=not dry_run, diff=diff)


@dataclass(frozen=True)
class StubOutcome:
    """What :func:`setup_vscode` did for one extension.

    ``skipped`` is empty when a stub was generated; otherwise it says why not.
    ``annotations`` lists what the defining class still lacks (never applied
    by td-tools); it is None when the source or class could not be analyzed.
    """

    extension: str
    owner: str
    stub: Path | None
    changed: bool
    written: bool
    skipped: str
    annotations: stubs.AnnotationPlan | None


@dataclass(frozen=True)
class SetupReport:
    """Result of :func:`setup_vscode`.

    ``problems`` are things that were skipped or cannot be confirmed;
    ``manual_steps`` are the actions left to the user. Both are empty on a
    repeat run that has nothing to say. ``ok`` is True when the workspace is
    up to date (or was written) and TD's interpreter is known.
    """

    project: Path
    dry_run: bool
    interpreter: str | None
    td_build: str | None
    tdi_found: bool | None
    extra_paths: tuple[str, ...]
    typings_changed: bool
    stub_outcomes: tuple[StubOutcome, ...]
    workspace: WorkspaceResult | None
    problems: tuple[str, ...]
    manual_steps: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return self.workspace is not None and self.interpreter is not None

    @property
    def changed(self) -> bool:
        return bool(
            (self.workspace is not None and self.workspace.changed)
            or self.typings_changed
            or any(item.changed for item in self.stub_outcomes)
        )

    def summary(self) -> str:
        """Multi-line, plain-text account of what happened and what is left."""
        verb = "would change" if self.dry_run else "changed"
        lines = [f"VS Code Setup for {self.project}: {verb if self.changed else 'already up to date'}"]
        if self.workspace is not None:
            state = "unchanged" if not self.workspace.changed else ("would write" if self.dry_run else "written")
            lines.append(f"  workspace {state}: {self.workspace.path}")
        for item in self.stub_outcomes:
            if item.skipped:
                lines.append(f"  stub skipped ({item.owner}): {item.skipped}")
            else:
                state = "unchanged" if not item.changed else ("would write" if self.dry_run else "written")
                lines.append(f"  stub {state}: {item.extension} ({item.owner})")
        lines.extend(f"  problem: {text}" for text in self.problems)
        lines.extend(f"  manual: {text}" for text in self.manual_steps)
        return "\n".join(lines)


@trace_public_call("devtools.setup_vscode")
def setup_vscode(
    project_folder: PathLike | None = None,
    *,
    scope: Any = None,
    extensions: Iterable[Any] = (),
    python_path: PathLike | None = None,
    extra_paths: Iterable[PathLike] = (),
    destination: PathLike | None = None,
    dry_run: bool = False,
) -> SetupReport:
    """Prepare VS Code completion for a TouchDesigner project, then report.

    Steps, each independent so one failure does not hide the others:

    1. Resolve the interpreter (``python_path`` or TD's ``app.pythonExecutable``),
       the TD build, a best-effort TDI check, and analysis paths: ``extra_paths``,
       the folder ``td_tools`` is imported from (the checkout's ``src`` for an
       editable install; skipped when the interpreter already sees it), and an
       existing ``<project>/.venv`` ``site-packages``.
    2. Make ``typings/__builtins__.pyi`` extend ``tdi``, then write stubs for the
       BaseEXT extensions in ``extensions`` and those found under ``scope`` (a
       COMP searched recursively; None searches nothing). Library classes inside
       ``td_tools`` are skipped. Unchanged files are not rewritten.
    3. Update the ``.code-workspace`` file with :func:`write_workspace`. A
       conflict (different ``stubPath``, JSONC, symbolic link) is reported
       with the exact manual change, and the file is left untouched.
    4. For each extension, work out the class annotations its defining class
       still lacks, as text in the report. Source files are never edited.

    ``project_folder`` defaults to TD's ``project.folder``. Raises
    :class:`WorkspaceError` when there is no usable project folder. With
    ``dry_run`` nothing is written.
    """
    folder = project_folder if project_folder is not None else stubs.project_folder()
    if folder is None:
        raise WorkspaceError("no project folder: pass project_folder or run inside TouchDesigner")
    project = _require_project(folder)
    problems: list[str] = []
    manual: list[str] = []

    interpreter = str(python_path).strip() if python_path is not None else td_python_executable()
    build = _td_build()
    tdi_found: bool | None = None
    if not interpreter:
        interpreter = None
        problems.append("TouchDesigner's Python interpreter is unknown (not running inside TD).")
        manual.append("Pass python_path (TD Textport: app.pythonExecutable) or run the setup inside TouchDesigner.")
    elif not Path(interpreter).expanduser().exists():
        problems.append(f"The interpreter path does not exist on this machine: {interpreter}")
        manual.append("Check the interpreter path; it must be TD's own Python (Textport: app.pythonExecutable).")
    else:
        tdi_found = _find_tdi(interpreter)
        if tdi_found is False:
            problems.append(
                "Could not confirm TDI beside the interpreter (best-effort check). "
                "If op, me or parent do not complete, confirm your TD build ships TDI."
            )
    number = _build_number(build) if build is not None else None
    if number is not None and number < TDI_MINIMUM_BUILD:
        problems.append(f"TD build {build} is older than {TDI_MINIMUM_BUILD}, where Derivative documents TDI.")
        manual.append("Upgrade TouchDesigner, or expect TD names not to complete.")

    analysis_paths = _resolve_extra_paths(project, interpreter, extra_paths)

    typings_changed = stubs.ensure_typings(project, dry_run=dry_run)
    outcomes: list[StubOutcome] = []
    seen: set[int] = set()
    for ext in (*extensions, *_iter_extensions(scope)):
        if id(ext) in seen:
            continue
        seen.add(id(ext))
        outcomes.append(_stub_outcome(ext, project, dry_run))
    typings_changed = typings_changed or any(item.changed for item in outcomes)
    for item in outcomes:
        plan = item.annotations
        if plan is not None and plan.needed:
            imports = "".join(f"\n    {line}" for line in plan.imports)
            manual.append(
                f"Optional, for completion inside {item.extension}: add to the class body "
                + ", ".join(plan.lines)
                + (f" and these imports:{imports}" if plan.imports else "")
                + ". See VS-Code-Setup, 'Completion inside the extension class'."
            )

    workspace: WorkspaceResult | None = None
    try:
        workspace = write_workspace(
            project,
            destination=destination,
            python_path=interpreter,
            extra_paths=analysis_paths,
            dry_run=dry_run,
        )
    except WorkspaceError as exc:
        problems.append(f"Workspace not updated: {exc}")
        manual.append(
            "Fix the workspace file, or set python.defaultInterpreterPath, "
            f"python.analysis.stubPath ({(project / TYPINGS_DIRNAME).as_posix()}) and "
            "python.analysis.extraPaths by hand."
        )
    if workspace is not None and workspace.changed and not dry_run:
        manual.append(
            f"Open {workspace.path.name} in VS Code (File > Open Workspace from File) and trust the "
            "folder; run 'Developer: Reload Window' if Pylance does not pick up new stubs."
        )

    return SetupReport(
        project=project,
        dry_run=dry_run,
        interpreter=interpreter,
        td_build=build,
        tdi_found=tdi_found,
        extra_paths=tuple(analysis_paths),
        typings_changed=typings_changed,
        stub_outcomes=tuple(outcomes),
        workspace=workspace,
        problems=tuple(problems),
        manual_steps=tuple(manual),
    )


def _td_build() -> str | None:
    try:
        import td  # type: ignore
    except (ImportError, ModuleNotFoundError):
        return None
    build = getattr(getattr(td, "app", None), "build", None)
    return str(build) if build else None


def _build_number(build: str) -> int | None:
    """The numeric part of a TD build such as ``2025.33550`` (``33550``)."""
    match = re.fullmatch(r"\s*\d{4}\.(\d+)\s*", build)
    return int(match.group(1)) if match else None


def _tdi_site(interpreter: str) -> Path | None:
    """Find the TD library even before VS Code activates its Python extension."""
    for parent in list(Path(interpreter).expanduser().parents)[:4]:
        for pattern in ("lib/python3*/site-packages/tdi", "Lib/site-packages/tdi", "site-packages/tdi"):
            for package in sorted(parent.glob(pattern)):
                if package.is_dir():
                    return package.parent
    return None


def _find_tdi(interpreter: str) -> bool | None:
    """Best-effort: is a ``tdi`` package next to the interpreter or importable?

    A heuristic, not proof: TD's install layout is not documented here, so a
    False result is reported as unconfirmed rather than as an error.
    """
    try:
        if importlib.util.find_spec("tdi") is not None:
            return True
    except (ImportError, ValueError):
        pass
    return _tdi_site(interpreter) is not None


def _td_tools_import_root() -> Path | None:
    """The folder ``td_tools`` is imported from, or None when it cannot be told."""
    package = sys.modules.get(__package__ or "td_tools")
    location = getattr(package, "__file__", None)
    return Path(location).resolve().parent.parent if location else None


def _is_within(path: Path, ancestor: Path) -> bool:
    try:
        path.relative_to(ancestor)
    except ValueError:
        return False
    return True


def _resolve_extra_paths(project: Path, interpreter: str | None, extra: Iterable[PathLike]) -> list[str]:
    if isinstance(extra, (str, os.PathLike)):
        raise WorkspaceError("extra_paths must be a list of paths, not a single path")
    paths: list[str] = [Path(item).expanduser().as_posix() for item in extra]
    if interpreter:
        site = _tdi_site(interpreter)
        if site:
            paths.append(site.as_posix())
    root = _td_tools_import_root()
    if root is not None:
        interpreter_tree = Path(interpreter).expanduser().resolve().parents[1] if interpreter else None
        if interpreter_tree is None or not _is_within(root, interpreter_tree):
            paths.append(root.as_posix())
    for candidate in (*sorted(project.glob(".venv/lib/python3*/site-packages")), project / ".venv" / "Lib" / "site-packages"):
        if candidate.is_dir():
            paths.append(candidate.as_posix())
    unique: list[str] = []
    for text in paths:
        if not any(_same_path(text, known, project) for known in unique):
            unique.append(text)
    return unique


def _iter_extensions(scope: Any) -> Iterator[Any]:
    """BaseEXT instances stored on ``scope`` and every COMP below it."""
    if scope is None:
        return
    stack = [scope]
    visited: set[int] = set()
    while stack:
        comp = stack.pop()
        if id(comp) in visited:
            continue
        visited.add(id(comp))
        fetch = getattr(comp, "fetch", None)
        if callable(fetch):
            instance = fetch(BASE_EXT_STORAGE_KEY, None, search=False)
            if instance is not None:
                yield instance
        children = getattr(comp, "children", None) or []
        children = children.values() if isinstance(children, dict) else children
        stack.extend(child for child in children if hasattr(child, "fetch"))


def _stub_outcome(ext: Any, project: Path, dry_run: bool) -> StubOutcome:
    name = type(ext).__name__
    owner = str(getattr(getattr(ext, "ownerComp", None), "path", "?"))
    if str(type(ext).__module__).split(".")[0] == "td_tools":
        return StubOutcome(name, owner, None, False, False, "td_tools library class", None)
    try:
        written = stubs.write_extension_stub(ext, project, dry_run=dry_run)
    except stubs.StubError as exc:
        return StubOutcome(name, owner, None, False, False, str(exc), None)
    plan: stubs.AnnotationPlan | None = None
    source = stubs.extension_source(ext, getattr(ext, "ownerComp", None))
    if source is not None:
        try:
            plan = stubs.plan_class_annotations(source, name, stubs.annotation_attributes(ext))
        except (SyntaxError, LookupError):
            plan = None
    return StubOutcome(name, owner, written.path, written.changed, written.written, "", plan)


@trace_public_call("devtools.main")
def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry point: ``python -m td_tools.devtools``.

    Returns 0 on success (changed or unchanged) and 2 on a workspace error.
    """
    parser = argparse.ArgumentParser(
        prog="python -m td_tools.devtools",
        description="Create or update a VS Code workspace for a TouchDesigner project.",
    )
    parser.add_argument("project_folder", help="TouchDesigner project folder (contains the .toe).")
    parser.add_argument(
        "--python",
        dest="python_path",
        help="TouchDesigner's Python executable (TD textport: app.pythonExecutable).",
    )
    parser.add_argument(
        "--extra-path",
        dest="extra_paths",
        action="append",
        default=[],
        help="Extra analysis path, such as a tdPyEnvManager site-packages folder. Repeatable.",
    )
    parser.add_argument("--destination", help="Workspace file or folder. Default: inside the project.")
    parser.add_argument("--dry-run", action="store_true", help="Print the diff without writing.")
    args = parser.parse_args(argv)
    try:
        result = write_workspace(
            args.project_folder,
            destination=args.destination,
            python_path=args.python_path,
            extra_paths=args.extra_paths,
            dry_run=args.dry_run,
        )
    except WorkspaceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not result.changed:
        print(f"unchanged: {result.path}")
        return 0
    sys.stdout.write(result.diff)
    print(f"{'written' if result.written else 'would write'}: {result.path}")
    if args.python_path is None and td_python_executable() is None:
        print(
            "note: no interpreter set; pass --python with TD's app.pythonExecutable",
            file=sys.stderr,
        )
    return 0


def _require_project(project_folder: PathLike) -> Path:
    project = Path(project_folder).expanduser()
    if not project.is_dir():
        raise WorkspaceError(f"project folder does not exist: {project}")
    return project.resolve()


def _validated_copy(existing: dict[str, Any] | None) -> dict[str, Any]:
    if existing is None:
        return {}
    if not isinstance(existing, dict):
        raise WorkspaceError("workspace document must be a JSON object")
    document = copy.deepcopy(existing)
    # A present key must have the right type; JSON null is not "missing".
    if "folders" in document:
        folders = document["folders"]
        if not (isinstance(folders, list) and all(isinstance(entry, dict) for entry in folders)):
            raise WorkspaceError("workspace 'folders' must be a list of objects")
    if "settings" in document and not isinstance(document["settings"], dict):
        raise WorkspaceError("workspace 'settings' must be an object")
    settings = document.get("settings")
    extra = (settings or {}).get(EXTRA_PATHS_SETTING)
    if extra is not None and not (
        isinstance(extra, list) and all(isinstance(entry, str) for entry in extra)
    ):
        raise WorkspaceError(f"'{EXTRA_PATHS_SETTING}' must be a list of strings")
    stub_path = (settings or {}).get(STUB_PATH_SETTING)
    if stub_path is not None and not isinstance(stub_path, str):
        raise WorkspaceError(f"'{STUB_PATH_SETTING}' must be a string")
    return document


def _normalized(path_text: str, base: Path) -> str:
    path = Path(os.path.expanduser(path_text))
    if not path.is_absolute():
        path = base / path
    return os.path.normcase(os.path.realpath(path))


def _expand_workspace_folder(path_text: str, project: Path) -> str:
    """Replace a leading bare ``${workspaceFolder}`` with the project root.

    Used only for comparison. Named forms (``${workspaceFolder:Name}``) and
    other VS Code variables are left as literal text.
    """
    if path_text == _WORKSPACE_FOLDER_VARIABLE:
        return str(project)
    if path_text.startswith(_WORKSPACE_FOLDER_VARIABLE) and path_text[
        len(_WORKSPACE_FOLDER_VARIABLE)
    ] in ("/", "\\"):
        return str(project / path_text[len(_WORKSPACE_FOLDER_VARIABLE) + 1 :])
    return path_text


def _same_path(left: str, right: str, project: Path) -> bool:
    return _normalized(_expand_workspace_folder(left, project), project) == _normalized(
        _expand_workspace_folder(right, project), project
    )


def _folder_matches(entry: dict[str, Any], project: Path, workspace_dir: Path) -> bool:
    path_text = entry.get("path")
    if not isinstance(path_text, str):
        return False  # URI folders and malformed entries are preserved, never matched.
    return _normalized(path_text, workspace_dir.resolve()) == _normalized(str(project), project)


def _relative_folder(project: Path, workspace_dir: Path) -> str:
    try:
        return Path(os.path.relpath(project, workspace_dir.resolve())).as_posix()
    except ValueError:  # Different Windows drives.
        return project.as_posix()


def _atomic_write(path: Path, text: str) -> None:
    mode = path.stat().st_mode & 0o7777 if path.exists() else 0o644
    descriptor, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.chmod(temp_name, mode)
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


if __name__ == "__main__":
    raise SystemExit(main())
