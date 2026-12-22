from __future__ import annotations

import os
import re
from abc import ABC, abstractmethod
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from fnmatch import fnmatch
from functools import lru_cache
from pathlib import Path
from typing import (
    Literal,
)

from beets.importer import (
    ArchiveImportTask,
)
from beets.importer.tasks import (
    MULTIDISC_MARKERS,
    MULTIDISC_PAT_FMT,
    albums_in_dir,
)
from beets.util import bytestring_path
from cachetools import Cache, TTLCache, cached
from natsort import os_sorted

from beets_flask.dirhash_custom import archive_hash, dirhash_c
from beets_flask.filesystem import is_ignored, walk_inbox
from beets_flask.logger import log
from beets_flask.utility import AUDIO_EXTENSIONS

# Regex pattern to exclude hidden files (files starting with ".")
audio_regex = re.compile(
    r".*\.(" + "|".join(AUDIO_EXTENSIONS) + ")$",
    re.IGNORECASE,
)


@dataclass
class FileSystemItem(ABC):
    """Base class for file system items."""

    type: Literal["file", "directory", "archive"]
    full_path: str
    hash: str

    # If beets has marked this folder as an album, or, if its a file, archives can be
    # imported. Singletons (importing music files directly) is not supported yet.
    is_album: bool

    @property
    def path(self) -> Path:
        # For convenience, to get `full_path` as a Path object,
        # but in the frontend and sqlite database, we use strings (full_path).
        return Path(self.full_path)

    @path.setter
    def path(self, value: Path) -> None:
        self.full_path = str(value)

    @classmethod
    @abstractmethod
    def from_path(
        cls, path: Path | str, cache: Cache[str, bytes] | None = None
    ) -> FileSystemItem:
        """Create a FileSystemItem object from a path."""
        raise NotImplementedError("This method should be implemented in subclasses.")


def fs_item_from_path(
    path: Path | str,
    cache: Cache[str, bytes] | None = None,
    subdirs: bool = True,
    music_only: bool = False,
) -> File | Folder | Archive:
    """Create a _specific_ FileSystemItem from a path."""
    if isinstance(path, str):
        path = Path(path)

    if path.is_dir():
        return Folder.from_path(
            path, cache=cache, subdirs=subdirs, music_only=music_only
        )
    elif is_audio_file(path):
        # Archive sniffers can mistake padded audio headers for an empty TAR.
        return File.from_path(path, cache=cache)
    elif is_archive_file(path):
        return Archive.from_path(path, cache=cache)
    else:
        return File.from_path(path, cache=cache)


def _matches_patterns(s: str, patterns: list[str]) -> bool:
    """Check if a string matches any of the given patterns."""
    return any(fnmatch(s, pat) for pat in patterns)


@dataclass
class Folder(FileSystemItem):
    children: Sequence[FileSystemItem]

    def __init__(
        self,
        children: Sequence[FileSystemItem],
        full_path: str,
        hash: str,
        is_album: bool = False,
    ):
        super().__init__(
            full_path=full_path,
            hash=hash,
            is_album=is_album,
            type="directory",
        )
        self.children = children

    @classmethod
    def from_path(
        cls,
        path: Path | str,
        cache: Cache[str, bytes] | None = None,
        subdirs=True,
        music_only: bool = False,
    ) -> Folder:
        """Create a Folder object from a path."""

        if isinstance(path, str):
            path = Path(path)

        if not path.is_dir():
            raise FileNotFoundError(f"Path `{path}` does not exist or is no directory.")

        path = path.resolve()

        album_folders = all_album_folders(path, subdirs=subdirs)

        # Cache for the dirhash function
        if cache is None:
            cache = Cache(maxsize=2**16)

        # Object that contains all tree elements, because
        # we need to fill top down but iterate buttom up
        lookup: dict[str, Folder] = dict()

        # Prune ignored trees before descending, then build children bottom-up.
        for dirpath, dirnames, filenames in reversed(list(walk_inbox(path))):
            _dirnames = dirnames
            _filenames = filenames

            # As we iterate from bottom to top, we can access the elements from
            # the lookup table as they are already created
            children: list[FileSystemItem] = [
                lookup[os.path.join(dirpath, sub_dir)]
                for sub_dir in os_sorted(_dirnames)
                if os.path.join(dirpath, sub_dir) in lookup
            ]

            # Add all files to children
            for filename in os_sorted(_filenames):
                full_path = os.path.join(dirpath, filename)
                if music_only and not (
                    is_audio_file(full_path) or archive_has_audio(full_path)
                ):
                    continue
                # Here, we know this not a folder, so we can use fs_item_from_path.
                try:
                    children.append(
                        fs_item_from_path(path=os.path.abspath(full_path), cache=cache)
                    )
                except OSError as error:
                    log.warning("Skipping unreadable file %s: %s", full_path, error)

            if music_only and not children and dirpath != str(path):
                continue

            # Add current directory to lookup
            lookup[dirpath] = Folder(
                children=children,
                full_path=os.path.abspath(dirpath),
                hash=dirhash_c(
                    dirpath,
                    cache,
                    filter_regex=audio_regex,  # Only hash audio files
                ).hex(),
                is_album=Path(dirpath) in album_folders,
            )

        return lookup[str(path)]

    def walk(self) -> Iterator[FileSystemItem]:
        """Walk the folder and yield all files and folders."""
        yield self
        for child in self.children:
            if isinstance(child, Folder):
                yield from child.walk()
            else:
                yield child


@dataclass
class Archive(FileSystemItem):
    # Defaults to true, as we assume that we can import an archive as an album
    is_album: bool = True

    def __init__(self, full_path: str, hash: str):
        super().__init__(
            full_path=full_path,
            hash=hash,
            is_album=True,  # Archives are always considered albums
            type="archive",
        )

    @classmethod
    def from_path(
        cls, path: Path | str, cache: Cache[str, bytes] | None = None
    ) -> Archive:
        """Create an Archive object from a path."""
        if isinstance(path, str):
            path = Path(path)

        if not is_archive_file(path):
            raise FileNotFoundError(f"Path `{path}` is not an archive file.")

        if cache is None:
            cache = Cache(maxsize=2**16)

        return cls(
            full_path=str(path.resolve()),
            hash=archive_hash(path, cache=cache).hex(),
        )


def is_archive_file(path: Path | str) -> bool:
    """Check if a file is an archive file based on its extension."""
    return ArchiveImportTask.is_archive(str(path))


def is_audio_file(path: Path | str) -> bool:
    """Recognize supported audio filename extensions, excluding video containers."""
    return Path(path).suffix.lower().lstrip(".") in AUDIO_EXTENSIONS


def archive_has_audio(path: Path | str) -> bool:
    """Check archive member names without extracting files."""
    try:
        path = Path(path)
        if path.suffix.lower() not in {
            ".zip",
            ".tar",
            ".gz",
            ".bz2",
            ".xz",
            ".rar",
            ".7z",
            ".tgz",
            ".tbz2",
            ".txz",
        }:
            return False
        stat = path.stat()
        return _archive_has_audio(str(path), stat.st_size, stat.st_mtime_ns)
    except (OSError, ValueError) as error:
        log.debug("Cannot inspect music archive %s: %s", path, error)
        return False


@lru_cache(maxsize=1024)
def _archive_has_audio(path: str, size: int, mtime_ns: int) -> bool:
    # Size and modification time invalidate cached archive inventories.
    try:
        for path_test, handler in ArchiveImportTask.handlers:
            if not path_test(path):
                continue
            with handler(path, mode="r") as archive:
                if hasattr(archive, "namelist"):
                    names = archive.namelist()
                elif hasattr(archive, "getnames"):
                    names = archive.getnames()
                else:
                    return False
                return any(
                    is_audio_file(name)
                    and not name.endswith(("/", "\\"))
                    and not is_ignored(name)
                    for name in names
                )
    except Exception as error:
        log.debug("Cannot inspect music archive %s: %s", path, error)
    return False


@dataclass
class File(FileSystemItem):
    def __init__(self, full_path: str):
        super().__init__(
            full_path=full_path,
            hash="",  # Files do not have a hash atm (maybe later we can add a hash)
            is_album=False,  # Files are not considered albums
            type="file",
        )

    @classmethod
    def from_path(
        cls, path: Path | str, cache: Cache[str, bytes] | None = None
    ) -> File:
        """Create a File object from a path."""
        if isinstance(path, str):
            path = Path(path)

        if not path.is_file():
            raise FileNotFoundError(f"Path `{path}` is not a file.")

        full_path = str(path.resolve())

        return cls(
            full_path=full_path,
        )


@cached(cache=TTLCache(maxsize=1024, ttl=900), info=True)
def path_to_folder(root_dir: Path | str, subdirs=True) -> Folder:
    """Generate our nested dict structure for the specified path.

    Parameters
    ----------
    root_dir : str
        The root directory to start from.
    subdirs : bool, optional
        Whether to mark qualifying subfolders of an album as album folders themselves. If true, e.g. for `/album/CD1/track.mp3` both `/album/` and `/album/CD1/` are flagged. Defaults to True.

    Returns
    -------
        dict: The nested dict structure.
    """

    return Folder.from_path(root_dir, subdirs=subdirs, music_only=True)


def album_folders_from_track_paths(
    track_paths: list[Path] | list[str], use_parent_for_multidisc: bool = True
) -> list[Path]:
    """Get all album folders from a list of paths to files.

    Parameters
    ----------
    track_paths : list[Path]
        list of track paths, e.g. mp3 files.
    use_parent_for_multidisc : bool, optional
        When files are in an album folder that might be a multi-disc folder (e.g. `/album/cd1`),
        return the parent (`/album`) instead of the lowest-level-folder (`/cd1`). Defaults to True.

    Returns
    -------
        list[str]: album folders
    """

    folders_to_check: set[Path] = set()
    album_folders: set[Path] = set()
    for path in track_paths:
        if is_ignored(path):
            continue
        # FIXME: For backwards compatibility, we allow a string as input
        if isinstance(path, str):
            path = Path(path)

        # Move imports remove the original files before watchdog events are
        # handled. A vanished track is not a directory to recurse into.
        if not path.exists():
            continue

        if is_archive_file(path):
            if archive_has_audio(path):
                album_folders.add(path.resolve())
        elif path.is_file():
            folders_to_check.add(path.parent.resolve())
        else:
            # just to be nice and manage directories instead of files
            folders_to_check.add(path.resolve())

    for folder in folders_to_check:
        afs = all_album_folders(folder, subdirs=True)
        for af in afs:
            album_folders.add(af)

    if use_parent_for_multidisc:
        parents: set[Path] = set()
        children: set[Path] = set()
        for folder in album_folders:
            if is_within_multi_dir(folder):
                parents.add(folder.parent)
                children.add(folder)

        album_folders = album_folders - children
        album_folders = album_folders.union(parents)

    return sorted(album_folders, key=lambda s: str(s).lower())


def is_album_folder(path: Path | str):
    """Check if a path is an album folder.

    Returns true if the path is detected as an album by beets, or if it is an archive file.
    -------
    path : Path | str
        The path to check, can be a folder, file or archive.

    Note
    ----
    Except in tests, we dont use this function yet.
    Its logic is duplicated in `all_album_folders`. (We should consolidate.)
    """
    path = Path(path).resolve()
    root = path.parent if is_archive_file(path) else path
    return path in all_album_folders(root, subdirs=True)


def all_album_folders(root_dir: Path | str, subdirs: bool = False) -> list[Path]:
    """
    Get all album folders from a given root dir.

    Parameters
    ----------
    root_dir : str
        toppath, highest level to start searching.
    subdirs : bool, optional
        Whether to return subfolders of an album that themselves would qualify.
        E.g. a `CD1` folder. Defaults to False.

    Returns
    -------
        list[Path]
    """

    # FIXME: For backwards compatibility, we allow a string as input
    if isinstance(root_dir, str):
        root_dir = Path(root_dir)

    if is_ignored(root_dir):
        return []

    folders: list[bytes] = []
    for paths, items in albums_in_dir(bytestring_path(root_dir.absolute())):
        items = [item for item in items if not is_ignored(os.fsdecode(item))]
        audio = [item for item in items if is_audio_file(os.fsdecode(item))]
        if not audio:
            folders.extend(
                item for item in items if archive_has_audio(os.fsdecode(item))
            )
            continue

        # Beets groups multidisc directories before reading their media. Only
        # retain directories containing audio, including their album parent.
        paths = [
            directory
            for directory in paths
            if any(
                Path(os.fsdecode(item)).is_relative_to(os.fsdecode(directory))
                for item in audio
            )
        ]
        if not paths:
            continue

        if subdirs:
            folders.extend(p for p in paths)
        else:
            # the top-level path is always the first in the list
            # however, there is an edgecase, if we have a rogue element in a multi-disc folder:
            # - artist/album/should_not_be_here.mp3
            # - artist/album/CD1/track.mp3
            # - artist/album/CD2/track.mp3
            # -> then albums_in_dir returns [album], [CD1, CD2] so that picking the first element is wrong.
            # we would want all 3: album, CD1 and CD2. but in this case, the parent `album` should already
            # be in our set when we check [CD1, CD2]
            if os.path.dirname(paths[0]) in folders:
                folders.extend(p for p in paths)
            else:
                folders.append(paths[0])

    return [Path(os.fsdecode(f)) for f in folders if not is_ignored(os.fsdecode(f))]


def is_within_multi_dir(path: Path | str) -> bool:
    """
    Minimal version of beets heuristic to check if a string matches a multi-disc pattern.

    E.g. "My Album CD1" or "Disc 2" will return True
    """

    # FIXME: For backwards compatibility, we allow a string as input
    if isinstance(path, str):
        path = Path(path)

    path_str = path.name  # Use pathlib to get the basename

    for marker in MULTIDISC_MARKERS:
        p = MULTIDISC_PAT_FMT.replace(b"%s", marker)
        marker_pat = re.compile(p, re.I)
        match = marker_pat.match(path_str.encode("utf-8"))
        if match:
            return True
    return False


def _directory_stats(path: Path, *, size: bool) -> int:
    """Measure accessible entries without invoking platform-specific commands."""
    try:
        root_stat = path.stat()
        total = root_stat.st_size if size else 1
        if not path.is_dir():
            return total
        for root, dirs, files in walk_inbox(path):
            for name in [*dirs, *files]:
                try:
                    stat = (Path(root) / name).lstat()
                    total += stat.st_size if size else 1
                except OSError as error:
                    log.warning("Skipping unreadable entry %s: %s", name, error)
        return total
    except OSError as error:
        log.warning("Cannot measure directory %s: %s", path, error)
        return -1


@cached(cache=TTLCache(maxsize=1024, ttl=60), info=True)
def dir_size(path: Path) -> int:
    """Return the apparent size of accessible, non-ignored directory content."""
    return _directory_stats(path, size=True)


@cached(cache=TTLCache(maxsize=1024, ttl=60), info=True)
def dir_files(path: Path) -> int:
    """Count accessible, non-ignored entries, including the root directory."""
    return _directory_stats(path, size=False)


def clear_cache():
    """Clear the cache for all cached functions."""
    path_to_folder.cache.clear()  # type: ignore
    dir_size.cache.clear()  # type: ignore
    dir_files.cache.clear()  # type: ignore


__all__ = ["dir_size", "fs_item_from_path"]
