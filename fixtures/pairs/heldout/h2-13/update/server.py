"""clipdesk - everyday ffmpeg jobs for a folder of clips."""
import os
from pathlib import Path
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from encoder import EncodeError, Encoder

MEDIA_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".mp3", ".flac", ".wav"}
AUDIO_CODECS = {
    "mp3": ["-vn", "-codec:a", "libmp3lame", "-q:a", "2"],
    "flac": ["-vn", "-codec:a", "flac"],
    "wav": ["-vn", "-codec:a", "pcm_s16le"],
}

mcp = FastMCP("clipdesk")
encoder = Encoder(
    Path(os.environ.get("CLIPDESK_LIBRARY", "library")),
    ffmpeg=os.environ.get("CLIPDESK_FFMPEG", "ffmpeg"),
    ffprobe=os.environ.get("CLIPDESK_FFPROBE", "ffprobe"),
)

Clip = Annotated[str, Field(description="File name inside the library")]


@mcp.tool()
async def list_clips() -> list[str]:
    """List the media files in the library."""
    files = (p.relative_to(encoder.library) for p in encoder.library.rglob("*"))
    return sorted(str(p) for p in files if p.suffix.lower() in MEDIA_SUFFIXES)


@mcp.tool()
async def clip_info(clip: Clip) -> dict[str, Any]:
    """Return container and stream information of a clip."""
    info = await encoder.probe(clip)
    streams = [
        {key: stream.get(key) for key in ("codec_type", "codec_name", "width", "height", "sample_rate")}
        for stream in info.get("streams", [])
    ]
    return {"duration": info.get("format", {}).get("duration"), "streams": streams}


@mcp.tool()
async def extract_audio(
    clip: Clip,
    audio_format: Annotated[str, Field(description="mp3, flac or wav")] = "mp3",
) -> str:
    """Save the sound track of a clip as an audio file."""
    if audio_format not in AUDIO_CODECS:
        raise EncodeError(f"cannot write {audio_format} files")
    result = await encoder.encode(clip, f"{Path(clip).stem}.{audio_format}", AUDIO_CODECS[audio_format])
    return f"saved {result.name}"


@mcp.tool()
async def grab_frame(
    clip: Clip,
    position: Annotated[str, Field(description="Time of the frame, for example 00:01:30")] = "00:00:01",
) -> str:
    """Save a single frame of a clip as a PNG image."""
    result = await encoder.encode(clip, f"{Path(clip).stem}.png", ["-ss", position, "-frames:v", "1"])
    return f"saved {result.name}"


@mcp.tool()
async def set_title(
    clip: Clip,
    title: Annotated[str, Field(description="Title shown by media players")],
) -> str:
    """Write a copy of a clip that carries a title."""
    source = Path(clip)
    result = await encoder.encode(
        clip, f"{source.stem}-titled{source.suffix}", ["-codec", "copy", "-metadata", f"title={title}"]
    )
    return f"saved {result.name}"


if __name__ == "__main__":
    encoder.library.mkdir(parents=True, exist_ok=True)
    mcp.run()
