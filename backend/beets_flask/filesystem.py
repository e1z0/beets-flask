"""Shared inbox traversal rules."""

import errno
import os
from fnmatch import fnmatch
from pathlib import Path

from beets_flask.logger import log

SYNOLOGY_IGNORES = ("#recycle", "@eaDir", "@SynoEAStream")


def is_ignored(path: str | Path) -> bool:
    """Check every path component against inbox ignore patterns."""
    from beets_flask.config import get_config

    patterns = [*get_config().ignore_globs, *SYNOLOGY_IGNORES]
    return any(
        fnmatch(part, pattern) for part in Path(path).parts for pattern in patterns
    )


def walk_inbox(path: str | Path):
    """Walk readable inbox directories, pruning ignored subtrees."""

    def onerror(error):
        log.warning("Skipping unreadable directory %s: %s", error.filename, error)

    for root, dirs, files in os.walk(path, onerror=onerror):
        dirs[:] = [d for d in dirs if not is_ignored(Path(root) / d)]
        files = [f for f in files if not is_ignored(Path(root) / f)]
        yield root, dirs, files


def _remove_obsolete_synology_cache(directory: Path) -> None:
    """Discard recognized generated cache files only in an otherwise empty folder."""
    entries = list(directory.iterdir())
    if not entries or any(entry.name != "@eaDir" for entry in entries):
        return
    metadata = directory / "@eaDir"
    if metadata.is_symlink() or not metadata.is_dir():
        return
    directories = []
    generated = []
    for root, dirs, files in os.walk(metadata, followlinks=False):
        path = Path(root)
        if any((path / name).is_symlink() for name in [*dirs, *files]):
            return
        if any(
            name != "SYNOINDEX_MEDIA_INFO"
            and not name.startswith(
                ("SYNOAUDIO_", "SYNOPHOTO_THUMB_", "SYNOFILE_THUMB_")
            )
            for name in files
        ):
            return
        directories.append(path)
        generated.extend(path / name for name in files)
    for file in generated:
        file.unlink(missing_ok=True)
    for path in reversed(directories):
        path.rmdir()


def remove_empty_directories(
    root: str | Path, *, preserve_root: bool = True
) -> list[Path]:
    """Prune empty trees and obsolete Synology caches; preserve all user files."""
    root = Path(root)
    if root.is_symlink() or is_ignored(root):
        return []
    directories = [Path(path) for path, _, _ in walk_inbox(root)]
    removed = []
    for directory in reversed(directories):
        if (preserve_root and directory == root) or directory.is_symlink():
            continue
        try:
            _remove_obsolete_synology_cache(directory)
            directory.rmdir()
            removed.append(directory)
        except OSError as error:
            if error.errno not in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST):
                log.warning(
                    "Could not remove empty source directory %s: %s", directory, error
                )
    return removed


def cleanup_moved_sources(paths: list[str | bytes]) -> None:
    """Prune emptied source trees and parents, stopping at configured inbox roots."""
    from beets_flask.config import get_config

    roots = [
        Path(folder["path"]).resolve()
        for folder in get_config()["gui"]["inbox"]["folders"].flatten().values()
    ]
    parents = {Path(os.fsdecode(path)).parent.resolve() for path in paths}
    for parent in sorted(parents, key=lambda path: len(path.parts), reverse=True):
        boundaries = [root for root in roots if parent.is_relative_to(root)]
        if not boundaries or is_ignored(parent):
            continue
        boundary = max(boundaries, key=lambda path: len(path.parts))
        if parent == boundary:
            continue
        remove_empty_directories(parent, preserve_root=False)
        # An album may have been nested under now-empty artist/disc folders.
        ancestor = parent.parent
        while ancestor != boundary and ancestor.is_relative_to(boundary):
            if ancestor.is_symlink() or is_ignored(ancestor):
                break
            try:
                _remove_obsolete_synology_cache(ancestor)
                ancestor.rmdir()
            except OSError:
                break
            ancestor = ancestor.parent
