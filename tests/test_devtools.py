import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import tomllib
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from td_tools import devtools, td_mock
from td_tools.base import BaseEXT
from td_tools.call_debug import _reset_call_debug_on_package_load, _set_debug_sink, set_call_debug
from td_tools.devtools import (
    EXTRA_PATHS_SETTING,
    INTERPRETER_SETTING,
    STUB_PATH_SETTING,
    WorkspaceError,
    main,
    td_python_executable,
    workspace_document,
    workspace_path,
    write_workspace,
)

ROOT = Path(__file__).resolve().parents[1]
TD_PYTHON = "/Applications/TouchDesigner.app/Contents/Frameworks/Python.framework/Versions/3.11/bin/python3.11"


class DevtoolsTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.project = Path(self._tmp.name).resolve() / "MyShow"
        self.project.mkdir()
        self.typings = (self.project / "typings").as_posix()
        self.default_file = self.project / "MyShow.code-workspace"
        # Guarantee "outside TD" unless a test installs a fake module.
        patcher = patch.dict(sys.modules, {"td": None})
        patcher.start()
        self.addCleanup(patcher.stop)

    def read(self, path=None):
        return json.loads((path or self.default_file).read_text(encoding="utf-8"))


class WorkspacePathTests(DevtoolsTestCase):
    def test_default_destination_is_inside_project(self):
        self.assertEqual(workspace_path(self.project), self.default_file)

    def test_explicit_file_and_folder_destinations(self):
        target = Path(self._tmp.name) / "other.code-workspace"
        self.assertEqual(workspace_path(self.project, destination=target), target.absolute())
        self.assertEqual(
            workspace_path(self.project, destination=self._tmp.name),
            Path(self._tmp.name).absolute() / "MyShow.code-workspace",
        )

    def test_invalid_destination_and_missing_project_raise(self):
        with self.assertRaisesRegex(WorkspaceError, "destination"):
            workspace_path(self.project, destination=Path(self._tmp.name) / "nope.json")
        with self.assertRaisesRegex(WorkspaceError, "project folder does not exist"):
            workspace_path(self.project / "missing")


class InterpreterDetectionTests(DevtoolsTestCase):
    def test_outside_td_returns_none(self):
        self.assertIsNone(td_python_executable())

    def test_inside_td_reads_app_python_executable(self):
        fake = types.ModuleType("td")
        fake.app = types.SimpleNamespace(pythonExecutable=TD_PYTHON)
        with patch.dict(sys.modules, {"td": fake}):
            self.assertEqual(td_python_executable(), TD_PYTHON)
            document = workspace_document(self.project)
        self.assertEqual(document["settings"][INTERPRETER_SETTING], TD_PYTHON)

    def test_explicit_interpreter_wins_over_td_detection(self):
        fake = types.ModuleType("td")
        fake.app = types.SimpleNamespace(pythonExecutable=TD_PYTHON)
        with patch.dict(sys.modules, {"td": fake}):
            document = workspace_document(self.project, python_path="/custom/python3")
        self.assertEqual(document["settings"][INTERPRETER_SETTING], "/custom/python3")

    def test_no_interpreter_outside_td_keeps_existing_value(self):
        existing = {"settings": {INTERPRETER_SETTING: "/kept/python"}}
        document = workspace_document(self.project, existing=existing)
        self.assertEqual(document["settings"][INTERPRETER_SETTING], "/kept/python")

    def test_empty_interpreter_is_rejected(self):
        with self.assertRaisesRegex(WorkspaceError, "must not be empty"):
            workspace_document(self.project, python_path="  ")


class WorkspaceDocumentTests(DevtoolsTestCase):
    def test_fresh_document(self):
        document = workspace_document(self.project, python_path=TD_PYTHON, extra_paths=["/env/site-packages"])
        self.assertEqual(
            document,
            {
                "folders": [{"path": "."}],
                "settings": {
                    INTERPRETER_SETTING: TD_PYTHON,
                    STUB_PATH_SETTING: self.typings,
                    EXTRA_PATHS_SETTING: ["/env/site-packages"],
                },
            },
        )

    def test_no_extra_paths_key_when_none_requested(self):
        document = workspace_document(self.project)
        self.assertNotIn(EXTRA_PATHS_SETTING, document["settings"])
        self.assertNotIn(INTERPRETER_SETTING, document["settings"])

    def test_merge_preserves_unrelated_content_and_does_not_mutate_input(self):
        existing = {
            "folders": [{"path": "../shared", "name": "Shared"}, {"uri": "vscode-remote://x/y"}],
            "settings": {
                "editor.tabSize": 2,
                EXTRA_PATHS_SETTING: ["/td/site-packages", "${workspaceFolder}/scripts"],
            },
            "extensions": {"recommendations": ["ms-python.python"]},
            "launch": {"configurations": []},
        }
        snapshot = json.loads(json.dumps(existing))
        document = workspace_document(
            self.project,
            python_path=TD_PYTHON,
            extra_paths=["/td/site-packages", "/side/env/site-packages"],
            existing=existing,
        )
        self.assertEqual(existing, snapshot)
        self.assertEqual(
            document["folders"],
            [{"path": "../shared", "name": "Shared"}, {"uri": "vscode-remote://x/y"}, {"path": "."}],
        )
        self.assertEqual(document["settings"]["editor.tabSize"], 2)
        self.assertEqual(
            document["settings"][EXTRA_PATHS_SETTING],
            ["/td/site-packages", "${workspaceFolder}/scripts", "/side/env/site-packages"],
        )
        self.assertEqual(document["extensions"], snapshot["extensions"])
        self.assertEqual(document["launch"], snapshot["launch"])

    def test_existing_project_folder_entry_is_not_duplicated(self):
        for entry in (".", "./", str(self.project), "../MyShow"):
            with self.subTest(entry=entry):
                existing = {"folders": [{"path": entry, "name": "Show"}]}
                document = workspace_document(self.project, existing=existing)
                self.assertEqual(document["folders"], [{"path": entry, "name": "Show"}])

    def test_extra_path_duplicates_compare_normalized(self):
        existing = {"settings": {EXTRA_PATHS_SETTING: ["/env/site-packages/"]}}
        document = workspace_document(
            self.project, extra_paths=["/env/./site-packages", "/env/site-packages"], existing=existing
        )
        self.assertEqual(document["settings"][EXTRA_PATHS_SETTING], ["/env/site-packages/"])

    def test_relative_extra_path_resolves_against_project(self):
        existing = {"settings": {EXTRA_PATHS_SETTING: [str(self.project / "scripts")]}}
        document = workspace_document(self.project, extra_paths=["scripts"], existing=existing)
        self.assertEqual(document["settings"][EXTRA_PATHS_SETTING], [str(self.project / "scripts")])

    def test_single_string_extra_paths_is_rejected(self):
        with self.assertRaisesRegex(WorkspaceError, "not a single path"):
            workspace_document(self.project, extra_paths="/env/site-packages")

    def test_folder_is_relative_to_external_workspace_file(self):
        outside = Path(self._tmp.name).resolve() / "workspaces"
        outside.mkdir()
        document = workspace_document(self.project, destination=outside / "show.code-workspace")
        self.assertEqual(document["folders"], [{"path": "../MyShow"}])

    def test_conflicting_stub_path_raises_instead_of_replacing(self):
        existing = {"settings": {STUB_PATH_SETTING: "/elsewhere/typings"}}
        with self.assertRaisesRegex(WorkspaceError, "already set"):
            workspace_document(self.project, existing=existing)

    def test_equivalent_stub_path_is_kept_verbatim(self):
        existing = {"settings": {STUB_PATH_SETTING: "typings"}}
        document = workspace_document(self.project, existing=existing)
        self.assertEqual(document["settings"][STUB_PATH_SETTING], "typings")

    def test_malformed_existing_documents_raise(self):
        bad = (
            [],
            {"folders": {"path": "."}},
            {"folders": ["."]},
            {"settings": []},
            {"settings": {EXTRA_PATHS_SETTING: "/one/path"}},
            {"settings": {EXTRA_PATHS_SETTING: [1]}},
            {"settings": {STUB_PATH_SETTING: 3}},
        )
        for document in bad:
            with self.subTest(document=document), self.assertRaises(WorkspaceError):
                workspace_document(self.project, existing=document)

    def test_null_folders_or_settings_raise_workspace_error(self):
        for document, message in (
            ({"folders": None}, "'folders' must be a list of objects"),
            ({"settings": None}, "'settings' must be an object"),
        ):
            with self.subTest(document=document), self.assertRaisesRegex(WorkspaceError, message):
                workspace_document(self.project, existing=document)

    def test_workspace_folder_variable_stub_path_is_equivalent_and_kept(self):
        for value in ("${workspaceFolder}/typings", "${workspaceFolder}/./typings/", "${workspaceFolder}\\typings"):
            if "\\" in value and os.sep != "\\":
                continue
            with self.subTest(value=value):
                existing = {"settings": {STUB_PATH_SETTING: value}}
                document = workspace_document(self.project, existing=existing)
                self.assertEqual(document["settings"][STUB_PATH_SETTING], value)

    def test_workspace_folder_variable_extra_path_is_not_duplicated(self):
        existing = {"settings": {EXTRA_PATHS_SETTING: ["${workspaceFolder}/scripts", "${workspaceFolder}"]}}
        document = workspace_document(
            self.project,
            extra_paths=[self.project / "scripts", "scripts", self.project],
            existing=existing,
        )
        self.assertEqual(
            document["settings"][EXTRA_PATHS_SETTING], ["${workspaceFolder}/scripts", "${workspaceFolder}"]
        )

    def test_unsupported_vscode_variables_are_literal(self):
        # Named workspace folders and other variables are not expanded.
        with self.assertRaisesRegex(WorkspaceError, "already set"):
            workspace_document(
                self.project, existing={"settings": {STUB_PATH_SETTING: "${workspaceFolder:MyShow}/typings"}}
            )
        with self.assertRaisesRegex(WorkspaceError, "already set"):
            workspace_document(self.project, existing={"settings": {STUB_PATH_SETTING: "${workspaceFolderX}/typings"}})
        existing = {"settings": {EXTRA_PATHS_SETTING: ["${workspaceFolderBasename}/scripts"]}}
        document = workspace_document(self.project, extra_paths=[self.project / "scripts"], existing=existing)
        self.assertEqual(
            document["settings"][EXTRA_PATHS_SETTING],
            ["${workspaceFolderBasename}/scripts", (self.project / "scripts").as_posix()],
        )


class WriteWorkspaceTests(DevtoolsTestCase):
    def test_create_then_idempotent_noop(self):
        first = write_workspace(self.project, python_path=TD_PYTHON, extra_paths=["/env/sp"])
        self.assertTrue(first.changed and first.written)
        self.assertIn("+\t\"folders\"", first.diff)
        text = self.default_file.read_text(encoding="utf-8")
        self.assertTrue(text.endswith("\n"))
        mtime = self.default_file.stat().st_mtime_ns

        second = write_workspace(self.project, python_path=TD_PYTHON, extra_paths=["/env/sp"])
        self.assertFalse(second.changed or second.written)
        self.assertEqual(second.diff, "")
        self.assertEqual(self.default_file.read_text(encoding="utf-8"), text)
        self.assertEqual(self.default_file.stat().st_mtime_ns, mtime)

        # Omitting optional inputs on a later run loses nothing.
        third = write_workspace(self.project)
        self.assertFalse(third.changed)

    def test_semantically_equal_file_keeps_user_formatting(self):
        document = workspace_document(self.project, python_path=TD_PYTHON)
        compact = json.dumps(document, separators=(",", ":"))
        self.default_file.write_text(compact, encoding="utf-8")
        result = write_workspace(self.project, python_path=TD_PYTHON)
        self.assertFalse(result.changed)
        self.assertEqual(self.default_file.read_text(encoding="utf-8"), compact)

    def test_update_preserves_existing_file_content(self):
        existing = {
            "folders": [{"path": ".", "name": "Show"}, {"path": "../lib"}],
            "settings": {"files.exclude": {"**/*.toe.*": True}, EXTRA_PATHS_SETTING: ["/a"]},
        }
        self.default_file.write_text(json.dumps(existing), encoding="utf-8")
        os.chmod(self.default_file, 0o640)
        result = write_workspace(self.project, python_path=TD_PYTHON, extra_paths=["/b"])
        self.assertTrue(result.written)
        self.assertEqual(stat.S_IMODE(self.default_file.stat().st_mode), 0o640)
        self.assertEqual(
            self.read(),
            {
                "folders": [{"path": ".", "name": "Show"}, {"path": "../lib"}],
                "settings": {
                    "files.exclude": {"**/*.toe.*": True},
                    EXTRA_PATHS_SETTING: ["/a", "/b"],
                    INTERPRETER_SETTING: TD_PYTHON,
                    STUB_PATH_SETTING: self.typings,
                },
            },
        )
        self.assertEqual(list(self.project.glob(".MyShow.code-workspace.*")), [])

    def test_dry_run_reports_diff_without_writing(self):
        result = write_workspace(self.project, python_path=TD_PYTHON, dry_run=True)
        self.assertTrue(result.changed)
        self.assertFalse(result.written)
        self.assertIn(TD_PYTHON, result.diff)
        self.assertFalse(self.default_file.exists())

    def test_jsonc_file_is_refused_and_left_untouched(self):
        jsonc = '{\n\t// user comment\n\t"folders": [{"path": "."},],\n}\n'
        self.default_file.write_text(jsonc, encoding="utf-8")
        with self.assertRaisesRegex(WorkspaceError, "not strict JSON"):
            write_workspace(self.project, python_path=TD_PYTHON)
        self.assertEqual(self.default_file.read_text(encoding="utf-8"), jsonc)

    def test_conflict_leaves_file_untouched(self):
        original = json.dumps({"settings": {STUB_PATH_SETTING: "/other"}})
        self.default_file.write_text(original, encoding="utf-8")
        with self.assertRaises(WorkspaceError):
            write_workspace(self.project, python_path=TD_PYTHON)
        self.assertEqual(self.default_file.read_text(encoding="utf-8"), original)

    def make_symlink(self, target, link):
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError) as exc:  # e.g. Windows without privilege
            self.skipTest(f"symlinks unavailable: {exc}")

    def test_symlinked_workspace_is_refused_and_untouched(self):
        real = Path(self._tmp.name).resolve() / "real.code-workspace"
        original = '{"settings": {"editor.tabSize": 2}}'
        real.write_text(original, encoding="utf-8")
        self.make_symlink(real, self.default_file)
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run), self.assertRaisesRegex(WorkspaceError, "symbolic link"):
                write_workspace(self.project, python_path=TD_PYTHON, dry_run=dry_run)
        self.assertTrue(self.default_file.is_symlink())
        self.assertEqual(os.readlink(self.default_file), str(real))
        self.assertEqual(real.read_text(encoding="utf-8"), original)
        self.assertEqual(list(self.project.glob(".MyShow.code-workspace.*")), [])

    def test_dangling_symlink_workspace_is_refused(self):
        missing = Path(self._tmp.name).resolve() / "missing.code-workspace"
        self.make_symlink(missing, self.default_file)
        with self.assertRaisesRegex(WorkspaceError, "symbolic link"):
            write_workspace(self.project, python_path=TD_PYTHON)
        self.assertTrue(self.default_file.is_symlink())
        self.assertEqual(os.readlink(self.default_file), str(missing))
        self.assertFalse(missing.exists())

    def test_null_folders_file_is_refused_and_untouched(self):
        original = b'{"folders": null, "settings": {"x": 1}}'
        self.default_file.write_bytes(original)
        with self.assertRaisesRegex(WorkspaceError, "'folders'"):
            write_workspace(self.project, python_path=TD_PYTHON)
        self.assertEqual(self.default_file.read_bytes(), original)

    def test_workspace_folder_variables_make_rerun_a_noop(self):
        original = json.dumps(
            {
                "folders": [{"path": "."}],
                "settings": {
                    INTERPRETER_SETTING: TD_PYTHON,
                    STUB_PATH_SETTING: "${workspaceFolder}/typings",
                    EXTRA_PATHS_SETTING: ["${workspaceFolder}/scripts"],
                },
            }
        ).encode()
        self.default_file.write_bytes(original)
        result = write_workspace(self.project, python_path=TD_PYTHON, extra_paths=[self.project / "scripts"])
        self.assertFalse(result.changed or result.written)
        self.assertEqual(self.default_file.read_bytes(), original)

    def test_missing_destination_folder_raises(self):
        with self.assertRaisesRegex(WorkspaceError, "workspace folder does not exist"):
            write_workspace(self.project, destination=Path(self._tmp.name) / "nope" / "x.code-workspace")

    def test_write_is_traced_when_enabled(self):
        lines = []
        _set_debug_sink(lines.append)
        self.addCleanup(_reset_call_debug_on_package_load)
        set_call_debug(True)
        write_workspace(self.project, python_path=TD_PYTHON, dry_run=True)
        self.assertTrue(lines[0].startswith("[td_tools.call] devtools.write_workspace(project_folder="))


class CommandLineTests(DevtoolsTestCase):
    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_write_then_unchanged(self):
        code, out, _ = self.run_main(str(self.project), "--python", TD_PYTHON, "--extra-path", "/a", "--extra-path", "/b")
        self.assertEqual(code, 0)
        self.assertIn("written:", out)
        self.assertEqual(self.read()["settings"][EXTRA_PATHS_SETTING], ["/a", "/b"])
        code, out, _ = self.run_main(str(self.project), "--python", TD_PYTHON)
        self.assertEqual((code, out.strip()), (0, f"unchanged: {self.default_file}"))

    def test_dry_run_and_missing_interpreter_note(self):
        code, out, err = self.run_main(str(self.project), "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("would write:", out)
        self.assertIn("--python", err)
        self.assertFalse(self.default_file.exists())

    def test_error_exit_code(self):
        code, _, err = self.run_main(str(self.project / "missing"))
        self.assertEqual(code, 2)
        self.assertIn("project folder does not exist", err)

    def test_null_folders_or_settings_exit_2_and_keep_exact_bytes(self):
        for original in (b'{"folders": null}\n', b'{ "settings" : null , "folders":[{"path":"."}] }'):
            with self.subTest(original=original):
                self.default_file.write_bytes(original)
                code, out, err = self.run_main(str(self.project), "--python", TD_PYTHON)
                self.assertEqual((code, out), (2, ""))
                self.assertTrue(err.startswith("error: workspace '"), err)
                self.assertEqual(self.default_file.read_bytes(), original)

    def test_symlinked_workspace_exit_2_and_link_unchanged(self):
        real = Path(self._tmp.name).resolve() / "real.code-workspace"
        original = b'{"folders": [{"path": "elsewhere"}]}'
        real.write_bytes(original)
        try:
            os.symlink(real, self.default_file)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlinks unavailable: {exc}")
        code, out, err = self.run_main(str(self.project), "--python", TD_PYTHON)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("symbolic link", err)
        self.assertTrue(self.default_file.is_symlink())
        self.assertEqual(real.read_bytes(), original)

    def test_workspace_folder_variables_cli_reports_unchanged(self):
        original = json.dumps(
            {"folders": [{"path": "."}], "settings": {STUB_PATH_SETTING: "${workspaceFolder}/typings"}}
        ).encode()
        self.default_file.write_bytes(original)
        code, out, _ = self.run_main(str(self.project))
        self.assertEqual((code, out.strip()), (0, f"unchanged: {self.default_file}"))
        self.assertEqual(self.default_file.read_bytes(), original)

    def test_module_entry_point_runs_outside_td(self):
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
        completed = subprocess.run(
            [sys.executable, "-m", "td_tools.devtools", str(self.project), "--python", TD_PYTHON],
            capture_output=True, text=True, env=env, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(self.read()["settings"][INTERPRETER_SETTING], TD_PYTHON)


class _ProbeExt(BaseEXT):
    """Extension defined in a project-style module (not inside td_tools)."""

    def __init__(self, ownerComp, **kwargs):
        self.ownerComp = ownerComp
        super().__init__(ownerComp, defer_ready=False, **kwargs)


class SetupVSCodeTests(DevtoolsTestCase):
    def setUp(self):
        super().setUp()
        # A stand-in TD install: <td>/bin/python3.11, no TDI unless a test adds it.
        self.td_root = Path(self._tmp.name).resolve() / "td"
        (self.td_root / "bin").mkdir(parents=True)
        self.interpreter = self.td_root / "bin" / "python3.11"
        self.interpreter.write_text("")
        self.no_import_tdi = patch("td_tools.devtools.importlib.util.find_spec", return_value=None)
        self.no_import_tdi.start()
        self.addCleanup(self.no_import_tdi.stop)

    def setup(self, **kwargs):
        kwargs.setdefault("python_path", self.interpreter)
        return devtools.setup_vscode(self.project, **kwargs)

    def make_extension(self, name="owner", root=None):
        root = root if root is not None else td_mock.COMP("root")
        owner = root.create("baseCOMP", name)
        page = owner.appendCustomPage("Settings")
        page.appendPar("Speed", par_type="Float")
        return root, _ProbeExt(owner)

    def test_storage_key_matches_base_ext(self):
        self.assertEqual(devtools.BASE_EXT_STORAGE_KEY, BaseEXT.STORAGE_KEY)

    def test_fresh_project_gets_workspace_and_typings(self):
        report = self.setup()
        self.assertTrue(report.ok and report.changed)
        self.assertEqual(report.workspace.path, self.default_file)
        settings = self.read()["settings"]
        self.assertEqual(settings[INTERPRETER_SETTING], str(self.interpreter))
        self.assertEqual(settings[STUB_PATH_SETTING], self.typings)
        self.assertTrue((self.project / "typings" / "__builtins__.pyi").read_text().startswith("from tdi import *"))
        self.assertEqual(report.stub_outcomes, ())

    def test_repeat_run_changes_nothing_and_has_no_manual_steps(self):
        self.setup()
        before = {p: p.stat().st_mtime_ns for p in self.project.rglob("*") if p.is_file()}
        report = self.setup()
        self.assertFalse(report.changed)
        self.assertEqual(report.manual_steps, ())
        self.assertIn("already up to date", report.summary())
        after = {p: p.stat().st_mtime_ns for p in self.project.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_dry_run_writes_nothing(self):
        root, _ext = self.make_extension()
        report = self.setup(scope=root, dry_run=True)
        self.assertTrue(report.changed and report.workspace.changed and not report.workspace.written)
        self.assertEqual(list(self.project.iterdir()), [])
        self.assertIn("would", report.summary())

    def test_unrelated_workspace_content_is_preserved(self):
        self.default_file.write_text(json.dumps({
            "folders": [{"path": ".", "name": "Show"}, {"path": "../other"}],
            "settings": {"editor.tabSize": 2, EXTRA_PATHS_SETTING: ["/keep/me"]},
            "extensions": {"recommendations": ["ms-python.python"]},
        }))
        self.setup()
        document = self.read()
        self.assertEqual(document["folders"], [{"path": ".", "name": "Show"}, {"path": "../other"}])
        self.assertEqual(document["settings"]["editor.tabSize"], 2)
        self.assertEqual(document["settings"][EXTRA_PATHS_SETTING][0], "/keep/me")
        self.assertEqual(document["extensions"], {"recommendations": ["ms-python.python"]})

    def test_unknown_interpreter_outside_td_is_reported_but_other_steps_run(self):
        report = devtools.setup_vscode(self.project)
        self.assertFalse(report.ok)
        self.assertIsNone(report.interpreter)
        self.assertTrue(any("interpreter is unknown" in text for text in report.problems))
        self.assertTrue(any("python_path" in text for text in report.manual_steps))
        self.assertNotIn(INTERPRETER_SETTING, self.read()["settings"])
        self.assertTrue((self.project / "typings" / "__builtins__.pyi").exists())

    def test_missing_interpreter_file_is_reported(self):
        report = self.setup(python_path=self.td_root / "bin" / "nope")
        self.assertTrue(any("does not exist" in text for text in report.problems))
        self.assertIsNone(report.tdi_found)

    def test_interpreter_inside_td_comes_from_app(self):
        fake = types.ModuleType("td")
        fake.app = types.SimpleNamespace(pythonExecutable=str(self.interpreter), build="2025.33550")
        with patch.dict(sys.modules, {"td": fake}):
            report = devtools.setup_vscode(self.project)
        self.assertEqual(report.interpreter, str(self.interpreter))
        self.assertEqual(report.td_build, "2025.33550")
        self.assertFalse(any("older than" in text for text in report.problems))

    def test_old_td_build_is_reported(self):
        fake = types.ModuleType("td")
        fake.app = types.SimpleNamespace(pythonExecutable=str(self.interpreter), build="2025.20000")
        with patch.dict(sys.modules, {"td": fake}):
            report = devtools.setup_vscode(self.project)
        self.assertTrue(any("older than 30000" in text for text in report.problems))

    def test_build_number_parsing(self):
        self.assertEqual(devtools._build_number("2025.33550"), 33550)
        self.assertIsNone(devtools._build_number("unknown"))

    def test_tdi_is_found_in_interpreter_site_packages(self):
        (self.td_root / "lib" / "python3.11" / "site-packages" / "tdi").mkdir(parents=True)
        report = self.setup()
        self.assertTrue(report.tdi_found)
        site = self.td_root / "lib" / "python3.11" / "site-packages"
        self.assertIn(site.as_posix(), report.extra_paths)
        self.assertFalse(any("TDI" in text for text in report.problems))

    def test_unconfirmed_tdi_is_reported_as_a_note_not_a_failure(self):
        report = self.setup()
        self.assertIs(report.tdi_found, False)
        self.assertTrue(any("TDI" in text for text in report.problems))
        self.assertTrue(report.ok)

    def test_stub_path_conflict_is_reported_and_the_file_is_untouched(self):
        original = json.dumps({"settings": {STUB_PATH_SETTING: "/elsewhere/typings"}})
        self.default_file.write_text(original)
        report = self.setup()
        self.assertFalse(report.ok)
        self.assertIsNone(report.workspace)
        self.assertEqual(self.default_file.read_text(), original)
        self.assertTrue(any("Workspace not updated" in text for text in report.problems))
        self.assertTrue(any(self.typings in text for text in report.manual_steps))
        self.assertTrue((self.project / "typings" / "__builtins__.pyi").exists())

    def test_jsonc_workspace_is_left_untouched(self):
        original = '{\n  // my notes\n  "folders": [{"path": "."}],\n}\n'
        self.default_file.write_text(original)
        report = self.setup()
        self.assertIsNone(report.workspace)
        self.assertEqual(self.default_file.read_text(), original)
        self.assertTrue(any("strict JSON" in text for text in report.problems))

    def test_td_tools_import_root_is_added_once_and_project_venv_is_found(self):
        site = self.project / ".venv" / "lib" / "python3.11" / "site-packages"
        site.mkdir(parents=True)
        report = self.setup(extra_paths=[site])
        self.assertEqual(report.extra_paths.count(site.as_posix()), 1)
        self.assertIn((ROOT / "src").as_posix(), report.extra_paths)
        self.assertEqual(self.read()["settings"][EXTRA_PATHS_SETTING], list(report.extra_paths))
        again = self.setup()  # the venv is found on its own; the explicit path is already stored
        self.assertEqual(set(again.extra_paths), set(report.extra_paths))
        self.assertFalse(again.changed)

    def test_import_root_inside_the_interpreter_tree_is_not_added(self):
        inside = self.td_root / "lib" / "python3.11" / "site-packages"
        inside.mkdir(parents=True)
        with patch("td_tools.devtools._td_tools_import_root", return_value=inside):
            report = self.setup()
        self.assertNotIn(inside.as_posix(), report.extra_paths)

    def test_extra_paths_must_be_a_list(self):
        with self.assertRaisesRegex(WorkspaceError, "list of paths"):
            self.setup(extra_paths="/one/path")

    def test_no_project_folder_raises(self):
        with self.assertRaisesRegex(WorkspaceError, "no project folder"):
            devtools.setup_vscode()
        with self.assertRaisesRegex(WorkspaceError, "does not exist"):
            devtools.setup_vscode(self.project / "missing")

    def test_extensions_under_scope_get_stubs_and_annotation_guidance(self):
        root, _ext = self.make_extension()
        report = self.setup(scope=root)
        self.assertEqual([item.extension for item in report.stub_outcomes], ["_ProbeExt"])
        outcome = report.stub_outcomes[0]
        self.assertTrue(outcome.changed and outcome.written and not outcome.skipped)
        self.assertIn("evalSpeed: float", outcome.stub.read_text())
        self.assertIn("evalSpeed: float", outcome.annotations.lines)
        self.assertTrue(any("evalSpeed: float" in text for text in report.manual_steps))
        self.assertIn("from custom_typings.td_tools._ProbeExt import *",
                      (self.project / "typings" / "__builtins__.pyi").read_text())
        self.assertFalse(self.setup(scope=root).changed)

    def test_explicit_and_scoped_extension_is_processed_once(self):
        root, ext = self.make_extension()
        report = self.setup(scope=root, extensions=[ext])
        self.assertEqual(len(report.stub_outcomes), 1)

    def test_nested_comps_are_searched_and_extension_source_is_never_edited(self):
        root = td_mock.COMP("root")
        group = root.create("baseCOMP", "group")
        _root, ext = self.make_extension(root=group)
        source_file = Path(__file__)
        before = source_file.read_bytes()
        report = self.setup(scope=root)
        self.assertEqual(len(report.stub_outcomes), 1)
        self.assertEqual(source_file.read_bytes(), before)

    def test_library_extensions_are_skipped(self):
        from td_tools.config import ConfigLoaderEXT

        root = td_mock.COMP("root")
        ConfigLoaderEXT(root.create("baseCOMP", "config"), vscode_controls=False)
        report = self.setup(scope=root)
        self.assertEqual(len(report.stub_outcomes), 1)
        self.assertEqual(report.stub_outcomes[0].skipped, "td_tools library class")
        self.assertFalse((self.project / "typings" / "custom_typings").exists())

    def test_unlocatable_extension_is_skipped_with_a_reason(self):
        ghost = type("Ghost", (), {"__module__": "no_such_module"})()
        report = self.setup(extensions=[ghost])
        self.assertIn("cannot locate", report.stub_outcomes[0].skipped)
        self.assertTrue(report.ok)

    def test_scope_none_searches_nothing(self):
        self.make_extension()
        self.assertEqual(self.setup().stub_outcomes, ())

    def test_summary_lists_outcomes_problems_and_manual_steps(self):
        root, _ext = self.make_extension()
        text = self.setup(scope=root).summary()
        self.assertIn("workspace written", text)
        self.assertIn("stub written: _ProbeExt", text)
        self.assertIn("manual:", text)


class PackagingTests(unittest.TestCase):
    def test_py_typed_marker_exists_and_is_package_data(self):
        self.assertTrue((ROOT / "src" / "td_tools" / "py.typed").is_file())
        config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertIn("py.typed", config["tool"]["setuptools"]["package-data"]["td_tools"])

    def test_import_does_not_touch_td(self):
        code = (
            "import sys; import td_tools.devtools as d; "
            "assert 'td' not in sys.modules; assert d.td_python_executable() is None"
        )
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
        subprocess.run([sys.executable, "-c", code], check=True, env=env, capture_output=True)

    def test_devtools_is_not_a_root_export(self):
        import td_tools

        self.assertNotIn("devtools", td_tools.__all__)
        self.assertIs(devtools.write_workspace, write_workspace)


if __name__ == "__main__":
    unittest.main()
