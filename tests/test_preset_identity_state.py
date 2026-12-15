"""Task 0052: PresetMixin identity in the config state file, per mode.

Identity lives under ``<mode>: ops: <owner path>: preset:`` in
``config.state.yaml``; OP storage is only a fallback and a one-time migration
source. ``td_mock.project.folder`` stands in for ``project.folder``.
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

from td_tools import BaseEXT, ParTemplate, PresetMixin
from td_tools import config
from td_tools.td_mock import COMP, saved_storage

IDENTITY = PresetMixin.IDENTITY_KEY

CONFIG_YAML = textwrap.dedent("""\
    vars:
      mode: ${MODE}
    default:
      presets:
        library: presets/presets.json
    release:
      presets:
        library: presets/release.json
""")


class Unit(PresetMixin, BaseEXT):
    presetKind = "unit"

    def __init__(self, owner: COMP, library: str | None = None) -> None:
        if owner.par.get("Gain") is None:
            ParTemplate("Gain", par_type="Float", default=0.0, help="Level.").createPar(
                owner.appendCustomPage("Settings"))
        BaseEXT.__init__(self, owner, par_callback_on=False, defer_ready=False)
        PresetMixin.__init__(self, owner, library_file=library)


class Kit(PresetMixin, BaseEXT):
    presetKind = "kit"

    def __init__(self, owner: COMP, library: str | None, drums: dict[str, COMP]) -> None:
        self.drums = dict(drums)
        if owner.par.get("Spread") is None:
            ParTemplate("Spread", par_type="Float", default=1.0, help="Spread.").createPar(
                owner.appendCustomPage("Kit"))
        BaseEXT.__init__(self, owner, par_callback_on=False, defer_ready=False)
        PresetMixin.__init__(self, owner, library_file=library)

    def presetChildren(self) -> dict[str, COMP]:
        return dict(self.drums)


class Case(unittest.TestCase):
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
        (self.folder / "config.yaml").write_text(CONFIG_YAML, encoding="utf-8")
        self.state = self.folder / "config.state.yaml"
        self.root = COMP("project1")

    def unit(self, name: str = "unit", library: str | None = None) -> tuple[COMP, Unit]:
        comp = self.root.create("baseCOMP", name)
        return comp, Unit(comp, library)

    def state_data(self) -> dict:
        return yaml.safe_load(self.state.read_text(encoding="utf-8")) or {}

    def mode(self, value: str | None) -> None:
        if value is None:
            os.environ.pop("MODE", None)
        else:
            os.environ["MODE"] = value


class IdentityStateTests(Case):
    def test_save_writes_state_not_storage(self) -> None:
        comp, ext = self.unit()
        comp.par.Gain.val = 0.4
        preset_id = ext.SavePresetAs("Warm")["preset_id"]
        self.assertNotIn(IDENTITY, comp.storage)
        entry = self.state_data()["default"]["ops"]["/project1/unit"]["preset"]
        self.assertEqual(entry, {"id": preset_id, "revision": 1, "library": "presets/presets.json"})
        self.assertEqual(ext.PresetIdentity, (preset_id, 1))
        self.assertEqual(comp.par.Presetstatus.eval(), "Matches saved preset")

    def test_switching_mode_switches_the_remembered_preset(self) -> None:
        self.mode("dev")
        comp, ext = self.unit(library="presets/shared.json")
        comp.par.Gain.val = 0.2
        dev_id = ext.SavePresetAs("Dev look")["preset_id"]
        self.mode("release")
        self.assertEqual(ext.PresetIdentity, ("", 0))
        ext.RefreshPresetStatus()
        self.assertEqual(comp.par.Presetcurrent.eval(), "")
        comp.par.Gain.val = 0.7
        release_id = ext.SavePresetAs("Show look")["preset_id"]
        self.assertEqual(ext.PresetIdentity, (release_id, 1))
        self.mode("dev")
        self.assertEqual(ext.PresetIdentity, (dev_id, 1))
        ext.RefreshPresetStatus()
        self.assertEqual(comp.par.Presetcurrent.eval(), "Dev look*")
        self.mode(None)
        self.assertEqual(ext.PresetIdentity, ("", 0))
        ops = {mode: section["ops"]["/project1/unit"]["preset"]["id"]
               for mode, section in self.state_data().items()}
        self.assertEqual(ops, {"dev": dev_id, "release": release_id})

    def test_identity_survives_storage_wipe_tox_reload_and_reinit(self) -> None:
        for mode in ("dev", "release"):
            self.mode(mode)
            comp = self.root.op("unit") or self.root.create("baseCOMP", "unit")
            ext = Unit(comp, "presets/shared.json")
            comp.par.Gain.val = 0.1 if mode == "dev" else 0.9
            ext.SavePresetAs(mode)
        expected = {mode: config.get_op_state("/project1/unit", "preset", mode=mode)["id"]
                    for mode in ("dev", "release")}
        old = self.root.op("unit")
        # .tox reload: storage comes back without any identity (wiped), new COMP, new extension.
        reloaded_storage = {key: value for key, value in saved_storage(old).items() if key != IDENTITY}
        old.destroy()
        comp = self.root.create("baseCOMP", "unit")
        comp.storage = dict(reloaded_storage)
        ParTemplate("Gain", par_type="Float", default=0.0, help="Level.").createPar(
            comp.appendCustomPage("Settings"))
        comp.par.Gain.val = 0.9
        ext = Unit(comp, "presets/shared.json")
        comp.storage.clear()
        again = Unit(comp, "presets/shared.json")  # extension reinit
        for mode in ("dev", "release"):
            self.mode(mode)
            self.assertEqual(again.PresetIdentity, (expected[mode], 1), mode)
        self.assertEqual(ext.PresetIdentity, (expected["release"], 1))
        again.RefreshPresetStatus()
        self.assertEqual(comp.par.Presetcurrent.eval(), "release")
        self.assertFalse(comp.par.Presetmodified.eval())
        self.assertNotIn(IDENTITY, comp.storage)

    def test_save_after_reload_uses_the_remembered_revision(self) -> None:
        comp, ext = self.unit()
        preset_id = ext.SavePresetAs("A")["preset_id"]
        comp.storage.clear()
        again = Unit(comp)
        comp.par.Gain.val = 0.5
        result = again.SavePreset()
        self.assertTrue(result["success"], result)
        self.assertEqual(again.PresetIdentity, (preset_id, 2))

    def test_missing_preset_stores_null_and_is_not_remigrated(self) -> None:
        comp, ext = self.unit()
        ext.SavePresetAs("A")
        comp.store(IDENTITY, {"id": "legacy", "revision": 1, "library": str(ext._preset_library_path)})
        (self.folder / "presets" / "presets.json").unlink()
        ext.RefreshPresetStatus(check_disk=True)
        self.assertIsNone(self.state_data()["default"]["ops"]["/project1/unit"]["preset"])
        self.assertEqual(ext.PresetIdentity, ("", 0))
        self.assertIsNone(config.get_op_state(comp, "preset", "absent"))

    def test_config_yaml_untouched_by_identity_writes(self) -> None:
        path = self.folder / "config.yaml"
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        for mode in ("dev", "release", None):
            self.mode(mode)
            comp = self.root.op("unit") or self.root.create("baseCOMP", "unit")
            ext = Unit(comp)
            ext.SavePresetAs(f"P {mode}")
            ext.SavePreset()
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
        self.assertEqual(path.read_text(encoding="utf-8"), CONFIG_YAML)

    def test_kit_recall_writes_kit_and_child_identities_in_one_write(self) -> None:
        kit = self.root.create("baseCOMP", "kit")
        drums = {key: kit.create("baseCOMP", key) for key in ("kick", "snare")}
        exts = {key: Unit(comp) for key, comp in drums.items()}
        kit_ext = Kit(kit, None, drums)
        kick_id = exts["kick"].SavePresetAs("Kick A")["preset_id"]
        kit_id = kit_ext.SavePresetAs("Kit A")["preset_id"]
        exts["kick"].SavePresetAs("Kick B")
        with patch("td_tools.config.os.replace", wraps=os.replace) as replace:
            self.assertTrue(kit_ext.RecallPreset(kit_id)["success"])
        self.assertEqual(replace.call_count, 1)
        ops = self.state_data()["default"]["ops"]
        self.assertEqual(ops["/project1/kit"]["preset"]["id"], kit_id)
        self.assertEqual(ops["/project1/kit/kick"]["preset"]["id"], kick_id)
        self.assertIsNone(ops["/project1/kit/snare"]["preset"])
        self.assertEqual(exts["kick"].PresetIdentity, (kick_id, 1))


class MigrationTests(Case):
    def legacy(self, ext: PresetMixin, preset_id: str, revision: int = 1) -> dict:
        return {"id": preset_id, "revision": revision, "library": str(ext._preset_library_path)}

    def test_storage_identity_migrates_once_per_owner_and_mode(self) -> None:
        comp, ext = self.unit()
        comp.par.Gain.val = 0.3
        preset_id = ext.SavePresetAs("Old")["preset_id"]
        self.state.unlink()  # as if saved by 0.5.x: identity only in storage
        comp.store(IDENTITY, self.legacy(ext, preset_id))
        reinit = Unit(comp)
        self.assertEqual(reinit.PresetIdentity, (preset_id, 1))
        self.assertEqual(self.state_data()["default"]["ops"]["/project1/unit"]["preset"],
                         {"id": preset_id, "revision": 1, "library": "presets/presets.json"})
        # Once: a later storage identity is ignored for this owner and mode.
        comp.store(IDENTITY, self.legacy(ext, "something-else"))
        self.assertEqual(reinit.PresetIdentity, (preset_id, 1))
        stamp = self.state.stat().st_mtime_ns
        reinit.RefreshPresetStatus()
        self.assertEqual(self.state.stat().st_mtime_ns, stamp)
        self.assertEqual(comp.par.Presetcurrent.eval(), "Old")
        # Another mode migrates once too: the storage value at that time.
        self.mode("dev")
        self.assertEqual(reinit.PresetIdentity, ("something-else", 1))
        self.assertEqual(self.state_data()["dev"]["ops"]["/project1/unit"]["preset"]["id"], "something-else")
        # Not in the library: the refresh clears it to null, which is never re-migrated.
        reinit.RefreshPresetStatus()
        self.assertIsNone(self.state_data()["dev"]["ops"]["/project1/unit"]["preset"])
        self.assertEqual(reinit.PresetIdentity, ("", 0))
        self.mode(None)
        self.assertEqual(reinit.PresetIdentity, (preset_id, 1))

    def test_malformed_storage_identity_is_not_migrated(self) -> None:
        comp, ext = self.unit()
        comp.store(IDENTITY, {"id": "", "revision": "x"})
        self.assertEqual(ext.PresetIdentity, ("", 0))
        self.assertFalse(self.state.exists())

    def test_foreign_library_keeps_absolute_token(self) -> None:
        comp, ext = self.unit()
        other = str(self.folder.parent / "elsewhere.json")
        comp.store(IDENTITY, {"id": "abc", "revision": 2, "library": other})
        self.assertEqual(ext.PresetIdentity, ("", 0))
        self.assertEqual(config.get_op_state(comp, "preset")["library"], other)


class FallbackTests(Case):
    def test_no_project_folder_keeps_identity_in_storage_and_says_so(self) -> None:
        with patch("td_tools.td_mock.project.folder", "", create=True):
            comp = self.root.create("baseCOMP", "unit")
            library = str(self.folder / "presets" / "lib.json")
            ext = Unit(comp, library)
            preset_id = ext.SavePresetAs("A")["preset_id"]
            self.assertEqual(comp.fetch(IDENTITY)["id"], preset_id)
            self.assertEqual(ext.PresetIdentity, (preset_id, 1))
            status = comp.par.Presetstatus.eval()
            self.assertTrue(status.startswith("Matches saved preset; identity kept in owner storage ("), status)
            self.assertIn("no project folder", status)
        self.assertFalse(self.state.exists())

    def test_missing_pyyaml_falls_back_and_recovers(self) -> None:
        comp, ext = self.unit()
        with patch("td_tools.config._YAML_AVAILABLE", False):
            preset_id = ext.SavePresetAs("A")["preset_id"]
            self.assertIn("PyYAML is required", comp.par.Presetstatus.eval())
            self.assertEqual(comp.fetch(IDENTITY)["id"], preset_id)
        # State available again: the storage identity migrates and the note clears.
        ext.RefreshPresetStatus()
        self.assertEqual(comp.par.Presetstatus.eval(), "Matches saved preset")
        self.assertEqual(config.get_op_state(comp, "preset")["id"], preset_id)

    def test_failed_state_write_is_retried_and_never_reads_stale(self) -> None:
        comp, ext = self.unit()
        first = ext.SavePresetAs("First")["preset_id"]
        lock_path = self.state.with_name(".config.state.yaml.lock")
        with lock_path.open("a+b") as held, config._state_lock(held, self.state), \
                patch("td_tools.config._LOCK_INTERVAL", 0.0):
            second = ext.SavePresetAs("Second")["preset_id"]
            self.assertEqual(ext.PresetIdentity[0], second)
            self.assertIn("Another writer", comp.par.Presetstatus.eval())
            self.assertEqual(config.get_op_state(comp, "preset")["id"], first)
            self.assertEqual(comp.fetch(IDENTITY)["id"], second)
        # Lock released: the next read writes the pending identity first.
        self.assertEqual(ext.PresetIdentity, (second, 1))
        self.assertEqual(config.get_op_state(comp, "preset")["id"], second)
        ext.RefreshPresetStatus()
        self.assertEqual(comp.par.Presetstatus.eval(), "Matches saved preset")
        self.assertEqual(comp.par.Presetcurrent.eval(), "Second")

    def test_corrupt_state_file_is_kept_and_storage_used(self) -> None:
        comp, ext = self.unit()
        self.state.write_text("default: [broken\n", encoding="utf-8")
        preset_id = ext.SavePresetAs("A")["preset_id"]
        self.assertEqual(self.state.read_text(encoding="utf-8"), "default: [broken\n")
        self.assertEqual(ext.PresetIdentity, (preset_id, 1))
        self.assertIn("not valid YAML", comp.par.Presetstatus.eval())


class LibraryPrecedenceTests(Case):
    def test_project_library_is_used_when_presetlibrary_is_empty(self) -> None:
        comp, ext = self.unit()
        self.assertEqual(comp.par.Presetlibrary.eval(), "")
        self.assertEqual(ext._preset_library_path, self.folder / "presets" / "presets.json")
        ext.SavePresetAs("A")
        self.assertTrue((self.folder / "presets" / "presets.json").is_file())

    def test_mode_section_library_and_refresh_follow_the_mode(self) -> None:
        self.mode("release")
        comp, ext = self.unit()
        self.assertEqual(ext._preset_library_path, self.folder / "presets" / "release.json")
        release_id = ext.SavePresetAs("R")["preset_id"]
        self.mode("dev")
        ext.RefreshPresetStatus(check_disk=True)
        self.assertEqual(ext._preset_library_path, self.folder / "presets" / "presets.json")
        self.assertEqual(comp.par.Preset.menuNames, [])
        dev_id = ext.SavePresetAs("D")["preset_id"]
        self.mode("release")
        ext.RefreshPresetStatus(check_disk=True)
        self.assertEqual(ext.PresetIdentity, (release_id, 1))
        self.assertEqual(comp.par.Preset.menuNames, ["R"])
        self.assertNotEqual(dev_id, release_id)

    def test_presetlibrary_overrides_the_project_library(self) -> None:
        comp, ext = self.unit(library="presets/own.json")
        self.assertEqual(comp.par.Presetlibrary.eval(), "presets/own.json")
        self.assertEqual(ext._preset_library_path, self.folder / "presets" / "own.json")
        comp.par.Presetlibrary.val = ""
        ext.onParPresetlibrary()
        self.assertEqual(ext._preset_library_path, self.folder / "presets" / "presets.json")
        absolute = self.folder / "abs" / "lib.json"
        comp.par.Presetlibrary.val = str(absolute)
        ext.onParPresetlibrary()
        self.assertEqual(ext._preset_library_path, absolute)

    def test_owner_name_default_without_project_library(self) -> None:
        (self.folder / "config.yaml").write_text("vars:\n  mode: ${MODE}\n", encoding="utf-8")
        comp, ext = self.unit("snare")
        self.assertEqual(ext._preset_library_path, self.folder / "presets")

    def test_unreadable_config_reports_on_the_owner(self) -> None:
        (self.folder / "config.yaml").write_text("vars: [broken\n", encoding="utf-8")
        comp, ext = self.unit()
        self.assertIsNone(ext.PresetLibrary)
        self.assertIn("Cannot load preset library: Cannot read presets.library",
                      comp.par.Presetstatus.eval())


if __name__ == "__main__":
    unittest.main()
