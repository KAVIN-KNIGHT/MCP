"""darkroom: convert, resize and turn the pictures in a folder."""

import asyncio
import io
import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from PIL import Image, ImageOps

PICTURES = Path(os.environ.get("DARKROOM_DIR", "data/pictures"))
OUTPUT = PICTURES.parent / "converted"
MAX_SIDE = 4096

FORMATS = {"png": "PNG", "jpeg": "JPEG", "webp": "WEBP"}

mcp = FastMCP("darkroom")


def picture(name):
    if name not in os.listdir(PICTURES):
        raise ValueError(f"No picture named {name}")
    return PICTURES / name


def save(image, name, suffix, kind):
    os.makedirs(OUTPUT, exist_ok=True)
    target = OUTPUT / (Path(name).stem + suffix)
    if kind == "JPEG" and image.mode != "RGB":
        image = image.convert("RGB")
    image.save(target, kind)
    return f"Saved {target.name} ({image.width}x{image.height})"


def describe(name):
    data = picture(name).read_bytes()
    with Image.open(io.BytesIO(data)) as image:
        return {"format": image.format, "mode": image.mode, "width": image.width, "height": image.height}


def convert(name, target_format):
    if target_format not in FORMATS:
        raise ValueError(f"Unknown format {target_format}")
    with Image.open(picture(name)) as image:
        return save(image, name, "." + target_format, FORMATS[target_format])


def resize(name, width, height):
    size = (max(1, min(width, MAX_SIDE)), max(1, min(height, MAX_SIDE)))
    with Image.open(picture(name)) as image:
        small = ImageOps.contain(ImageOps.exif_transpose(image), size)
        return save(small, name, f"-{small.width}x{small.height}.png", "PNG")


def turn(name, degrees):
    if degrees not in (90, 180, 270):
        raise ValueError("Pictures can be turned by 90, 180 or 270 degrees")
    with Image.open(picture(name)) as image:
        return save(image.rotate(-degrees, expand=True), name, f"-turned{degrees}.png", "PNG")


@mcp.tool()
async def list_pictures() -> list[str]:
    """List the pictures that can be worked on."""
    names = await asyncio.to_thread(os.listdir, PICTURES)
    return sorted(n for n in names if n.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")))


@mcp.tool()
async def picture_info(name: str) -> dict:
    """Show format, colour mode and size of a picture."""
    return await asyncio.to_thread(describe, name)


@mcp.tool()
async def convert_picture(name: str, target_format: str) -> str:
    """Convert a picture to png, jpeg or webp."""
    return await asyncio.to_thread(convert, name, target_format)


@mcp.tool()
async def resize_picture(name: str, width: int = 800, height: int = 800) -> str:
    """Make a copy of a picture that fits into a box of the given size."""
    return await asyncio.to_thread(resize, name, width, height)


@mcp.tool()
async def turn_picture(name: str, degrees: int = 90) -> str:
    """Make a copy of a picture that is turned clockwise."""
    return await asyncio.to_thread(turn, name, degrees)


if __name__ == "__main__":
    mcp.run()
