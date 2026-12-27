"""darkroom: convert, resize and turn the pictures in a folder."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from enum import Enum
from pathlib import Path
from typing import TypeVar

from mcp.server.fastmcp import FastMCP
from PIL import Image, ImageOps

PICTURES = Path(os.environ.get("DARKROOM_DIR", "data/pictures"))
OUTPUT = PICTURES.parent / "converted"
MAX_SIDE = 4 * 1024
SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}

T = TypeVar("T")


class OutputFormat(Enum):
    PNG = "png"
    JPEG = "jpeg"
    WEBP = "webp"


mcp = FastMCP("darkroom")
workers = asyncio.Semaphore(2)


async def in_thread(func: Callable[..., T], *args: object) -> T:
    """Run a picture job outside the event loop, two at a time."""
    async with workers:
        return await asyncio.to_thread(func, *args)


def picture(name: str) -> Path:
    with os.scandir(PICTURES) as entries:
        for entry in entries:
            if entry.name == name and entry.is_file():
                return Path(entry.path)
    raise ValueError(f"There is no picture named {name}")


def save(image: Image.Image, name: str, ending: str, kind: OutputFormat = OutputFormat.PNG) -> str:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    target = OUTPUT / f"{Path(name).stem}{ending}.{kind.value}"
    if kind is OutputFormat.JPEG and image.mode != "RGB":
        image = image.convert("RGB")
    image.save(target, kind.name)
    return f"Saved {target.name} ({image.width}x{image.height})"


def describe(name: str) -> dict:
    # Only the header is read here, not the whole file.
    with Image.open(picture(name)) as image:
        return {"format": image.format, "mode": image.mode, "width": image.width, "height": image.height}


def convert(name: str, target_format: str) -> str:
    kind = OutputFormat(target_format)
    with Image.open(picture(name)) as image:
        return save(image, name, "", kind)


def clamp_side(side: int) -> int:
    return max(1, min(side, MAX_SIDE))


def resize(name: str, width: int, height: int) -> str:
    with Image.open(picture(name)) as image:
        upright = ImageOps.exif_transpose(image)
        small = ImageOps.contain(upright, (clamp_side(width), clamp_side(height)))
        return save(small, name, f"-{small.width}x{small.height}")


def turn(name: str, degrees: int) -> str:
    if degrees not in {90, 180, 270}:
        raise ValueError("A picture can only be turned by 90, 180 or 270 degrees")
    with Image.open(picture(name)) as image:
        return save(image.rotate(-degrees, expand=True), name, f"-turned{degrees}")


@mcp.tool()
async def list_pictures() -> list[str]:
    """List the pictures that can be worked on."""
    names = await in_thread(os.listdir, PICTURES)
    return sorted(name for name in names if Path(name).suffix.lower() in SUFFIXES)


@mcp.tool()
async def picture_info(name: str) -> dict:
    """Show format, colour mode and size of a picture."""
    return await in_thread(describe, name)


@mcp.tool()
async def convert_picture(name: str, target_format: str) -> str:
    """Convert a picture to png, jpeg or webp."""
    return await in_thread(convert, name, target_format)


@mcp.tool()
async def resize_picture(name: str, width: int = 800, height: int = 800) -> str:
    """Make a copy of a picture that fits into a box of the given size."""
    return await in_thread(resize, name, width, height)


@mcp.tool()
async def turn_picture(name: str, degrees: int = 90) -> str:
    """Make a copy of a picture that is turned clockwise."""
    return await in_thread(turn, name, degrees)


if __name__ == "__main__":
    mcp.run()
