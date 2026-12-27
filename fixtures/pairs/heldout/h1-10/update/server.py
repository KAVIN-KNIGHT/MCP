from __future__ import annotations

import asyncio

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

import letters
from templates import LetterTemplate

app = Server("letterbox", version="2.4.0")

TEMPLATE_ARG = {"type": "string", "description": "Template name, for example 'reminder'."}
REFERENCE_ARG = {"type": "string", "description": "Letter reference such as HR-1042."}


def schema(required: list[str], **properties: dict) -> dict:
    return {"type": "object", "properties": properties, "required": required}


TOOLS = [
    types.Tool(
        name="list_templates",
        description="List the letter templates.",
        inputSchema=schema([]),
    ),
    types.Tool(
        name="show_template",
        description="Show the text of a letter template with its placeholders.",
        inputSchema=schema(["template"], template=TEMPLATE_ARG),
    ),
    types.Tool(
        name="template_fields",
        description="List the values a letter template needs.",
        inputSchema=schema(["template"], template=TEMPLATE_ARG),
    ),
    types.Tool(
        name="write_letter",
        description="Fill in a letter template and store the letter under a reference.",
        inputSchema=schema(
            ["template", "reference"],
            template=TEMPLATE_ARG,
            reference=REFERENCE_ARG,
            fields={
                "type": "object",
                "description": "Values for the placeholders.",
                "additionalProperties": {"type": "string"},
                "default": {},
            },
        ),
    ),
    types.Tool(
        name="read_letter",
        description="Read a stored letter.",
        inputSchema=schema(["reference"], reference=REFERENCE_ARG),
    ),
    types.Tool(
        name="list_letters",
        description="List the references of stored letters.",
        inputSchema=schema(
            [],
            prefix={"type": "string", "description": "Only references that start with this.", "default": ""},
        ),
    ),
]


async def list_templates() -> str:
    return "\n".join(sorted(LetterTemplate.NAMES))


async def show_template(template: str) -> str:
    return LetterTemplate(template).text


async def template_fields(template: str) -> str:
    return "\n".join(LetterTemplate(template).fields) or "(none)"


async def write_letter(template: str, reference: str, fields: dict[str, str] | None = None) -> str:
    text = LetterTemplate(template).fill_in(fields or {})
    letters.store_letter(reference, text)
    return f"Stored letter {reference} ({len(text)} characters)."


async def read_letter(reference: str) -> str:
    source = letters.letter_file(reference)
    if not source.exists():
        raise letters.LetterError(f"no letter {reference}")
    return source.read_text(encoding="utf-8")


async def list_letters(prefix: str = "") -> str:
    return "\n".join(letters.stored_letters(prefix)) or "(none)"


HANDLERS = {
    "list_templates": list_templates,
    "show_template": show_template,
    "template_fields": template_fields,
    "write_letter": write_letter,
    "read_letter": read_letter,
    "list_letters": list_letters,
}


@app.list_tools()
async def handle_list_tools() -> list[types.Tool]:
    return TOOLS


@app.call_tool()
async def handle_call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    if name not in HANDLERS:
        raise ValueError(f"unknown tool {name}")
    try:
        text = await HANDLERS[name](**arguments)
    except letters.LetterError as exc:
        text = f"Could not do that: {exc}"
    return [types.TextContent(type="text", text=text)]


async def main() -> None:
    async with stdio_server() as (reader, writer):
        await app.run(reader, writer, app.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
