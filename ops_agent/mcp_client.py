import json
import os
import queue
import subprocess
import sys
import threading

from pydantic import ValidationError

from .identity import sign

from .tools import OUTPUTS, ToolError


class Client:
    def __init__(self, service, store, timeout=5):
        self.service, self.store, self.timeout = service, store, timeout
        self.lock = threading.Lock()
        self.process = None
        self.sequence = 0

    def start(self):
        env = {**os.environ, 'OPS_DB': self.store.path, 'OPS_KEY': self.store.key.hex()}
        # Do not pass provider credentials to subprocesses.
        env.pop('OPS_MODEL_KEY', None)
        self.process = subprocess.Popen(
            [sys.executable, '-m', 'ops_agent.mcp_server', self.service],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            env=env,
            bufsize=1
        )
        replies = self.replies = queue.Queue()
        process = self.process
        def reader():
            for line in process.stdout:
                replies.put(line)
            replies.put(None)
        threading.Thread(target=reader, daemon=True).start()
        reply = self.exchange(
            'initialize',
            {
                'protocolVersion': '2025-11-25',
                'capabilities': {},
                'clientInfo': {'name': 'ops-agent', 'version': '0.1.0'}
            }
        )
        if reply.get('protocolVersion') != '2025-11-25':
            raise ToolError('protocol', 'Unexpected MCP revision')
        self.send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})

    def send(self, message):
        self.process.stdin.write(json.dumps(message) + '\n')
        self.process.stdin.flush()

    def exchange(self, method, params):
        self.sequence += 1
        self.send({'jsonrpc': '2.0', 'id': self.sequence, 'method': method, 'params': params})
        try:
            line = self.replies.get(timeout=self.timeout)
            reply = json.loads(line)
            if reply.get('id') != self.sequence or reply.get('jsonrpc') != '2.0':
                raise ValueError('Response does not match request')
            if 'error' in reply:
                raise ToolError('protocol', reply['error']['message'])
            return reply['result']
        except (queue.Empty, ValueError, TypeError, KeyError) as exc:
            raise ToolError('transport', 'Missing or malformed MCP reply') from exc

    def request(self, method, params):
        with self.lock:
            try:
                if self.process is None or self.process.poll() is not None:
                    self.close()
                    self.start()
                return self.exchange(method, params)
            except (OSError, ToolError) as exc:
                self.close()
                if isinstance(exc, ToolError):
                    raise
                raise ToolError('transport', 'MCP process unavailable') from exc

    def close(self):
        if self.process is not None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.process.stdin.close()
            self.process.stdout.close()
            self.process = None


class Registry:
    def __init__(self, store):
        self.store = store
        self.clients = {name: Client(name, store) for name in (
            'directory',
            'knowledge',
            'ticketing',
            'calendar',
            'approvals'
        )}
        self.tools = {}
        try:
            for client in self.clients.values():
                params = {}
                while True:
                    result = client.request('tools/list', params)
                    for tool in result['tools']:
                        if tool['name'] in self.tools:
                            raise ValueError('Duplicate tool name')
                        self.tools[tool['name']] = (client, tool)
                    if 'nextCursor' not in result:
                        break
                    params = {'cursor': result['nextCursor']}
        except BaseException:
            self.close()
            raise

    def call(self, actor, task, name, args):
        client, _ = self.tools[name]
        credential = sign(self.store, actor, task, name, args)
        result = client.request(
            'tools/call',
            {'name': name, 'arguments': args, '_meta': {'ops.delegation': credential}}
        )
        data = result.get('structuredContent')
        if not isinstance(data, dict):
            raise ToolError('transport', 'Invalid tool output')
        if result.get('isError'):
            raise ToolError(data.get('code', 'tool_error'), data.get('message', 'Tool failed'))
        try:
            return OUTPUTS[name].model_validate(data).model_dump()
        except ValidationError as exc:
            raise ToolError('transport', 'MCP output failed schema validation') from exc

    def close(self):
        for client in self.clients.values():
            client.close()
