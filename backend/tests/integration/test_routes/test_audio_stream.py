import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is required")
@pytest.mark.parametrize("extension", ["mp3", "flac"])
async def test_audio_transcode_has_no_interactive_stdin_errors(
    testapp, tmp_path, extension
):
    from beets_flask.server.routes.library.audio import transcode_to_webm

    path = Path(__file__).parents[2] / "data" / "audio" / f"test.{extension}"
    if extension == "flac":
        # The repository FLAC fixture only contains metadata, not audio frames.
        path = tmp_path / "real.flac"
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-loglevel",
                "error",
                "-i",
                str(Path(__file__).parents[2] / "data/audio/test.mp3"),
                str(path),
            ],
            check=True,
        )
    stream = await transcode_to_webm(str(path))
    output = b"".join([chunk async for chunk in stream])
    assert output.startswith(b"\x1aE\xdf\xa3")  # WebM EBML header
    assert len(output) > 1000
