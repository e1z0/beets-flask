from unittest.mock import patch

from beets_flask.filesystem import cleanup_moved_sources, remove_empty_directories


def test_recursive_cleanup_preserves_files_links_and_ignored_trees(tmp_path):
    root = tmp_path / "inbox"
    (root / "empty" / "nested").mkdir(parents=True)
    (root / "album" / "empty").mkdir(parents=True)
    (root / "album" / "cover.jpg").write_bytes(b"cover")
    (root / "#recycle" / "empty").mkdir(parents=True)
    outside = tmp_path / "outside"
    (outside / "empty").mkdir(parents=True)
    (root / "link").symlink_to(outside, target_is_directory=True)
    removed = remove_empty_directories(root)
    assert len(removed) == 3
    assert root.is_dir()
    assert not (root / "empty").exists()
    assert (root / "album" / "cover.jpg").read_bytes() == b"cover"
    assert (root / "#recycle" / "empty").is_dir()
    assert (root / "link").is_symlink()
    assert (outside / "empty").is_dir()


def test_move_cleanup_stops_at_inbox_boundary(tmp_path):
    root = tmp_path / "inbox"
    parent = root / "artist" / "album"
    (parent / "empty" / "nested").mkdir(parents=True)
    other = tmp_path / "outside"
    other.mkdir()

    class Folders:
        def flatten(self):
            return {"music": {"path": str(root)}}

    config = {"gui": {"inbox": {"folders": Folders()}}}
    with patch("beets_flask.config.get_config", return_value=config):
        # is_ignored uses the real configuration.
        with patch("beets_flask.filesystem.is_ignored", return_value=False):
            cleanup_moved_sources(
                [str(parent / "moved.mp3").encode(), str(other / "track.mp3")]
            )
    assert root.is_dir()
    assert not (root / "artist").exists()
    assert other.is_dir()


def test_synology_cache_only_removed_when_no_user_files_remain(tmp_path):
    for album in ["moved", "has-audio", "unknown-cache"]:
        metadata = tmp_path / album / "@eaDir" / "track.mp3"
        metadata.mkdir(parents=True)
        (metadata / "SYNOINDEX_MEDIA_INFO").write_bytes(b"generated")
        (metadata / "SYNOAUDIO_01APIC_03.jpg").write_bytes(b"thumbnail")
    (tmp_path / "has-audio" / "track.mp3").write_bytes(b"audio")
    (tmp_path / "unknown-cache" / "@eaDir" / "precious.txt").write_text("keep")
    remove_empty_directories(tmp_path)
    assert not (tmp_path / "moved").exists()
    assert (tmp_path / "has-audio" / "track.mp3").read_bytes() == b"audio"
    assert (
        tmp_path / "has-audio" / "@eaDir" / "track.mp3" / "SYNOINDEX_MEDIA_INFO"
    ).is_file()
    assert (
        tmp_path / "unknown-cache" / "@eaDir" / "precious.txt"
    ).read_text() == "keep"
    assert (
        tmp_path / "unknown-cache" / "@eaDir" / "track.mp3" / "SYNOINDEX_MEDIA_INFO"
    ).is_file()
