"""Offline candidate MCP probe; no live credentials or holdout data."""
import ast
import asyncio
import os
import socket
import sys
from contextlib import contextmanager
from pathlib import Path

import uvicorn
from delivery_harness.verification.mock_server import create_mock_server


TRANSPORT_GUIDANCE = '''
Use the following exact transport pattern in app/world_client.py (MCP 2.3.0):
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"},
                                 timeout=30, follow_redirects=False) as http_client:
        async with streamable_http_client(url, http_client=http_client) as (reader, writer, *_):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                result = await session.call_tool(name, arguments=arguments)
The starred remainder is required for compatibility with both 2 and 3 streams.
Use this same transport for all tools. Never swallow authentication or transport
errors into a successful result. Preserve nested exception causes in logs.
For MCP integration preflight, expose app.config.get_settings() and
app.world_client.WorldClient(settings), with async call_tool(name, arguments).
The generic call must support the documented zero-argument read-only world
services (including policy_list when present). Preflight invokes that actual
method against a local synthetic world and checks a returned marker, never live
credentials or business side effects. Do not special-case the probe or bypass
verification. Preserve the data returned by the MCP tool, including nested
Sim Hours response data. Do not cache deferred responses as successful work.
'''


def transport_diagnostics(files):
    for path, source in files.items():
        if not path.startswith('app/') or not path.endswith('.py'):
            continue
        for node in ast.walk(ast.parse(source, filename=path)):
            if not isinstance(node, ast.AsyncWith):
                continue
            for item in node.items:
                value = item.context_expr
                if not isinstance(value, ast.Call):
                    continue
                name = getattr(value.func, 'id', getattr(value.func, 'attr', None))
                target = item.optional_vars
                if name == 'streamable_http_client' and isinstance(target, (ast.Tuple, ast.List)):
                    if len(target.elts) > 2 and not any(isinstance(e, ast.Starred) for e in target.elts):
                        return f'{path}:{node.lineno}: MCP 2.3.0 yields 2 streams; use (reader, writer, *_)'
    return None


def select_probe(mold):
    services = {s.tool_name for s in getattr(mold, 'services', []) if not s.mutating}
    tools = {t['name']: t for t in getattr(mold, 'tool_schemas', []) if isinstance(t, dict) and 'name' in t}
    for name in ['policy_list', *sorted(services - {'policy_list'})]:
        t = tools.get(name)
        if t and not (t.get('inputSchema') or t.get('input_schema') or {}).get('required'):
            return name, t
    return None


class _Server(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        yield
    def install_signal_handlers(self):
        pass


class ProbeWorld:
    def __init__(self, name, schema):
        self.name = name
        self.tools = {name: schema}
        self.calls = []
    async def call(self, name, arguments):
        if name != self.name or arguments != {}:
            raise ValueError('Unexpected probe invocation')
        self.calls.append(name)
        return {'ok': True, 'data': {'status': 'ok', 'response': {'harness_probe': 'roundtrip-ok'}}, 'error': None, 'grade': None}


_CHILD = '''
import asyncio, json, sys
from app.config import get_settings
from app.world_client import WorldClient
async def main():
    result = await WorldClient(get_settings()).call_tool(sys.argv[1], {})
    if getattr(result, 'is_error', False):
        raise RuntimeError('Generated client reported an MCP tool error')
    result = getattr(result, 'structured_content', result)
    if 'roundtrip-ok' not in json.dumps(result, default=str):
        raise RuntimeError('Generated MCP client lost the response marker')
asyncio.run(main())
'''


async def probe_candidate(artifact, mold, state_dir):
    selected = select_probe(mold)
    if selected is None:
        # No suitable real zero-argument tool; static transport check still runs.
        return False
    name, schema = selected
    world = ProbeWorld(name, schema)
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen(128)
    listener.setblocking(False)
    port = listener.getsockname()[1]
    server = _Server(uvicorn.Config(create_mock_server(world), log_level='warning', access_log=False, lifespan='off'))
    task = asyncio.create_task(server.serve(sockets=[listener]))
    process = None
    try:
        async with asyncio.timeout(10):
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError('Mock MCP server stopped before startup')
                await asyncio.sleep(.025)
        env = {'PATH': os.environ['PATH'], 'HOME': str(state_dir), 'LANG': 'C.UTF-8',
               'PYTHONDONTWRITEBYTECODE': '1', 'TEST_MODE': 'true', 'PORT': '8000',
               'PRODUCT_ID': mold.product_id, 'PRODUCT_VERSION': mold.version,
               'WORLD_MCP_URL': f'http://127.0.0.1:{port}/mcp', 'WORLD_TOKEN': 'offline-probe-token',
               'PRODUCT_STATE_DIR': str(state_dir)}
        process = await asyncio.create_subprocess_exec(sys.executable, '-c', _CHILD, name,
                    cwd=artifact.path, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            _, stderr = await asyncio.wait_for(process.communicate(), 20)
        except asyncio.TimeoutError as err:
            process.kill()
            await process.wait()
            raise RuntimeError('Generated MCP client probe timed out') from err
        if process.returncode or world.calls != [name]:
            raise RuntimeError('Generated MCP round trip failed: ' + stderr.decode(errors='replace')[-6000:])
        return True
    finally:
        if process is not None and process.returncode is None:
            process.kill()
            await process.wait()
        server.should_exit = True
        try:
            await asyncio.wait_for(task, 5)
        except asyncio.TimeoutError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        listener.close()
