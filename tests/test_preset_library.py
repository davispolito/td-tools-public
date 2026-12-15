"""Exercise the portable preset table library and its atomic disk boundary.

These tests cover persistence, validation and conflict semantics without
TouchDesigner. Owner capture, recall and rollback are covered by
``test_preset_mixin.py`` on the mock runtime and by the live fixture.
"""

from __future__ import annotations

from copy import deepcopy
import json
import math
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from td_tools.presets import library as core


def record(
    parameter: str = "Positionx",
    value: object = 1.25,
    **changes: object,
) -> dict[str, object]:
    """Build one authored record, without any evaluated runtime state."""
    result = {
        "owner": ".",
        "parameter": parameter,
        "style": "Float",
        "mode": "CONSTANT",
        "constant": value,
        "expression": "",
        "bind": "",
    }
    result.update(changes)
    return result


def selection(**changes: object) -> dict[str, object]:
    """Return capture configuration and nonportable provenance."""
    result = {
        "parameters": "Position* Size* Duration",
        "pages": "Position Size Timing",
        "custom": True,
        "source_path": "/project1/templates/drum_a",
    }
    result.update(changes)
    return result


def child(key: str, parent: str = "", kind: str = "drum", preset_id: str = "") -> dict[str, str]:
    return {
        "child_key": key, "parent_key": parent,
        "kind": kind, "child_preset_id": preset_id,
    }


class LibraryCase(unittest.TestCase):
    """Keep every test's published bundle and advisory lock isolated."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "presets.json"
        self.library = core.PresetLibrary(self.path)
        self.records = [record(), record("Size", 2.5)]
        self.selection = selection()

    def save_initial(self, name: str = "Soft Sphere") -> str:
        return self.library.save_as(name, "drum", self.records, self.selection)

    def read_bundle(self) -> dict[str, object]:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def state_row(
        self, tables: dict[str, list[list[str]]], preset_id: str, parameter: str
    ) -> list[str]:
        header = tables["state"][0]
        return next(
            row
            for row in tables["state"][1:]
            if row[header.index("preset_id")] == preset_id
            and row[header.index("parameter")] == parameter
        )


class FormatTests(LibraryCase):
    def test_new_libraries_publish_the_td_tools_format(self) -> None:
        self.save_initial()
        self.assertEqual(self.read_bundle()["format"], core.FORMAT)
        self.assertEqual(self.library.format, core.FORMAT)

    def test_legacy_volumes_bundle_is_read_and_republished_unchanged(self) -> None:
        self.save_initial()
        bundle = self.read_bundle()
        bundle["format"] = "volumes-presets"
        self.path.write_text(json.dumps(bundle), encoding="utf-8")
        legacy = core.PresetLibrary(self.path)
        self.assertEqual(legacy.format, "volumes-presets")
        legacy.save_as("Second", "drum", self.records, self.selection)
        self.assertEqual(self.read_bundle()["format"], "volumes-presets")
        self.assertEqual(len(core.PresetLibrary(self.path).catalog()), 2)

    def test_unknown_format_is_rejected(self) -> None:
        self.save_initial()
        bundle = self.read_bundle()
        bundle["format"] = "someone-elses-presets"
        self.path.write_text(json.dumps(bundle), encoding="utf-8")
        with self.assertRaises(core.ValidationError):
            core.PresetLibrary(self.path)

    def test_catalog_filters_by_canonical_kind(self) -> None:
        drum_id = self.save_initial()
        kit_id = self.library.save_as("Kit", "kit", [], {}, children=[child("kick")])
        self.assertEqual([entry["id"] for entry in self.library.catalog("drum")], [drum_id])
        self.assertEqual([entry["id"] for entry in self.library.catalog(" KIT ")], [kit_id])
        self.assertEqual({entry["id"] for entry in self.library.catalog()}, {drum_id, kit_id})
        self.assertEqual(self.library.catalog("drum")[0]["revision"], 1)


class SaveSemanticsTests(LibraryCase):
    def test_empty_library_does_not_publish_until_explicit_save(self) -> None:
        self.assertEqual(self.library.generation, 0)
        self.assertIsNone(self.library.digest)
        self.assertFalse(self.path.exists())
        self.assertEqual(set(self.library.tables), {"catalog", "selection", "state", "children"})

    def test_save_as_preserves_original_and_both_roundtrip(self) -> None:
        original_id = self.save_initial()
        original = self.library.get(original_id)
        changed = [record(value=-3.5), record("Size", 0.75)]
        second_id = self.library.save_as("Wide", "drum", changed, self.selection)
        self.assertNotEqual(second_id, original_id)
        self.assertEqual(self.library.get(original_id), original)
        reopened = core.PresetLibrary(self.path)
        self.assertEqual(reopened.get(original_id), original)
        self.assertEqual(reopened.get(second_id)["records"], core.canonical_records(changed))
        self.assertEqual(reopened.generation, 2)

    def test_save_overwrites_only_current_id_and_increments_revision(self) -> None:
        preset_id = self.save_initial()
        other_id = self.library.save_as("Other", "drum", self.records, self.selection)
        other = self.library.get(other_id)
        revised = [record(value=42.0)]
        revision = self.library.save(preset_id, 1, revised, self.selection)
        self.assertEqual(revision, 2)
        self.assertEqual(self.library.get(preset_id)["revision"], 2)
        self.assertEqual(self.library.get(preset_id)["name"], "Soft Sphere")
        self.assertEqual(self.library.get(preset_id)["records"], core.canonical_records(revised))
        self.assertEqual(self.library.get(other_id), other)
        self.assertEqual(core.PresetLibrary(self.path).get(preset_id), self.library.get(preset_id))

    def test_save_requires_existing_identity_without_publishing(self) -> None:
        preset_id = self.save_initial()
        before = self.path.read_bytes()
        for missing in ("", "missing-id"):
            with self.subTest(missing=missing):
                with self.assertRaises(core.PresetError):
                    self.library.save(missing, 1, self.records, self.selection)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.library.get(preset_id)["revision"], 1)

    def test_name_collisions_ignore_surrounding_space_and_case(self) -> None:
        self.save_initial("  Straße  ")
        before = self.path.read_bytes()
        with self.assertRaises(core.ConflictError):
            self.library.save_as("STRASSE", " DRUM ", self.records, self.selection)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.library.tables["catalog"][1][2], "Straße")

    def test_blank_names_are_rejected_without_creating_bundle(self) -> None:
        for name in ("", " ", "\n\t"):
            with self.subTest(name=repr(name)):
                with self.assertRaises(core.ValidationError):
                    self.library.save_as(name, "drum", self.records, self.selection)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.library.generation, 0)

    def test_get_and_tables_are_detached_from_library(self) -> None:
        preset_id = self.save_initial()
        baseline = self.library.get(preset_id)
        detached = self.library.get(preset_id)
        detached["records"][0]["constant"] = 999.0
        detached["selection"]["pages"] = "Changed"
        detached_tables = self.library.tables
        detached_tables["catalog"][1][2] = "Changed"
        self.assertEqual(self.library.get(preset_id), baseline)


class CanonicalAuthoredStateTests(LibraryCase):
    def test_canonical_order_uses_identity_and_normalizes_modes(self) -> None:
        unordered = [
            record("Z", 3.0, owner="anim"),
            record("B", 2.0),
            record("A", 1.0, mode="constant"),
        ]
        canonical = core.canonical_records(unordered)
        self.assertEqual(
            [(item["owner"], item["parameter"]) for item in canonical],
            [(".", "A"), (".", "B"), ("anim", "Z")],
        )
        self.assertEqual(canonical[0]["mode"], "CONSTANT")
        self.assertEqual(unordered[2]["mode"], "constant")
        preset_id = self.library.save_as("Ordered", "drum", unordered, self.selection)
        self.assertFalse(
            self.library.is_modified(preset_id, list(reversed(unordered)), self.selection)
        )

    def test_scalar_type_and_adjacent_float_precision_survive_reload(self) -> None:
        values = [True, 1, 1.0, "1", None, -0.0, math.nextafter(1.0, 2.0), 1e-250]
        records = [record(f"V{index}", value) for index, value in enumerate(values)]
        preset_id = self.library.save_as("Typed", "drum", records, self.selection)
        restored = core.PresetLibrary(self.path).get(preset_id)["records"]
        for expected, actual in zip(values, [row["constant"] for row in restored]):
            with self.subTest(value=repr(expected)):
                self.assertIs(type(actual), type(expected))
                if isinstance(expected, float):
                    self.assertEqual(actual.hex(), expected.hex())
                else:
                    self.assertEqual(actual, expected)

    def test_dirty_comparison_distinguishes_python_equal_scalar_types(self) -> None:
        preset_id = self.library.save_as("Type", "drum", [record(value=1)], self.selection)
        for changed in (True, 1.0, "1", math.nextafter(1.0, 2.0)):
            with self.subTest(changed=repr(changed)):
                self.assertTrue(
                    self.library.is_modified(preset_id, [record(value=changed)], self.selection)
                )

    def test_small_float_edit_marks_dirty_and_revert_clears(self) -> None:
        baseline = [record(value=1.0)]
        preset_id = self.library.save_as("Precision", "drum", baseline, self.selection)
        self.assertTrue(
            self.library.is_modified(
                preset_id, [record(value=math.nextafter(1.0, 2.0))], self.selection
            )
        )
        self.assertFalse(self.library.is_modified(preset_id, baseline, self.selection))

    def test_equal_evaluated_results_do_not_hide_authored_expression_edits(self) -> None:
        baseline = [record(value=1.0, mode="EXPRESSION", expression="1 + 0")]
        preset_id = self.library.save_as("Expression", "drum", baseline, self.selection)
        equivalent = [record(value=1.0, mode="EXPRESSION", expression="2 - 1")]
        self.assertTrue(self.library.is_modified(preset_id, equivalent, self.selection))
        self.assertFalse(self.library.is_modified(preset_id, baseline, self.selection))

    def test_mode_and_binding_text_changes_are_authored_edits(self) -> None:
        preset_id = self.library.save_as("Mode", "drum", [record(value=1.0)], self.selection)
        for changed in (
            record(value=1.0, mode="EXPRESSION", expression="1.0"),
            record(value=1.0, mode="BIND", bind="parent().par.Size"),
        ):
            with self.subTest(mode=changed["mode"]):
                self.assertTrue(self.library.is_modified(preset_id, [changed], self.selection))
        bound = [record(mode="BIND", bind="parent().par.Size")]
        bound_id = self.library.save_as("Bound", "drum", bound, self.selection)
        self.assertTrue(
            self.library.is_modified(
                bound_id,
                [record(mode="BIND", bind="parent().par.Width")],
                self.selection,
            )
        )

    def test_selection_order_and_target_provenance_do_not_mark_dirty(self) -> None:
        preset_id = self.save_initial()
        retargeted = dict(reversed(list(self.selection.items())))
        retargeted["source_path"] = "/project1/templates/drum_b"
        self.assertFalse(self.library.is_modified(preset_id, self.records, retargeted))
        self.assertEqual(self.library.get(preset_id)["source_path"], self.selection["source_path"])
        self.assertTrue(
            self.library.is_modified(preset_id, self.records, selection(pages="Position"))
        )

    def test_duplicate_identity_and_nonfinite_values_fail_before_save(self) -> None:
        malformed = [[record(), record(value=2.0)]]
        malformed.extend(
            [[record(value=value)] for value in (float("nan"), float("inf"), -float("inf"))]
        )
        for records in malformed:
            with self.subTest(records=repr(records)):
                with self.assertRaises(core.ValidationError):
                    self.library.save_as("Invalid", "drum", records, self.selection)
        self.assertFalse(self.path.exists())

    def test_runtime_or_unknown_fields_cannot_silently_enter_snapshot(self) -> None:
        for key in ("evaluated", "value", "runtime_phase", "typo"):
            with self.subTest(key=key):
                malformed = record()
                malformed[key] = 5
                with self.assertRaises(core.ValidationError):
                    core.canonical_records([malformed])

    def test_multiline_expression_binding_and_selection_cells_roundtrip(self) -> None:
        records = [
            record(
                mode="EXPRESSION",
                expression="(\n  1 +\n  2\n)\t# authored",
                bind="parent().par['Size']\n",
            )
        ]
        config = selection(
            parameters="Position*\tSize*",
            pages="Position\nSize",
            note='quote " slash \\ tab\t',
        )
        preset_id = self.library.save_as("Multiline", "drum", records, config)
        restored = core.PresetLibrary(self.path).get(preset_id)
        self.assertEqual(restored["records"], core.canonical_records(records))
        self.assertEqual(restored["selection"], config)


class ChildSnapshotTests(LibraryCase):
    def test_nested_children_roundtrip_with_schema_one_and_detached_get(self) -> None:
        children = [
            child("kick/gradient", "kick", "gradient", "historical-unavailable-id"),
            child("snare"), child("kick"),
        ]
        records = [record(owner="kick/target"), record(owner="kick/gradient/target")]
        preset_id = self.library.save_as("Kit", "kit", records, self.selection, children=children)
        saved = self.library.get(preset_id)
        self.assertEqual(saved["children"], sorted(children, key=lambda row: row["child_key"]))
        self.assertEqual(core.PresetLibrary(self.path).get(preset_id), saved)
        bundle = self.read_bundle()
        self.assertEqual(bundle["schema"], 1)
        self.assertEqual(bundle["tables"]["children"][0], core.HEADERS["children"])
        saved["children"][0]["kind"] = "changed"
        children[0]["child_preset_id"] = "changed"
        self.assertEqual(self.library.get(preset_id)["children"][0]["kind"], "drum")
        self.assertEqual(self.library.get(preset_id)["children"][1]["child_preset_id"],
                         "historical-unavailable-id")

    def test_record_without_children_defaults_to_empty_graph(self) -> None:
        preset_id = self.save_initial()
        self.assertEqual(core.PresetLibrary(self.path).get(preset_id)["children"], [])
        self.assertFalse(self.library.is_modified(preset_id, self.records, self.selection))

    def test_parent_save_as_and_overwrite_never_write_independent_child(self) -> None:
        child_id = self.save_initial()
        standalone = self.library.get(child_id)
        children = [child("kick", preset_id=child_id)]
        parent_id = self.library.save_as("Kit", "kit", self.records, self.selection,
                                         children=children)
        original = self.library.get(parent_id)
        alternate = self.library.save_as("Another Kit", "kit", [record(value=8.0)],
                                          self.selection, children=children)
        self.assertEqual(self.library.get(parent_id), original)
        self.assertEqual(self.library.get(child_id), standalone)
        revision = self.library.save(parent_id, 1, [record(value=9.0)], self.selection,
                                     children=[child("snare", preset_id=child_id)])
        self.assertEqual(revision, 2)
        self.assertEqual(self.library.get(parent_id)["children"][0]["child_key"], "snare")
        self.assertEqual(self.library.get(alternate)["children"], children)
        self.assertEqual(core.PresetLibrary(self.path).get(child_id), standalone)
        self.assertEqual(len(self.library.tables["catalog"]), 4)

    def test_omitted_children_on_overwrite_replaces_only_parent_graph(self) -> None:
        first = self.library.save_as("Kit", "kit", [], {}, children=[child("kick")])
        second = self.library.save_as("Other", "kit", [], {}, children=[child("snare")])
        self.library.save(first, 1, [], {})
        self.assertEqual(self.library.get(first)["children"], [])
        self.assertEqual(self.library.get(second)["children"], [child("snare")])

    def test_child_association_changes_do_not_dirty_authored_parent(self) -> None:
        children = [child("kick"), child("kick/gradient", "kick", "gradient", "old")]
        preset_id = self.library.save_as("Kit", "kit", self.records, self.selection,
                                         children=children)
        associated = deepcopy(children)
        associated[0]["child_preset_id"] = "independent-save-as"
        associated[1]["child_preset_id"] = ""
        self.assertFalse(self.library.is_modified(preset_id, self.records, self.selection,
                                                  children=reversed(associated)))
        self.assertTrue(self.library.is_modified(preset_id, [record(value=6)], self.selection,
                                                 children=associated))
        for variant in ([child("snare")], [child("kick", kind="keyboard")],
                        [child("kick"), child("kick/gradient", kind="gradient")], []):
            with self.subTest(variant=variant):
                self.assertTrue(self.library.is_modified(preset_id, self.records,
                                                         self.selection, children=variant))

    def test_nested_source_provenance_is_ignored_but_other_metadata_is_authored(self) -> None:
        config = {
            **self.selection, "kick.source_path": "/old/kick",
            "kick.gradient.source_path": "/old/gradient", "kick.source_path_extra": "authored",
            "binding.source": "authored",
        }
        preset_id = self.library.save_as("Kit", "kit", self.records, config)
        changed = {**config, "source_path": "/new", "kick.source_path": "/new/kick"}
        changed.pop("kick.gradient.source_path")
        self.assertFalse(self.library.is_modified(preset_id, self.records, changed))
        for key in ("kick.source_path_extra", "binding.source"):
            with self.subTest(key=key):
                self.assertTrue(self.library.is_modified(preset_id, self.records,
                                                         {**changed, key: "different"}))

    def test_invalid_child_graphs_fail_before_disk_or_memory_changes(self) -> None:
        preset_id = self.save_initial()
        before, tables, digest = self.path.read_bytes(), self.library.tables, self.library.digest
        malformed = [
            [child("kick"), child("kick")], [child("kick", "missing")],
            [child("kick", "kick")], [child("a", "b"), child("b", "a")],
            [child("a", "b"), child("b", "c"), child("c", "a")],
            [child("")], [child("/kick")], [child("kick/")], [child("kick//gradient")],
            [child("kick/../gradient")], [child("kick\\gradient")], [child(" kick")],
            [child("kick", kind=" Drum ")], [{**child("kick"), "unknown": "data"}],
            [{key: value for key, value in child("kick").items() if key != "kind"}],
            [{**child("kick"), "child_preset_id": None}], None,
        ]
        for children in malformed:
            with self.subTest(children=children):
                with self.assertRaises(core.ValidationError):
                    self.library.save(preset_id, 1, self.records, self.selection,
                                      children=children)
                self.assertEqual(self.path.read_bytes(), before)
                self.assertEqual(self.library.tables, tables)
                self.assertEqual(self.library.digest, digest)

    def test_runtime_and_disk_child_validation_use_same_graph_rules(self) -> None:
        preset_id = self.save_initial()
        before = self.library.tables
        for rows in (
            [[preset_id, "kick", "missing", "drum", ""]],
            [[preset_id, "kick", "kick", "drum", ""]],
            [[preset_id, "kick", "", "drum", ""], [preset_id, "kick", "", "drum", ""]],
            [["missing-parent-preset", "kick", "", "drum", ""]],
        ):
            with self.subTest(rows=rows):
                invalid = deepcopy(before)
                invalid["children"].extend(rows)
                with self.assertRaises(core.ValidationError):
                    self.library.adopt_tables(invalid)
                self.assertEqual(self.library.tables, before)
                bundle = self.read_bundle()
                bundle["tables"] = invalid
                self.path.write_text(json.dumps(bundle), encoding="utf-8")
                with self.assertRaises(core.ValidationError):
                    core.PresetLibrary(self.path)
                self.path.write_text(json.dumps({**bundle, "tables": before}), encoding="utf-8")

    def test_same_child_keys_are_scoped_to_their_parent_preset(self) -> None:
        first = self.library.save_as("First", "kit", [], {}, children=[child("kick")])
        second = self.library.save_as("Second", "kit", [], {}, children=[child("kick")])
        self.assertEqual(self.library.get(first)["children"], self.library.get(second)["children"])

    def test_nested_save_still_rejects_stale_revision_and_disk_digest(self) -> None:
        preset_id = self.library.save_as("Kit", "kit", [], {}, children=[child("kick")])
        stale = core.PresetLibrary(self.path)
        self.library.save(preset_id, 1, [], {}, children=[child("snare")])
        baseline = self.path.read_bytes()
        with self.assertRaises(core.ConflictError):
            self.library.save(preset_id, 1, [], {}, children=[child("tom")])
        with self.assertRaises(core.ConflictError):
            stale.save(preset_id, 1, [], {}, children=[child("hat")])
        self.assertEqual(self.path.read_bytes(), baseline)
        stale.refresh_if_changed()
        self.assertEqual(stale.get(preset_id)["revision"], 2)
        self.assertEqual(stale.get(preset_id)["children"], [child("snare")])


class ConflictAndRefreshTests(LibraryCase):
    def test_stale_revision_preserves_newer_preset(self) -> None:
        preset_id = self.save_initial()
        self.library.save(preset_id, 1, [record(value=2.0)], self.selection)
        before = self.path.read_bytes()
        with self.assertRaises(core.ConflictError):
            self.library.save(preset_id, 1, [record(value=3.0)], self.selection)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.library.get(preset_id)["records"][0]["constant"], 2.0)

    def test_competing_library_cannot_overwrite_unseen_disk_generation(self) -> None:
        preset_id = self.save_initial()
        stale = core.PresetLibrary(self.path)
        self.library.save(preset_id, 1, [record(value=2.0)], self.selection)
        before = self.path.read_bytes()
        with self.assertRaises(core.ConflictError):
            stale.save_as("Competing", "drum", self.records, self.selection)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(stale.generation, 1)
        self.assertTrue(stale.refresh_if_changed())
        self.assertEqual(stale.generation, 2)
        self.assertEqual(stale.get(preset_id), self.library.get(preset_id))
        self.assertFalse(stale.refresh_if_changed())
        stale.save_as("Competing", "drum", self.records, self.selection)
        self.assertEqual(stale.generation, 3)

    def test_digest_detects_external_edit_even_with_unchanged_generation(self) -> None:
        preset_id = self.save_initial()
        edited = self.read_bundle()
        edited["tables"]["catalog"][1][2] = "Externally edited"
        self.path.write_text(json.dumps(edited), encoding="utf-8")
        with self.assertRaises(core.ConflictError):
            self.library.save(preset_id, 1, self.records, self.selection)
        self.assertTrue(self.library.refresh_if_changed())
        self.assertEqual(self.library.get(preset_id)["name"], "Externally edited")

    def test_library_created_before_first_publication_detects_conflict(self) -> None:
        stale = core.PresetLibrary(self.path)
        self.save_initial()
        before = self.path.read_bytes()
        with self.assertRaises(core.ConflictError):
            stale.save_as("Unseen", "drum", self.records, self.selection)
        self.assertEqual(self.path.read_bytes(), before)

    def test_external_deletion_does_not_silently_replace_library(self) -> None:
        preset_id = self.save_initial()
        self.path.unlink()
        with self.assertRaises(core.ConflictError):
            self.library.save(preset_id, 1, self.records, self.selection)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.library.get(preset_id)["revision"], 1)

    def test_held_writer_lock_is_reported_as_conflict(self) -> None:
        preset_id = self.save_initial()
        lock_path = self.path.with_name(f".{self.path.name}.lock")
        with lock_path.open("a+b") as held, core._exclusive_lock(held):
            with self.assertRaises(core.ConflictError):
                self.library.save(preset_id, 1, [record(value=3.0)], self.selection)
        self.assertEqual(self.library.get(preset_id)["revision"], 1)
        self.assertEqual(self.library.save(preset_id, 1, [record(value=3.0)], self.selection), 2)


class AtomicPublicationTests(LibraryCase):
    def assert_no_staged_files(self) -> None:
        self.assertEqual(
            {path.name for path in self.path.parent.iterdir()},
            {self.path.name, f".{self.path.name}.lock"},
        )

    def test_replace_failure_leaves_disk_and_memory_baseline_intact(self) -> None:
        preset_id = self.save_initial()
        old_bytes = self.path.read_bytes()
        old_tables = self.library.tables
        old_digest = self.library.digest
        with patch.object(
            core.os, "replace", side_effect=OSError("injected pre-publication failure")
        ):
            with self.assertRaises(core.PresetError):
                self.library.save(preset_id, 1, [record(value=3.0)], self.selection)
        self.assertEqual(self.path.read_bytes(), old_bytes)
        self.assertEqual(self.library.tables, old_tables)
        self.assertEqual(self.library.digest, old_digest)
        self.assertEqual(self.library.generation, 1)
        self.assert_no_staged_files()
        self.assertEqual(self.library.save(preset_id, 1, [record(value=3.0)], self.selection), 2)

    def test_file_fsync_failure_leaves_disk_and_memory_baseline_intact(self) -> None:
        preset_id = self.save_initial()
        old_bytes = self.path.read_bytes()
        old_tables = self.library.tables
        with patch.object(
            core.os, "fsync", side_effect=OSError("injected staged-file fsync failure")
        ):
            with self.assertRaises(core.PresetError):
                self.library.save(preset_id, 1, [record(value=3.0)], self.selection)
        self.assertEqual(self.path.read_bytes(), old_bytes)
        self.assertEqual(self.library.tables, old_tables)
        self.assertEqual(self.library.generation, 1)
        self.assert_no_staged_files()

    @unittest.skipIf(os.name == "nt", "directory fsync is skipped on Windows")
    def test_directory_fsync_failure_reports_published_generation(self) -> None:
        preset_id = self.save_initial()
        real_fsync = os.fsync

        def fail_directory_sync(fd: int) -> None:
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError("injected post-publication directory fsync failure")
            real_fsync(fd)

        with patch.object(core.os, "fsync", side_effect=fail_directory_sync):
            with self.assertRaises(core.DurabilityError) as caught:
                self.library.save(preset_id, 1, [record(value=3.0)], self.selection)
        self.assertTrue(caught.exception.published)
        reopened = core.PresetLibrary(self.path)
        self.assertEqual(reopened.get(preset_id)["revision"], 2)
        self.assertEqual(reopened.get(preset_id)["records"][0]["constant"], 3.0)
        self.assertEqual(self.library.tables, reopened.tables)
        self.assertEqual(self.library.digest, reopened.digest)
        self.assertEqual(self.library.generation, 2)
        self.assert_no_staged_files()
        self.assertEqual(self.library.save(preset_id, 2, [record(value=4.0)], self.selection), 3)


class TableAdoptionAndValidationTests(LibraryCase):
    def test_adopt_tables_uses_dat_matrices_without_publishing_disk(self) -> None:
        preset_id = self.save_initial()
        old_disk = self.path.read_bytes()
        old_digest = self.library.digest
        tables = self.library.tables
        row = self.state_row(tables, preset_id, "Positionx")
        row[tables["state"][0].index("constant")] = "8.75"
        self.library.adopt_tables(tables)
        self.assertEqual(self.library.get(preset_id)["records"][0]["constant"], 8.75)
        self.assertTrue(self.library.is_modified(preset_id, self.records, self.selection))
        self.assertEqual(self.path.read_bytes(), old_disk)
        self.assertEqual(self.library.digest, old_digest)
        self.assertEqual(self.library.generation, 1)
        row[tables["state"][0].index("constant")] = "999"
        self.assertEqual(self.library.get(preset_id)["records"][0]["constant"], 8.75)

    def test_adopted_other_preset_survives_next_explicit_save(self) -> None:
        first_id = self.save_initial()
        other_id = self.library.save_as("Other", "drum", self.records, self.selection)
        tables = self.library.tables
        row = self.state_row(tables, first_id, "Positionx")
        row[tables["state"][0].index("constant")] = "8.75"
        self.library.adopt_tables(tables)
        self.library.save(other_id, 1, self.records, self.selection)
        self.assertEqual(
            core.PresetLibrary(self.path).get(first_id)["records"][0]["constant"], 8.75
        )

    def test_invalid_adoption_preserves_working_tables(self) -> None:
        preset_id = self.save_initial()
        before = self.library.tables
        invalid = deepcopy(before)
        invalid["state"].append(list(invalid["state"][1]))
        with self.assertRaises(core.ValidationError):
            self.library.adopt_tables(invalid)
        self.assertEqual(self.library.tables, before)
        self.assertEqual(self.library.get(preset_id)["revision"], 1)

    def test_invalid_disk_refresh_preserves_previous_in_memory_library(self) -> None:
        preset_id = self.save_initial()
        before = self.library.get(preset_id)
        old_digest = self.library.digest
        self.path.write_text('{"incomplete":', encoding="utf-8")
        with self.assertRaises(core.PresetError):
            self.library.refresh_if_changed()
        self.assertEqual(self.library.get(preset_id), before)
        self.assertEqual(self.library.digest, old_digest)
        self.assertEqual(self.library.generation, 1)

    def test_invalid_bundle_structures_are_rejected(self) -> None:
        self.save_initial()
        valid = self.read_bundle()
        variants = []
        for key, value in (("format", "other"), ("schema", 999), ("generation", -1)):
            invalid = deepcopy(valid)
            invalid[key] = value
            variants.append((key, invalid))
        invalid = deepcopy(valid)
        invalid["tables"]["state"][0][0] = "wrong_header"
        variants.append(("header", invalid))
        invalid = deepcopy(valid)
        invalid["tables"]["state"][1][0] = "unknown-preset-id"
        variants.append(("dangling state", invalid))
        invalid = deepcopy(valid)
        invalid["tables"]["catalog"].append(list(invalid["tables"]["catalog"][1]))
        variants.append(("duplicate catalog identity", invalid))
        invalid = deepcopy(valid)
        invalid["tables"]["selection"][1][-1] = {"not": "a string cell"}
        variants.append(("non-string cell", invalid))
        invalid = deepcopy(valid)
        invalid["tables"]["children"].append(["unknown", "kick", "", "drum", ""])
        variants.append(("orphan child state", invalid))
        for label, invalid in variants:
            with self.subTest(label=label):
                self.path.write_text(json.dumps(invalid), encoding="utf-8")
                with self.assertRaises(core.PresetError):
                    core.PresetLibrary(self.path)


if __name__ == "__main__":
    unittest.main()
