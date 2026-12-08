"""Small stdio MCP server for the 2025-11-25 protocol revision."""
import json
import os
import sys

from pydantic import ValidationError

from .db import Store
from .identity import verify
from .tools import OUTPUTS, TOOLS, ToolError, perform

VERSION = '2025-11-25'


def dispatch(store, service, method, params):
    if method == 'initialize':
        return {
            'protocolVersion': VERSION,
            'capabilities': {'tools': {'listChanged': False}},
            'serverInfo': {'name': service, 'version': '0.1.0'}
        }
    if method == 'ping':
        return {}
    if method == 'tools/list':
        names = sorted(TOOLS[service])
        cursor = params.get('cursor')
        offset = int(cursor) if cursor is not None else 0
        if offset < 0 or offset > len(names):
            raise ValueError('Invalid cursor')
        page = names[offset:offset + 2]
        result = {'tools': [{
            'name': name,
            'description': TOOLS[service][name][2],
            'inputSchema': TOOLS[service][name][0].model_json_schema(),
            'outputSchema': OUTPUTS[name].model_json_schema()
        } for name in page]}
        if offset + 2 < len(names):
            result['nextCursor'] = str(offset + 2)
        return result
    if method == 'tools/call':
        name, args = params['name'], params.get('arguments', {})
        if name not in TOOLS[service]:
            raise ValueError('Unknown tool')
        try:
            actor, task = verify(store, params.get('_meta', {}).get('ops.delegation', ''), name, args)
            data = perform(store, service, name, args, actor, task)
            return tool_result(OUTPUTS[name].model_validate(data).model_dump())
        except PermissionError:
            return tool_result({'code': 'forbidden', 'message': 'Invalid delegation'}, True)
        except ValidationError:
            return tool_result(
                {'code': 'invalid_arguments', 'message': 'Tool argument validation failed'},
                True
            )
        except ToolError as exc:
            return tool_result({'code': exc.code, 'message': str(exc)}, True)
    raise LookupError('Method not found')


def tool_result(data, error=False):
    return {
        'content': [{'type': 'text', 'text': json.dumps(data)}],
        'structuredContent': data,
        'isError': error
    }


def main():
    service = sys.argv[1]
    store = Store(os.environ['OPS_DB'], bytes.fromhex(os.environ['OPS_KEY']))
    for line in sys.stdin:
        request = None
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or request.get('jsonrpc') != '2.0':
                raise ValueError('Invalid JSON-RPC envelope')
            if 'id' not in request:
                continue
            result = dispatch(store, service, request['method'], request.get('params', {}))
            response = {'result': result}
        except LookupError:
            response = {'error': {'code': -32601, 'message': 'Method not found'}}
        except (ValueError, KeyError, TypeError):
            response = {'error': {'code': -32602, 'message': 'Invalid request parameters'}}
        except Exception:
            response = {'error': {'code': -32603, 'message': 'Internal tool error'}}
        print(
            json.dumps({
                'jsonrpc': '2.0',
                'id': request.get('id') if isinstance(request, dict) else None,
                **response
            }),
            flush=True
        )


if __name__ == '__main__':
    main()
