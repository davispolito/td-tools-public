"""Directory persistence keeps each preset independent and migrates losslessly."""
from __future__ import annotations
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from td_tools.presets.library import PresetLibrary, ConflictError, PresetError, ValidationError
from td_tools.presets.directory import export_directory
from test_preset_library import record, child

class DirectoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'presets'
        self.lib = PresetLibrary(self.root)

    def test_files_named_by_kind_and_name_and_only_selected_file_changes(self) -> None:
        kick = self.lib.save_as('getrich_kick','drum',[record()],{})
        kit = self.lib.save_as('bowmansession','kit',[record()],{},children=[child('kick',preset_id=kick)])
        kitpath = self.root/'drumkits/bowmansession.json'
        before = kitpath.read_bytes(), kitpath.stat().st_mtime_ns
        self.lib.save(kick,1,[record(value=3.5)],{})
        self.assertEqual(before,(kitpath.read_bytes(),kitpath.stat().st_mtime_ns))
        reopened=PresetLibrary(self.root)
        self.assertEqual(reopened.get(kick)['revision'],2)
        self.assertEqual(reopened.get(kit)['children'][0]['child_preset_id'],kick)
        self.assertEqual(len(list(self.root.glob('*/*.json'))),2)

    def test_stale_writer_and_external_edit_are_detected(self) -> None:
        kick=self.lib.save_as('kick','drum',[record()],{})
        stale=PresetLibrary(self.root)
        self.lib.save(kick,1,[record(value=2)],{})
        with self.assertRaises(ConflictError): stale.save(kick,1,[record(value=3)],{})
        self.assertTrue(stale.refresh_if_changed())
        self.assertEqual(stale.get(kick)['records'][0]['constant'],2)
        path=self.root/'drumunits/kick.json'
        path.write_bytes(path.read_bytes()+b'\n')
        with self.assertRaises(ConflictError): stale.save(kick,2,[record()],{})

    def test_failed_replace_keeps_previous_preset(self) -> None:
        kick=self.lib.save_as('kick','drum',[record()],{})
        before=(self.root/'drumunits/kick.json').read_bytes()
        with patch('td_tools.presets.directory.os.replace',side_effect=OSError('injected')):
            with self.assertRaises(PresetError): self.lib.save(kick,1,[record(value=9)],{})
        self.assertEqual((self.root/'drumunits/kick.json').read_bytes(),before)
        self.assertEqual(self.lib.get(kick)['revision'],1)

    def test_legacy_export_preserves_every_snapshot_and_leaves_source_unchanged(self) -> None:
        old=PresetLibrary(Path(self.temp.name)/'legacy.json')
        kick=old.save_as('getrich_kick','drum',[record()],{'kind':'drum'})
        old.save_as('bowmansession','kit',[record()],{},children=[child('kick',preset_id=kick)])
        before=old.path.read_bytes()
        export_directory(old,self.root)
        new=PresetLibrary(self.root)
        self.assertEqual(new.catalog(),old.catalog())
        for row in old.catalog(): self.assertEqual(new.get(row['id']),old.get(row['id']))
        self.assertEqual(old.path.read_bytes(),before)
        with self.assertRaises(ConflictError): export_directory(old,self.root)

    def test_invalid_file_does_not_replace_loaded_state(self) -> None:
        kick=self.lib.save_as('kick','drum',[record()],{})
        (self.root/'drumunits/kick.json').write_text('{}')
        with self.assertRaises(ValidationError): self.lib.refresh_if_changed()
        self.assertEqual(self.lib.get(kick)['revision'],1)

    def test_names_cannot_escape_the_library(self) -> None:
        key=self.lib.save_as('../kick/a','drum',[record()],{})
        self.assertTrue((self.root/'drumunits/..%2Fkick%2Fa.json').exists())
        self.assertEqual(PresetLibrary(self.root).get(key)['name'],'../kick/a')

    def test_dot_kind_is_not_a_parent_directory(self) -> None:
        key = self.lib.save_as('safe', '..', [record()], {})
        self.assertTrue((self.root / '%2E%2E/safe.json').exists())
        self.assertEqual(PresetLibrary(self.root).get(key)['kind'], '..')

    def test_filename_collision_does_not_overwrite_another_kind(self) -> None:
        first = self.lib.save_as('same', 'kit', [record()], {})
        with self.assertRaises(ConflictError):
            self.lib.save_as('same', 'drumkits', [record(value=9)], {})
        self.assertEqual(PresetLibrary(self.root).get(first)['records'][0]['constant'], 1.25)


class SharedDirectoryCacheTests(unittest.TestCase):
    """Owners of one directory validate each content version once (task 0059)."""

    def setUp(self) -> None:
        from td_tools.presets import directory
        self.directory = directory
        directory.clear_directory_cache()
        self.addCleanup(directory.clear_directory_cache)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'presets'
        writer = PresetLibrary(self.root)
        self.kick = writer.save_as('kick', 'drum', [record()], {})
        self.snare = writer.save_as('snare', 'drum', [record(value=2.5)], {})
        directory.clear_directory_cache()

    def counted(self):
        return patch.object(self.directory, '_decode_bundle', wraps=self.directory._decode_bundle)

    def test_many_owners_validate_once_and_unchanged_refresh_decodes_nothing(self) -> None:
        with self.counted() as decode:
            owners = [PresetLibrary(self.root) for _ in range(8)]
            self.assertEqual(decode.call_count, 2)
            decode.reset_mock()
            self.assertFalse(any(o.refresh_if_changed() for o in owners))
            self.assertEqual(decode.call_count, 0)
        self.assertTrue(all(o.catalog() == owners[0].catalog() for o in owners))
        self.assertTrue(all(o.digest == owners[0].digest for o in owners))

    def test_unchanged_refresh_decodes_nothing_even_after_eviction(self) -> None:
        lib = PresetLibrary(self.root)
        self.directory.clear_directory_cache()
        with self.counted() as decode:
            self.assertFalse(lib.refresh_if_changed())
            self.assertEqual(decode.call_count, 0)

    def test_same_size_external_edit_is_detected_and_shared(self) -> None:
        stale, other = PresetLibrary(self.root), PresetLibrary(self.root)
        path = self.root / 'drumunits/kick.json'
        data = path.read_bytes()
        edited = data.replace(b'1.25', b'1.35')
        self.assertEqual(len(data), len(edited))
        path.write_bytes(edited)
        with self.counted() as decode:
            self.assertTrue(stale.refresh_if_changed())
            self.assertTrue(other.refresh_if_changed())
            self.assertEqual(decode.call_count, 2)  # one changed bundle, decoded once, plus its unchanged sibling
        self.assertEqual(other.get(self.kick)['records'][0]['constant'], 1.35)
        self.assertEqual(stale.digest, other.digest)

    def test_add_remove_rename_are_seen(self) -> None:
        lib = PresetLibrary(self.root)
        PresetLibrary(self.root).save_as('tom', 'drum', [record()], {})
        self.assertTrue(lib.refresh_if_changed())
        self.assertEqual(len(lib.catalog()), 3)
        (self.root / 'drumunits/snare.json').rename(self.root / 'drumunits/renamed.json')
        with self.assertRaises(ValidationError):
            lib.refresh_if_changed()
        self.assertEqual(len(lib.catalog()), 3)
        (self.root / 'drumunits/renamed.json').unlink()
        self.assertTrue(lib.refresh_if_changed())
        self.assertEqual({r['name'] for r in lib.catalog()}, {'kick', 'tom'})
        for path in self.root.glob('*/*.json'):
            path.unlink()
        self.assertTrue(lib.refresh_if_changed())
        self.assertEqual((lib.catalog(), lib.digest), ([], None))

    def test_failed_refresh_cannot_poison_other_owners(self) -> None:
        first, second = PresetLibrary(self.root), PresetLibrary(self.root)
        path = self.root / 'drumunits/kick.json'
        good = path.read_bytes()
        path.write_text('{}')
        for owner in (first, second):
            with self.assertRaises(ValidationError):
                owner.refresh_if_changed()
        self.assertEqual(first.get(self.kick)['revision'], 1)
        with self.assertRaises(ValidationError):
            PresetLibrary(self.root)
        path.write_bytes(good)
        self.assertFalse(first.refresh_if_changed())
        self.assertEqual(PresetLibrary(self.root).get(self.kick)['revision'], 1)

    def test_disallowed_symlink_is_rejected_on_every_check(self) -> None:
        lib = PresetLibrary(self.root)
        (self.root / 'drumunits/link.json').symlink_to(self.root / 'drumunits/kick.json')
        for _ in range(2):
            with self.assertRaises(ValidationError):
                lib.refresh_if_changed()
            with self.assertRaises(ValidationError):
                PresetLibrary(self.root)

    def test_adopt_tables_does_not_leak_to_other_owners(self) -> None:
        a, b = PresetLibrary(self.root), PresetLibrary(self.root)
        tables = a.tables
        tables['catalog'][1][2] = 'mutated'
        a.adopt_tables(tables)
        tables['catalog'][2][2] = 'also mutated'
        self.assertEqual({r['name'] for r in b.catalog()}, {'kick', 'snare'})
        self.assertEqual({r['name'] for r in PresetLibrary(self.root).catalog()}, {'kick', 'snare'})
        b.tables['catalog'][1][2] = 'x'
        self.assertEqual({r['name'] for r in b.catalog()}, {'kick', 'snare'})

    def test_two_stale_writers_keep_conflict_protection_with_shared_views(self) -> None:
        a, b = PresetLibrary(self.root), PresetLibrary(self.root)
        a.save(self.kick, 1, [record(value=7)], {})
        with self.assertRaises(ConflictError):
            b.save(self.kick, 1, [record(value=8)], {})
        self.assertTrue(b.refresh_if_changed())
        self.assertEqual(b.save(self.kick, 2, [record(value=9)], {}), 3)

    def test_public_load_returns_detached_copy(self) -> None:
        lib = PresetLibrary(self.root)
        loaded = lib.load()
        loaded['tables']['catalog'][1][2] = 'mutated'
        self.assertEqual({r['name'] for r in PresetLibrary(self.root).catalog()}, {'kick', 'snare'})

    def test_resident_versions_are_bounded(self) -> None:
        d = self.directory
        lib = PresetLibrary(self.root)
        for value in range(5):
            lib.save(self.kick, lib.get(self.kick)['revision'], [record(value=value)], {})
        self.assertLessEqual(sum(1 for k in d._cache if k[0] == str(self.root.resolve())),
                             d._CACHE_MAX_VERSIONS_PER_PATH)
        for index in range(d._CACHE_MAX_ENTRIES + 5):
            other = Path(self.temp.name) / f'lib{index}'
            PresetLibrary(other).save_as('x', 'drum', [record()], {})
        self.assertLessEqual(len(d._cache), d._CACHE_MAX_ENTRIES)
