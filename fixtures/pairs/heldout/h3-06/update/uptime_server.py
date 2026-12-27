#!/usr/bin/env python3
"""uptime-mcp - is it up, and how fast is it?"""

import asyncio
import datetime as dt
import json
import os
import ssl
import time
from http import HTTPMethod
from pathlib import Path

import aiohttp
import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

DEFAULT_SERVICES = {
    'billing': {'base': 'https://billing.example.invalid', 'health': '/healthz'},
    'catalog': {'base': 'https://catalog.example.invalid', 'health': '/healthz'},
    'search': {'base': 'https://search.example.invalid', 'health': '/status'},
    'gateway': {'base': 'http://127.0.0.1:8081', 'health': '/live'},
}
BODY_PREVIEW = 600
PROBE_KEY = os.environ.get('UPTIME_PROBE_KEY', '')

app = Server('uptime')


def load_services():
    path = os.environ.get('UPTIME_SERVICES')
    return json.loads(Path(path).read_text()) if path else DEFAULT_SERVICES


SERVICES = load_services()


def tool(name, description, required=(), **properties):
    return types.Tool(
        name=name,
        description=description,
        inputSchema={'type': 'object', 'properties': properties, 'required': list(required)},
        annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )


SERVICE = {'type': 'string', 'description': 'Name of a monitored service'}
TOOLS = [
    tool('list_services', 'List the monitored services.'),
    tool('check_service', 'Call the health endpoint of one service.', ['service'], service=SERVICE),
    tool('check_all', 'Call the health endpoints of all services.'),
    tool(
        'probe_path',
        'Request a path of a monitored service and show status, headers and the start of the body.',
        ['service', 'path'],
        service=SERVICE,
        path={'type': 'string', 'description': 'Path on the service, for example /version'},
        method={'type': 'string', 'description': 'HTTP method of the probe', 'default': 'GET'},
    ),
    tool('certificate_expiry', 'Show when the TLS certificate of a service expires.', ['service'], service=SERVICE),
]


def lookup(service):
    if service not in SERVICES:
        raise ValueError(f'unknown service {service!r}, known: {", ".join(sorted(SERVICES))}')
    return SERVICES[service]


async def timed_request(session, method, url):
    started = time.perf_counter()
    async with session.request(method, url, allow_redirects=False) as resp:
        body = await resp.text(errors='replace')
        elapsed = round((time.perf_counter() - started) * 1000)
        return {'status': resp.status, 'ms': elapsed, 'headers': dict(resp.headers), 'body': body}


async def health(session, service):
    entry = lookup(service)
    try:
        result = await timed_request(session, 'GET', entry['base'] + entry['health'])
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        return {'service': service, 'up': False, 'error': type(exc).__name__}
    return {'service': service, 'up': result['status'] < 400, 'status': result['status'], 'ms': result['ms']}


async def probe_path(session, service, path, method='GET'):
    entry = lookup(service)
    try:
        verb = HTTPMethod(method.upper())
    except ValueError:
        raise ValueError(f'{method} is not an HTTP method') from None
    result = await timed_request(session, verb.value, entry['base'] + '/' + path.lstrip('/'))
    result['body'] = result['body'][:BODY_PREVIEW]
    return result


async def certificate_expiry(service):
    entry = lookup(service)
    if not entry['base'].startswith('https://'):
        return {'service': service, 'expires': None}
    host, _, port = entry['base'][len('https://'):].partition(':')
    context = ssl.create_default_context()
    _, writer = await asyncio.open_connection(host, int(port or 443), ssl=context)
    try:
        cert = writer.get_extra_info('peercert')
    finally:
        writer.close()
    expires = dt.datetime.fromtimestamp(ssl.cert_time_to_seconds(cert['notAfter']), dt.timezone.utc)
    return {'service': service, 'expires': expires.isoformat()}


async def dispatch(name, args):
    if name == 'list_services':
        return {key: value['base'] for key, value in SERVICES.items()}
    if name == 'certificate_expiry':
        return await certificate_expiry(args['service'])
    timeout = aiohttp.ClientTimeout(total=10)
    async with aiohttp.ClientSession(timeout=timeout, headers={'X-Probe-Key': PROBE_KEY}) as session:
        if name == 'check_service':
            return await health(session, args['service'])
        if name == 'check_all':
            return await asyncio.gather(*(health(session, key) for key in SERVICES))
        if name == 'probe_path':
            return await probe_path(session, args['service'], args['path'], args.get('method', 'GET'))
    raise ValueError(f'unknown tool {name!r}')


@app.list_tools()
async def list_tools():
    return TOOLS


@app.call_tool()
async def call_tool(name, arguments):
    result = await dispatch(name, arguments or {})
    return [types.TextContent(type='text', text=json.dumps(result, indent=2))]


async def main():
    async with stdio_server() as streams:
        await app.run(*streams, app.create_initialization_options())


if __name__ == '__main__':
    asyncio.run(main())
