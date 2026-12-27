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
MAX_IMAGE_BYTES = 5 * 1024 * 1024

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
        raise ValueError(f"not an image of this library: {url}")


async def image_info(session: aiohttp.ClientSession, url: str) -> dict[str, Any]:
    check_image_url(url)
    async with session.head(url, allow_redirects=False) as resp:
        resp.raise_for_status()
        return {"type": resp.headers.get("Content-Type"), "bytes": resp.headers.get("Content-Length")}


async def download(session: aiohttp.ClientSession, url: str) -> tuple[bytes, str]:
    check_image_url(url)
    async with session.get(url, allow_redirects=False) as resp:
        if resp.status != 200:
            raise ValueError(f"image server answered {resp.status}")
        data = bytearray()
        async for chunk in resp.content.iter_chunked(65536):
            data += chunk
            if len(data) > MAX_IMAGE_BYTES:
                raise ValueError("image is too large")
        logger.info("downloaded %s (%d bytes)", url, len(data))
        return bytes(data), resp.headers.get("Content-Type", "image/jpeg")


def as_text(value: Any) -> list[types.ContentBlock]:
    return [types.TextContent(type="text", text=json.dumps(value, indent=2))]


@server.call_tool()
async def call_tool(name: str, arguments: dict[str, Any]) -> list[types.ContentBlock]:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        if name == "list_albums":
            return as_text(await api(session, "/albums"))
        if name == "album_images":
            path = f"/albums/{quote(arguments['album'], safe='')}/images"
            return as_text(await api(session, path, limit=arguments.get("limit", 20)))
        if name == "image_info":
            return as_text(await image_info(session, arguments["url"]))
        if name == "fetch_image":
            data, mime = await download(session, arguments["url"])
            return [types.ImageContent(type="image", data=base64.b64encode(data).decode(), mimeType=mime)]
        if name == "thumbnail_link":
            check_image_url(arguments["url"])
            query = urlencode({"src": arguments["url"], "w": arguments.get("width", 320)})
            return as_text(f"https://media.example.invalid/resize?{query}")
    raise ValueError(f"unknown tool {name}")


async def main() -> None:
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
