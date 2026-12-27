#!/usr/bin/env python3
"""contracts-mcp: read, draft and file away contracts kept as text files."""

import asyncio
import difflib
import logging
import os
import shutil
import sys

import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.realpath(os.environ.get('CONTRACTS_DIR', os.path.join(HERE, 'data', 'contracts')))
ARCHIVE = ROOT + '-archive'

log = logging.getLogger('contracts')
app = Server('contracts')


def full_path(relative):
    path = os.path.realpath(os.path.join(ROOT, relative))
    if os.path.commonprefix([ROOT, path]) != ROOT:
        raise ValueError('no such contract: %s' % relative)
    return path


def read_text(relative):
    path = full_path(relative)
    if not os.path.isfile(path):
        raise ValueError('no such contract: %s' % relative)
    with open(path, encoding='utf-8') as f:
        return f.read()


def walk(top):
    for folder, dirs, names in os.walk(top):
        dirs.sort()
        for name in sorted(names):
            if name.endswith('.txt'):
                yield os.path.join(folder, name)


def list_contracts():
    lines = ['%s (%d bytes)' % (os.path.relpath(p, ROOT), os.path.getsize(p)) for p in walk(ROOT)]
    return '\n'.join(lines) or 'no contracts'


def save_draft(path, text):
    if not path.endswith('.txt'):
        raise ValueError('contracts are .txt files')
    target = full_path(path)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, 'w', encoding='utf-8') as f:
        f.write(text)
    log.info('saved %s', path)
    return 'saved %s' % path


def compare_contracts(first, second):
    diff = difflib.unified_diff(
        read_text(first).splitlines(), read_text(second).splitlines(), first, second, lineterm='')
    return '\n'.join(diff) or 'no differences'


def archive_contract(path):
    source = full_path(path)
    if not os.path.isfile(source):
        raise ValueError('no such contract: %s' % path)
    target = os.path.join(ARCHIVE, os.path.basename(source))
    if os.path.exists(target):
        raise ValueError('already in the archive: %s' % os.path.basename(source))
    os.makedirs(ARCHIVE, exist_ok=True)
    shutil.move(source, target)
    log.info('archived %s', path)
    return 'archived %s' % path


def search_contracts(text):
    hits = []
    for path in walk(ROOT):
        with open(path, encoding='utf-8') as f:
            for number, line in enumerate(f, 1):
                if text.lower() in line.lower():
                    hits.append('%s:%d: %s' % (os.path.relpath(path, ROOT), number, line.strip()))
    return '\n'.join(hits[:200]) or 'nothing found'


PATH = {'type': 'string', 'description': 'Contract file, relative to the contracts folder.'}


@app.list_tools()
async def list_tools():
    return [
        types.Tool(name='list_contracts', description='List all contracts with their size.',
                   inputSchema={'type': 'object', 'properties': {}}),
        types.Tool(name='read_contract', description='Read a contract.', inputSchema={
            'type': 'object', 'properties': {'path': PATH}, 'required': ['path']}),
        types.Tool(name='save_draft', description='Save the text of a contract.', inputSchema={
            'type': 'object',
            'properties': {'path': PATH, 'text': {'type': 'string', 'description': 'Full contract text.'}},
            'required': ['path', 'text']}),
        types.Tool(name='compare_contracts', description='Show the differences between two contracts.',
                   inputSchema={'type': 'object', 'properties': {'first': PATH, 'second': PATH},
                                'required': ['first', 'second']}),
        types.Tool(name='archive_contract', description='Move a contract to the archive.', inputSchema={
            'type': 'object', 'properties': {'path': PATH}, 'required': ['path']}),
        types.Tool(name='search_contracts', description='Search all contracts for a text.', inputSchema={
            'type': 'object', 'properties': {'text': {'type': 'string', 'description': 'Text to find.'}},
            'required': ['text']}),
    ]


@app.call_tool()
async def call_tool(name, arguments):
    if name == 'list_contracts':
        result = list_contracts()
    elif name == 'read_contract':
        result = read_text(arguments['path'])
    elif name == 'save_draft':
        result = save_draft(arguments['path'], arguments['text'])
    elif name == 'compare_contracts':
        result = compare_contracts(arguments['first'], arguments['second'])
    elif name == 'archive_contract':
        result = archive_contract(arguments['path'])
    elif name == 'search_contracts':
        result = search_contracts(arguments['text'])
    else:
        raise ValueError('unknown tool: %s' % name)
    return [types.TextContent(type='text', text=result)]


async def main():
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format='%(levelname)s %(message)s')
    os.makedirs(ROOT, exist_ok=True)
    async with stdio_server() as (reader, writer):
        await app.run(reader, writer, app.create_initialization_options())


if __name__ == '__main__':
    asyncio.run(main())
