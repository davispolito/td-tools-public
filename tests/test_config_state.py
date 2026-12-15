"""Task 0052: the config state layer (config.state.yaml beside config.yaml).

Module API without a COMP: ``current_mode``, ``project_config``, ``state_path``,
``get/set_op_state``, ``set_op_states``, ``get/set_project_state``; the same
through ``ConfigLoaderEXT``'s promoted methods. Files resolve from
``td_mock.project.folder`` (``project.folder`` in TD).
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from td_tools import config
from td_tools.config import (ConfigLoaderEXT, ConfigStateError, current_mode, get_op_state,
                             get_project_state, project_config, set_op_state, set_op_states,
                             set_project_state, set_state_path, state_path)
from td_tools.td_mock import COMP

CONFIG_YAML = textwrap.dedent("""\
    # Hand-authored; the state layer must never rewrite this file.
    vars:
      mode: ${MODE}   # selects the env section
    default:
      presets:
        library: presets/presets.json
      vars:
        RESX: 1280
    release:
      presets:
        library: presets/release.json
""")


class StateCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        folder = patch("td_tools.td_mock.project.folder", self.temp.name, create=True)
        folder.start()
        self.addCleanup(folder.stop)
        environ = patch.dict(os.environ, {}, clear=False)
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("MODE", None)
        config._clear_caches()
        self.addCleanup(config._clear_caches)
        self.addCleanup(set_state_path, None)
        self.state = self.folder / "config.state.yaml"

    def write_config(self, text: str = CONFIG_YAML) -> Path:
        path = self.folder / "config.yaml"
        path.write_text(text, encoding="utf-8")
        return path

    def state_data(self) -> dict:
        return yaml.safe_load(self.state.read_text(encoding="utf-8")) or {}

    def owner(self, name: str = "unit") -> COMP:
        return COMP("project1").create("baseCOMP", name)


class ModeResolutionTests(StateCase):
    def test_unset_mode_placeholder_is_default(self) -> None:
        # Spec clarification (coordinator, 2026-10-16): load_yaml_config keeps the
        # literal '${MODE}' when MODE is unset; the state layer files it as default.
        path = self.write_config()
        self.assertEqual(config.load_yaml_config(path)["_mode"], "${MODE}")
        self.assertEqual(current_mode(), "default")

    def test_empty_mode_is_default(self) -> None:
        self.write_config()
        os.environ["MODE"] = ""
        self.assertEqual(current_mode(), "default")
        os.environ["MODE"] = "   "
        self.assertEqual(current_mode(), "default")

    def test_mode_from_environment_and_literal(self) -> None:
        self.write_config()
        os.environ["MODE"] = "release"
        self.assertEqual(current_mode(), "release")
        os.environ["MODE"] = "dev"
        self.assertEqual(current_mode(), "dev")
        self.write_config("vars:\n  mode: show\n")
        self.assertEqual(current_mode(), "show")

    def test_partial_placeholder_is_default(self) -> None:
        self.write_config("vars:\n  mode: live-${STAGE}\n")
        self.assertEqual(current_mode(), "default")
        os.environ["STAGE"] = "b"
        self.assertEqual(current_mode(), "live-b")

    def test_no_config_no_vars_or_no_folder_is_default(self) -> None:
        self.assertEqual(current_mode(), "default")
        self.write_config("default:\n  vars: {A: 1}\n")
        self.assertEqual(current_mode(), "default")
        with patch("td_tools.td_mock.project.folder", "", create=True):
            self.assertEqual(current_mode(), "default")

    def test_unreadable_config_raises(self) -> None:
        self.write_config("vars: [unclosed\n")
        with self.assertRaises(ConfigStateError):
            current_mode()

    def test_project_config_merges_the_active_mode_section(self) -> None:
        self.write_config()
        self.assertEqual(project_config()["presets"]["library"], "presets/presets.json")
        os.environ["MODE"] = "release"
        merged = project_config()
        self.assertEqual(merged["presets"]["library"], "presets/release.json")
        self.assertEqual(merged["vars"]["RESX"], 1280)
        os.environ["MODE"] = "dev"
        self.assertEqual(project_config()["presets"]["library"], "presets/presets.json")

    def test_project_config_empty_without_config_or_folder(self) -> None:
        self.assertEqual(project_config(), {})
        with patch("td_tools.td_mock.project.folder", "", create=True):
            self.assertEqual(project_config(), {})


class StateFileTests(StateCase):
    def test_default_state_path_is_beside_config_yaml(self) -> None:
        self.assertEqual(state_path(), self.folder / "config.state.yaml")
        with patch("td_tools.td_mock.project.folder", "", create=True):
            self.assertIsNone(state_path())

    def test_override_absolute_and_relative(self) -> None:
        other = self.folder / "elsewhere" / "state.yaml"
        set_state_path(other)
        self.assertEqual(state_path(), other)
        set_op_state("/project1/a", "k", 1)
        self.assertTrue(other.is_file())
        self.assertFalse(self.state.exists())
        set_state_path("sub/s.yaml")
        self.assertEqual(state_path(), self.folder / "sub" / "s.yaml")
        set_state_path(None)
        self.assertEqual(state_path(), self.state)

    def test_two_modes_keep_different_values_for_the_same_owner(self) -> None:
        self.write_config()
        owner = self.owner()
        os.environ["MODE"] = "dev"
        self.assertTrue(set_op_state(owner, "preset", {"id": "aaa", "revision": 3}))
        os.environ["MODE"] = "release"
        self.assertIsNone(get_op_state(owner, "preset"))
        set_op_state(owner, "preset", {"id": "bbb", "revision": 1})
        self.assertEqual(get_op_state(owner, "preset"), {"id": "bbb", "revision": 1})
        os.environ["MODE"] = "dev"
        self.assertEqual(get_op_state(owner, "preset"), {"id": "aaa", "revision": 3})
        self.assertEqual(get_op_state(owner.path, "preset", mode="release")["id"], "bbb")
        os.environ.pop("MODE")
        self.assertEqual(get_op_state(owner, "preset", "none"), "none")
        data = self.state_data()
        self.assertEqual(set(data), {"dev", "release"})
        self.assertEqual(data["dev"]["ops"]["/project1/unit"]["preset"]["id"], "aaa")
        self.assertEqual(data["release"]["ops"]["/project1/unit"]["preset"]["id"], "bbb")
        self.assertTrue(self.state.read_text().startswith("# Machine-written by td_tools.config"))

    def test_project_state_is_per_mode(self) -> None:
        self.write_config()
        set_project_state("scene", "intro")
        os.environ["MODE"] = "release"
        self.assertIsNone(get_project_state("scene"))
        set_project_state("scene", "finale")
        self.assertEqual(get_project_state("scene", mode="default"), "intro")
        self.assertEqual(get_project_state("scene"), "finale")
        self.assertEqual(self.state_data()["default"]["project"], {"scene": "intro"})

    def test_config_yaml_is_byte_identical_after_writes(self) -> None:
        path = self.write_config()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        stat_before = path.stat()
        for mode in ("dev", "release", ""):
            os.environ["MODE"] = mode
            set_op_state("/project1/a", "preset", {"id": mode or "x", "revision": 1})
            set_project_state("last", mode)
            set_op_states([("/project1/b", "k", 1), ("/project1/c", "k", [1, 2])])
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.assertEqual(path.stat().st_mtime_ns, stat_before.st_mtime_ns)
        self.assertEqual(path.read_text(encoding="utf-8"), CONFIG_YAML)

    def test_null_is_stored_and_differs_from_absent(self) -> None:
        set_op_state("/project1/a", "preset", None)
        absent = object()
        self.assertIsNone(get_op_state("/project1/a", "preset", absent))
        self.assertIs(get_op_state("/project1/a", "other", absent), absent)
        self.assertIs(get_op_state("/project1/zzz", "preset", absent), absent)

    def test_unchanged_value_does_not_rewrite(self) -> None:
        self.assertTrue(set_op_state("/project1/a", "k", {"x": 1}))
        stamp = self.state.stat()
        self.assertFalse(set_op_state("/project1/a", "k", {"x": 1}))
        self.assertEqual(self.state.stat().st_ino, stamp.st_ino)
        self.assertEqual(self.state.stat().st_mtime_ns, stamp.st_mtime_ns)

    def test_batch_writes_once(self) -> None:
        with patch("td_tools.config.os.replace", wraps=os.replace) as replace:
            self.assertTrue(set_op_states([("/p/a", "preset", 1), ("/p/b", "preset", 2), ("/p/a", "x", "y")]))
        self.assertEqual(replace.call_count, 1)
        self.assertEqual(self.state_data()["default"]["ops"], {"/p/a": {"preset": 1, "x": "y"}, "/p/b": {"preset": 2}})

    def test_returned_values_are_copies(self) -> None:
        set_op_state("/p/a", "k", {"list": [1]})
        value = get_op_state("/p/a", "k")
        value["list"].append(2)
        self.assertEqual(get_op_state("/p/a", "k"), {"list": [1]})

    def test_values_and_keys_are_validated(self) -> None:
        with self.assertRaises(TypeError):
            set_op_state("/p/a", "k", object())
        with self.assertRaises(TypeError):
            set_op_state("/p/a", "k", {1: "int key"})
        with self.assertRaises(ValueError):
            set_op_state("relative/path", "k", 1)
        with self.assertRaises(ValueError):
            set_op_state("/p/a", "", 1)
        with self.assertRaises(ValueError):
            get_op_state("/p/a", "k", mode="")
        set_op_state("/p/a", "k", (1, 2.5, "x", True, None))
        self.assertEqual(get_op_state("/p/a", "k"), [1, 2.5, "x", True, None])
        self.assertFalse(self.state.with_name(".config.state.yaml.lock").stat().st_size)


class CacheTests(StateCase):
    def test_reads_are_cached_by_file_signature(self) -> None:
        set_op_state("/p/a", "k", 1)
        with patch("td_tools.config.yaml.safe_load", wraps=yaml.safe_load) as load:
            for _ in range(5):
                self.assertEqual(get_op_state("/p/a", "k"), 1)
                current_mode()
        self.assertEqual(load.call_count, 0)

    def test_external_change_is_read(self) -> None:
        set_op_state("/p/a", "k", 1)
        self.assertEqual(get_op_state("/p/a", "k"), 1)
        self.state.write_text("default:\n  ops:\n    /p/a: {k: 2}\n", encoding="utf-8")
        self.assertEqual(get_op_state("/p/a", "k"), 2)
        self.state.unlink()
        self.assertIsNone(get_op_state("/p/a", "k"))

    def test_config_mode_change_is_read(self) -> None:
        self.write_config("vars:\n  mode: one\n")
        self.assertEqual(current_mode(), "one")
        self.write_config("vars:\n  mode: two-longer\n")
        self.assertEqual(current_mode(), "two-longer")

    def test_write_preserves_keys_written_by_another_process(self) -> None:
        set_op_state("/p/a", "k", 1)
        get_op_state("/p/a", "k")  # cached
        self.state.write_text("default:\n  ops:\n    /p/a: {k: 1}\n    /p/other: {k: 9}\n"
                              "release:\n  project: {x: 1}\n", encoding="utf-8")
        set_op_state("/p/a", "k2", 2)
        data = self.state_data()
        self.assertEqual(data["default"]["ops"]["/p/other"], {"k": 9})
        self.assertEqual(data["default"]["ops"]["/p/a"], {"k": 1, "k2": 2})
        self.assertEqual(data["release"], {"project": {"x": 1}})


class FailureTests(StateCase):
    def test_no_project_folder_raises(self) -> None:
        with patch("td_tools.td_mock.project.folder", "", create=True):
            with self.assertRaises(ConfigStateError):
                get_op_state("/p/a", "k")
            with self.assertRaises(ConfigStateError):
                set_op_state("/p/a", "k", 1)

    def test_missing_pyyaml_raises(self) -> None:
        with patch("td_tools.config._YAML_AVAILABLE", False):
            with self.assertRaises(ConfigStateError):
                set_op_state("/p/a", "k", 1)
            with self.assertRaises(ConfigStateError):
                get_op_state("/p/a", "k")
        self.assertFalse(self.state.exists())

    def test_corrupt_state_is_never_overwritten(self) -> None:
        self.state.write_text("default: [unclosed\n", encoding="utf-8")
        with self.assertRaises(ConfigStateError):
            get_op_state("/p/a", "k")
        with self.assertRaises(ConfigStateError):
            set_op_state("/p/a", "k", 1)
        self.assertEqual(self.state.read_text(encoding="utf-8"), "default: [unclosed\n")
        self.state.write_text("default: [1, 2]\n", encoding="utf-8")
        with self.assertRaises(ConfigStateError):
            set_op_state("/p/a", "k", 1)
        self.assertEqual(self.state.read_text(encoding="utf-8"), "default: [1, 2]\n")

    def test_held_lock_refuses_and_leaves_the_file(self) -> None:
        set_op_state("/p/a", "k", 1)
        before = self.state.read_bytes()
        lock_path = self.state.with_name(".config.state.yaml.lock")
        with lock_path.open("a+b") as held, config._state_lock(held, self.state):
            with patch("td_tools.config._LOCK_INTERVAL", 0.0):
                with self.assertRaises(ConfigStateError) as caught:
                    set_op_state("/p/a", "k", 2)
        self.assertIn("Another writer", str(caught.exception))
        self.assertEqual(self.state.read_bytes(), before)
        self.assertTrue(set_op_state("/p/a", "k", 2))

    def test_failed_replace_keeps_old_file_and_removes_temp(self) -> None:
        set_op_state("/p/a", "k", 1)
        before = self.state.read_bytes()
        with patch("td_tools.config.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(ConfigStateError):
                set_op_state("/p/a", "k", 2)
        self.assertEqual(self.state.read_bytes(), before)
        self.assertEqual(get_op_state("/p/a", "k"), 1)
        leftovers = [p.name for p in self.folder.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_readback_mismatch_publishes_nothing(self) -> None:
        set_op_state("/p/a", "k", 1)
        before = self.state.read_bytes()
        real = Path.read_bytes

        def corrupt(path: Path) -> bytes:
            data = real(path)
            return data + b"x: 1\n" if path.name.endswith(".tmp") else data

        with patch.object(Path, "read_bytes", corrupt):
            with self.assertRaises(ConfigStateError):
                set_op_state("/p/a", "k", 2)
        self.assertEqual(self.state.read_bytes(), before)


class ConfigLoaderStateTests(StateCase):
    def test_promoted_methods_use_the_module_state(self) -> None:
        path = self.write_config()
        os.environ["MODE"] = "release"
        ext = ConfigLoaderEXT(COMP("config_comp"), config_path=path)
        self.assertEqual(ext.CurrentMode(), "release")
        self.assertEqual(ext.StatePath(), self.state)
        owner = self.owner()
        self.assertTrue(ext.SetOpState(owner, "preset", {"id": "r"}))
        self.assertEqual(get_op_state(owner, "preset"), {"id": "r"})
        self.assertEqual(ext.GetOpState(owner.path, "preset", mode="release"), {"id": "r"})
        self.assertTrue(ext.SetProjectState("scene", 2))
        self.assertEqual(ext.GetProjectState("scene"), 2)
        self.assertIsNone(ext.GetProjectState("scene", mode="default"))

    def test_reload_drops_cached_reads(self) -> None:
        path = self.write_config()
        ext = ConfigLoaderEXT(COMP("config_comp"), config_path=path)
        self.assertEqual(ext.CurrentMode(), "default")
        set_op_state("/p/a", "k", 1)
        self.assertIn(str(self.state), config._yaml_cache)
        os.environ["MODE"] = "dev"
        ext.Reload()
        self.assertEqual(config._yaml_cache, {})
        self.assertEqual(ext.CurrentMode(), "dev")
        self.assertEqual(ext.Mode, "dev")


if __name__ == "__main__":
    unittest.main()
