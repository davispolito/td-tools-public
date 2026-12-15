"""One independently published preset bundle per kind/name file."""
from __future__ import annotations

import hashlib
import os
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import quote

from .library import (
    HEADERS, ConflictError, DurabilityError, PresetError, ValidationError,
    _decode_bundle, _empty_bundle, _encode_bundle, _exclusive_lock,
    _fsync_directory, _validate_bundle,
)

KIND_FOLDERS = {'kit': 'drumkits', 'drum': 'drumunits', 'keyboard': 'keyboards'}


def _path_component(value: str) -> str:
    """Make a single portable path component, never a traversal segment."""
    encoded = quote(value, safe='')
    if encoded in {'.', '..'}:
        encoded = encoded.replace('.', '%2E')
    elif encoded.endswith('.'):
        encoded = encoded[:-1] + '%2E'
    reserved = {'CON', 'PRN', 'AUX', 'NUL'}
    reserved.update('COM' + str(i) for i in range(10))
    reserved.update('LPT' + str(i) for i in range(10))
    if encoded.split('.')[0].upper() in reserved:
        encoded = '_' + encoded
    return encoded


def preset_path(root: Path, row: list[str]) -> Path:
    """Encode separators and reserved characters without exposing IDs in filenames."""
    folder = KIND_FOLDERS.get(row[1], _path_component(row[1]))
    return root / folder / (_path_component(row[2]) + '.json')


def split_bundle(bundle: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Keep the existing validated snapshot schema in each self-contained file."""
    return {
        row[0]: _validate_bundle({
            **bundle, 'generation': int(row[3]),
            'tables': {name: [header] + [r for r in bundle['tables'][name][1:] if r[0] == row[0]]
                       for name, header in HEADERS.items()},
        }) for row in bundle['tables']['catalog'][1:]
    }


class DirectorySnapshot(NamedTuple):
    """One validated, immutable-by-convention view of a preset directory.

    ``bundle`` may be shared by every owner of the same resolved path and
    content version. Holders must replace it, never mutate it in place.
    """

    bundle: dict[str, Any]
    digest: str | None


_CACHE_MAX_ENTRIES = 32
_CACHE_MAX_VERSIONS_PER_PATH = 2
_cache: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()
_cache_lock = threading.Lock()


def clear_directory_cache() -> None:
    """Drop every resident validated directory version."""
    with _cache_lock:
        _cache.clear()


def _cache_get(key: tuple[str, str]) -> dict[str, Any] | None:
    with _cache_lock:
        bundle = _cache.get(key)
        if bundle is not None:
            _cache.move_to_end(key)
        return bundle


def _cache_put(key: tuple[str, str], bundle: dict[str, Any]) -> None:
    with _cache_lock:
        _cache[key] = bundle
        _cache.move_to_end(key)
        same_path = [k for k in _cache if k[0] == key[0]]
        for old in same_path[:-_CACHE_MAX_VERSIONS_PER_PATH]:
            del _cache[old]
        while len(_cache) > _CACHE_MAX_ENTRIES:
            _cache.popitem(last=False)


def capture_directory(root: Path) -> tuple[str | None, list[tuple[Path, bytes]]]:
    """Read the sorted preset files once and compute the content digest.

    The digest covers each relative path and its bytes (None when empty), so it
    is identical to hashing the same files in a separate pass.
    """
    paths = sorted(root.glob('*/*.json')) if root.exists() else []
    files: list[tuple[Path, bytes]] = []
    digest = hashlib.sha256()
    for path in paths:
        if path.is_symlink() or path.parent.is_symlink():
            raise ValidationError(f'Preset symlinks are not supported: {path}')
        data = path.read_bytes()
        files.append((path, data))
        digest.update(path.relative_to(root).as_posix().encode('utf-8') + b'\0' + data + b'\0')
    return (digest.hexdigest() if files else None), files


def _validate_captured(root: Path, files: list[tuple[Path, bytes]]) -> dict[str, Any]:
    """Validate captured bytes into one catalog; nothing is exposed on failure."""
    bundle = _empty_bundle()
    ids: set[str] = set()
    for path, data in files:
        part = _decode_bundle(data)
        rows = part['tables']['catalog'][1:]
        if len(rows) != 1:
            raise ValidationError(f'Expected exactly one preset: {path}')
        row = rows[0]
        if row[0] in ids:
            raise ValidationError(f'Duplicate preset ID: {row[0]}')
        ids.add(row[0])
        if preset_path(root, row) != path:
            raise ValidationError(f'Preset path does not match its kind and name: {path}')
        for table in HEADERS:
            bundle['tables'][table].extend(part['tables'][table][1:])
        bundle['generation'] += int(row[3])
    for table in HEADERS:
        bundle['tables'][table][1:] = sorted(bundle['tables'][table][1:])
    return _validate_bundle(bundle)


def snapshot_from_capture(root: Path, digest: str | None,
                          files: list[tuple[Path, bytes]]) -> DirectorySnapshot:
    """Return the shared validated view for this digest, decoding only on a miss."""
    if digest is None:
        return DirectorySnapshot(_empty_bundle(), None)
    key = (str(root.resolve()), digest)
    bundle = _cache_get(key)
    if bundle is None:
        bundle = _validate_captured(root, files)
        _cache_put(key, bundle)
    return DirectorySnapshot(bundle, digest)


def read_directory(root: Path) -> tuple[dict[str, Any], str | None]:
    """Validate every preset before exposing a new catalog; ignore root legacy backups."""
    digest, files = capture_directory(root)
    snapshot = snapshot_from_capture(root, digest, files)
    return snapshot.bundle, snapshot.digest


def publish_directory(library: Any, candidate: dict[str, Any]) -> None:
    """Atomically replace the single changed preset, retaining disk conflict checks."""
    root = library.path
    root.mkdir(parents=True, exist_ok=True)
    before, after = split_bundle(library._bundle), split_bundle(candidate)
    changed = [pid for pid, value in after.items() if before.get(pid) != value]
    if set(before) - set(after) or len(changed) != 1:
        raise ValidationError('A directory save must change exactly one preset')
    part = after[changed[0]]
    path = preset_path(root, part['tables']['catalog'][1])
    temporary: Path | None = None
    published = False
    try:
        with (root / '.presets.lock').open('a+b') as lock, _exclusive_lock(lock):
            if read_directory(root)[1] != library._digest:
                raise ConflictError('Preset library changed on disk; reload before saving')
            path.parent.mkdir(exist_ok=True)
            if path.exists() and _decode_bundle(path.read_bytes())['tables']['catalog'][1][0] != changed[0]:
                raise ConflictError(f'Preset filename collision: {path}')
            payload = _encode_bundle(part)
            descriptor, filename = tempfile.mkstemp(prefix='.' + path.name, suffix='.tmp', dir=path.parent)
            temporary = Path(filename)
            with os.fdopen(descriptor, 'wb') as output:
                output.write(payload)
                output.flush()
                os.fsync(output.fileno())
            if temporary.read_bytes() != payload or _decode_bundle(payload) != part:
                raise ValidationError('Staged preset read-back did not match')
            if read_directory(root)[1] != library._digest:
                raise ConflictError('Preset library changed during staging; reload before saving')
            os.replace(temporary, path)
            temporary = None
            published = True
            library._bundle, library._digest = read_directory(root)
            _fsync_directory(path.parent)
            _fsync_directory(root)
    except OSError as exc:
        if published:
            raise DurabilityError(f'Preset published, but durability is unconfirmed: {exc}') from exc
        raise PresetError(f'Preset save failed before publication: {exc}') from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def export_directory(library: Any, destination: str | os.PathLike[str]) -> None:
    """Publish a verified migration to a new folder, leaving the source untouched.

    The caller switches its configuration only after this succeeds. Existing
    destinations are refused so a migration never overwrites another library.
    """
    target = Path(destination)
    if target.exists():
        raise ConflictError(f'Migration destination already exists: {target}')
    target.parent.mkdir(parents=True, exist_ok=True)
    snapshots = split_bundle(library._bundle)
    with tempfile.TemporaryDirectory(prefix='.preset-migration-', dir=target.parent) as temporary:
        staged = Path(temporary) / 'library'
        staged.mkdir()
        for part in snapshots.values():
            path = preset_path(staged, part['tables']['catalog'][1])
            path.parent.mkdir(exist_ok=True)
            if path.exists():
                raise ConflictError(f'Preset filename collision: {path.name}')
            with path.open('xb') as output:
                output.write(_encode_bundle(part))
                output.flush()
                os.fsync(output.fileno())
        verified, _digest = read_directory(staged)
        if verified['tables'] != library.tables:
            raise ValidationError('Migrated preset data did not match the source')
        for folder in staged.iterdir():
            _fsync_directory(folder)
        _fsync_directory(staged)
        if target.exists():
            raise ConflictError(f'Migration destination already exists: {target}')
        if library.refresh_if_changed():
            raise ConflictError('Source library changed during migration; retry from refreshed data')
        os.rename(staged, target)
        _fsync_directory(target.parent)
