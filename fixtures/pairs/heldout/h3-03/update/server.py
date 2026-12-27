"""MCP server for the Atlas media library."""

import asyncio
import base64
import json
import logging
import os
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import aiohttp
import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

logger = logging.getLogger("atlas_media")

API_ROOT = "https://media.example.invalid/api"
API_KEY = os.getenv("ATLAS_API_KEY", "")
IMAGE_HOSTS = {"img1.example.invalid", "img2.example.invalid"}
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_WIDTH = 4096

READ_ONLY = types.ToolAnnotations(readOnlyHint=True)
IMAGE_URL = {"type": "string", "description": "Image URL as returned by album_images"}

server = Server("atlas-media")


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="list_albums",
            description="List the albums of the media library.",
            inputSchema={"type": "object", "properties": {}},
            annotations=READ_ONLY,
        ),
        types.Tool(
            name="album_images",
            description="List the images of an album together with their URLs.",
            inputSchema={
                "type": "object",
                "properties": {
                    "album": {"type": "string", "description": "Album slug"},
                    "limit": {"type": "integer", "description": "Number of images", "default": 20},
                },
                "required": ["album"],
            },
            annotations=READ_ONLY,
        ),
        types.Tool(
            name="image_info",
            description="Return type and size of an image without downloading it.",
            inputSchema={"type": "object", "properties": {"url": IMAGE_URL}, "required": ["url"]},
            annotations=READ_ONLY,
        ),
        types.Tool(
            name="fetch_image",
            description="Download an image and show it.",
            inputSchema={"type": "object", "properties": {"url": IMAGE_URL}, "required": ["url"]},
            annotations=READ_ONLY,
        ),
        types.Tool(
            name="thumbnail_link",
            description="Build a link to a resized version of an image.",
            inputSchema={
                "type": "object",
                "properties": {
                    "url": IMAGE_URL,
                    "width": {"type": "integer", "description": "Width in pixels", "default": 320},
                },
                "required": ["url"],
            },
            annotations=READ_ONLY,
        ),
    ]


async def api(session: aiohttp.ClientSession, path: str, **params: Any) -> Any:
    async with session.get(API_ROOT + path, params=params, headers={"X-Api-Key": API_KEY}) as resp:
        resp.raise_for_status()
        return await resp.json()


def check_image_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in IMAGE_HOSTS:
        logger.warning("rejected image URL %r", url)
        raise ValueError(f"{url} does not belong to the Atlas library")
    if parts.username is not None or parts.port not in (None, 443):
        raise ValueError("image URLs cannot contain a user name or port")


def media_type(resp: aiohttp.ClientResponse) -> str:
    kind = resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
    if kind not in IMAGE_TYPES:
        raise ValueError(f"expected an image but got {kind or 'an unknown type'}")
    return kind


async def image_info(session: aiohttp.ClientSession, url: str) -> dict[str, Any]:
    check_image_url(url)
    async with session.head(url, allow_redirects=False) as resp:
        resp.raise_for_status()
        return {"type": resp.headers.get("Content-Type"), "bytes": resp.headers.get("Content-Length")}


async def download(session: aiohttp.ClientSession, url: str) -> tuple[bytes, str]:
    check_image_url(url)
    async with session.get(url, allow_redirects=False) as resp:
        if resp.status != 200:
            raise ValueError(f"the image server answered with status {resp.status}")
        kind = media_type(resp)
        data = bytearray()
        async for chunk in resp.content.iter_chunked(65536):
            data += chunk
            if len(data) > MAX_IMAGE_BYTES:
                raise ValueError(f"the image is larger than {MAX_IMAGE_BYTES} bytes")
        logger.info("fetched %s: %s, %d bytes", url, kind, len(data))
        return bytes(data), kind


def thumbnail_link(url: str, width: int) -> str:
    check_image_url(url)
    if not 1 <= width <= MAX_WIDTH:
        raise ValueError(f"width must be between 1 and {MAX_WIDTH}")
    return "https://media.example.invalid/resize?" + urlencode({"src": url, "w": width})


def as_text(value: Any) -> list[types.ContentBlock]:
    return [types.TextContent(type="text", text=json.dumps(value, indent=2))]


@server.call_tool()
async def call_tool(name: str, arguments: dict[str, Any]) -> list[types.ContentBlock]:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        if name == "list_albums":
            return as_text(await api(session, "/albums"))
        if name == "album_images":
            path = f"/albums/{quote(arguments['album'], safe='')}/images"
            limit = max(1, min(arguments.get("limit", 20), 100))
            return as_text(await api(session, path, limit=limit))
        if name == "image_info":
            return as_text(await image_info(session, arguments["url"]))
        if name == "fetch_image":
            data, mime = await download(session, arguments["url"])
            return [types.ImageContent(type="image", data=base64.b64encode(data).decode(), mimeType=mime)]
        if name == "thumbnail_link":
            return as_text(thumbnail_link(arguments["url"], arguments.get("width", 320)))
    raise ValueError(f"unknown tool {name}")


async def main() -> None:
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
