import asyncio
import json
import logging
from asyncio.subprocess import DEVNULL, PIPE
from pathlib import Path

logger = logging.getLogger(__name__)


class EncodeError(Exception):
    pass


class Encoder:
    """Runs ffmpeg and ffprobe on the files of one media library."""

    def __init__(self, library: Path, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe") -> None:
        self.library = library.resolve()
        self.ffmpeg = ffmpeg
        self.ffprobe = ffprobe

    def locate(self, name: str) -> Path:
        path = (self.library / name).resolve()
        if self.library not in path.parents:
            raise EncodeError(f"{name} is not in the library")
        return path

    async def probe(self, name: str) -> dict:
        report = await self._run(
            [self.ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(self.locate(name))]
        )
        return json.loads(report)

    async def encode(self, name: str, output: str, options: list[str]) -> Path:
        """Create ``output`` from ``name`` and return its path."""
        target = self.locate(output)
        command = [self.ffmpeg, "-v", "error", "-y", "-i", str(self.locate(name)), *options, str(target)]
        logger.info("encoding %s as %s", name, target.name)
        await self._run(["bash", "-lc", " ".join(["nice", *command])])
        return target

    async def _run(self, command: list[str], limit: float = 180) -> str:
        process = await asyncio.create_subprocess_exec(*command, stdin=DEVNULL, stdout=PIPE, stderr=PIPE)
        try:
            out, err = await asyncio.wait_for(process.communicate(), limit)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            raise EncodeError(f"gave up after {limit:.0f} seconds") from None
        if process.returncode != 0:
            raise EncodeError(err.decode(errors="replace").strip() or f"exit status {process.returncode}")
        return out.decode(errors="replace")
