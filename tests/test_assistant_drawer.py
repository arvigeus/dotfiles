"""Local assistant service boundaries, SSE failures and the compact drawer."""

import configparser
import contextlib
import http.server
import io
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from collections import namedtuple
from pathlib import Path
from unittest.mock import patch

import support

sys.path.insert(0, str(support.DESKTOP / 'drawers/assistant'))
backend = support.load(
    'desktop_assistant', support.DESKTOP / 'drawers/assistant/backend.py'
)
# Nothing in these tests, or in the modules importing this one, may write the
# real catalogue cache; routed() gives each test its own as well.
CATALOGUE_CACHE = tempfile.TemporaryDirectory()
backend.catalogue_cache = lambda: Path(CATALOGUE_CACHE.name) / 'catalogue.json'

# GGUF metadata, which the router reports once a model's files are complete.
TRAINED_CONTEXT = 262144


def preset(
    name='local',
    tags=('chat',),
    state='unloaded',
    downloaded=True,
    repository=None,
    context=32768,
):
    """A router entry from the desktop's models.ini."""
    if repository is None:
        repository = f'fixture/{name}-GGUF:Q4_K_M'
    args = ['/usr/bin/llama-server', '--host', '127.0.0.1', '--port', '41001']
    args += ['--alias', name, '--offline', '--sleep-idle-seconds', '600']
    if repository:
        args += ['--hf-repo', repository]
    if context:
        args += ['--ctx-size', str(context)]
    devices = [
        dict(name='ROCm0', model=400_000_000, context=1_000_000, compute=0),
        dict(name='CPU', model=100_000_000, context=0, compute=0),
    ]
    return dict(
        id=name,
        object='model',
        owned_by='llamacpp',
        created=1,
        source='preset',
        tags=list(tags),
        status=dict(value=state, args=args, preset=f'[{name}]\nhf-repo = {repository}'),
        context_length=TRAINED_CONTEXT if downloaded else None,
        memory=dict(
            min=dict(n_ctx=4096, devices=devices),
            max=dict(n_ctx=65536, devices=devices),
        )
        if downloaded
        else None,
        can_remove=False,
    )


def cached(identifier, state='unloaded'):
    """A Hugging Face cache entry, or a download listed under its reference."""
    complete = state not in ('downloading', 'incomplete')
    return dict(
        id=identifier,
        object='model',
        owned_by='llamacpp',
        created=1,
        source='cache',
        tags=[],
        status=dict(value=state, args=['/usr/bin/llama-server', '-hf', identifier]),
        context_length=TRAINED_CONTEXT if complete else None,
        memory=None,
        can_remove=True,
    )


def option(row, flag):
    args = row['status'].get('args') or []
    return next((args[i + 1] for i in range(len(args) - 1) if args[i] == flag), '')


def same_reference(wanted, identifier):
    """A reference without a tag names the repository's default files."""
    repo, _, tag = wanted.casefold().partition(':')
    other, _, other_tag = identifier.casefold().partition(':')
    return repo == other and (not tag or tag == other_tag)


Seen = namedtuple('Seen', 'method path query body authorization')


class FakeRouter:
    """A loopback llama.cpp router (1.1.1 routes) that records every request.

    Downloads finish after `download_polls` listings (never when None), or end
    incomplete when `failing`. A router built with listening=False has its port
    bound but refuses connections until listen(), like a starting service.
    """

    def __init__(self, *rows, listening=True, key='', download_polls=None):
        self.rows = json.loads(json.dumps(rows))
        self.key = key
        self.download_polls = download_polls
        self.failing = False
        self.seen = []
        self.replies = iter(())
        self.completions = []
        self.busy = {}
        self.progress = {}
        self.n_ctx = {}
        self.woken = []
        self.stale = set()
        self.polls = {}
        self.hold = 5.0
        self.lock = threading.RLock()
        self.closing = threading.Event()
        router = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def answer(self):
                router.answer(self)

            do_GET = do_POST = do_DELETE = answer

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(
            ('127.0.0.1', 0), Handler, bind_and_activate=False
        )
        self.server.server_bind()
        self.port = self.server.server_address[1]
        self.url = f'http://127.0.0.1:{self.port}'
        self.thread = None
        if listening:
            self.listen()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def listen(self):
        if self.thread:
            return
        self.server.server_activate()
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs=dict(poll_interval=0.05)
        )
        self.thread.daemon = True
        self.thread.start()

    def close(self):
        self.closing.set()
        if self.thread:
            self.server.shutdown()
            self.thread = None
        self.server.server_close()

    def row(self, identifier):
        return next((row for row in self.rows if row['id'] == identifier), None)

    def requests(self, method, path):
        return [
            seen for seen in self.seen if (seen.method, seen.path) == (method, path)
        ]

    def writes(self):
        """State-changing requests in order, with their target."""
        return [
            (seen.method, seen.path, seen.body or seen.query)
            for seen in self.seen
            if seen.method != 'GET'
        ]

    @staticmethod
    def send(handler, body, status=200, content_type='application/json'):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        handler.send_response(status)
        handler.send_header('Content-Type', content_type)
        handler.send_header('Content-Length', str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)

    @staticmethod
    def error(status, message, kind='invalid_request_error'):
        return dict(
            status=status,
            body=dict(error=dict(code=status, message=message, type=kind)),
        )

    def finish(self, identifier):
        row = self.row(identifier)
        if self.failing:
            row['status']['value'] = 'incomplete'
            return
        # The router lists finished files under the preset that names them.
        self.rows.remove(row)
        for other in self.rows:
            if other['source'] == 'preset' and same_reference(
                option(other, '--hf-repo'), identifier
            ):
                other.update(context_length=TRAINED_CONTEXT, memory=preset()['memory'])
                self.stale.discard(other['id'])

    def wake(self, row, query):
        # Only autoload=false keeps the router from starting a stopped instance.
        if query.get('autoload') != 'false' and row['status']['value'] in (
            'unloaded',
            'sleeping',
        ):
            row['status']['value'] = 'loading'
            self.woken.append(row['id'])

    def route(self, method, path, query, body):
        if method == 'GET' and path == '/health':
            return dict(body=dict(status='ok'))
        if method == 'GET' and path == '/models':
            if query.get('reload') == '1':
                for row in self.rows:
                    if row['id'] in self.stale:
                        row.update(context_length=None, memory=None)
                self.stale.clear()
            for row in list(self.rows):
                if row['status']['value'] != 'downloading':
                    continue
                self.polls[row['id']] = self.polls.get(row['id'], 0) + 1
                if (
                    self.download_polls is not None
                    and self.polls[row['id']] >= self.download_polls
                ):
                    self.finish(row['id'])
            return dict(body=dict(object='list', data=self.rows))
        if method == 'POST' and path == '/models':
            row = self.row(body['model'])
            if row and row['status']['value'] == 'incomplete':
                # An interrupted download resumes from its partial files.
                row['status']['value'] = 'downloading'
            elif row:
                return self.error(400, 'model is already listed')
            else:
                self.rows.append(cached(body['model'], 'downloading'))
            return dict(body=dict(success=True))
        if method == 'POST' and path == '/models/unload':
            row = self.row(body['model'])
            if not row:
                return self.error(404, 'model not found', 'not_found_error')
            state = row['status']['value']
            if state == 'downloading':
                # Cancelling discards the partial files but keeps the entry.
                row['status']['value'] = 'incomplete'
            elif state in ('loading', 'loaded', 'sleeping'):
                row['status']['value'] = 'unloaded'
            else:
                return self.error(400, 'model is not running')
            return dict(body=dict(success=True))
        if method == 'DELETE' and path == '/models':
            identifier = query.get('model', '')
            row = self.row(identifier)
            if row and row['source'] == 'preset':
                return self.error(400, 'model is not removable')
            if row:
                if row['status']['value'] == 'downloading':
                    return self.error(400, 'model is downloading')
                self.rows.remove(row)
                return dict(body=dict(success=True))
            owners = [
                row
                for row in self.rows
                if row['source'] == 'preset'
                and type(row['context_length']) is int
                and row['id'] not in self.stale
                and same_reference(option(row, '--hf-repo'), identifier)
            ]
            if not owners:
                return self.error(404, 'model not found', 'not_found_error')
            if any(
                row['status']['value'] in ('loading', 'loaded', 'sleeping')
                for row in owners
            ):
                return self.error(400, 'model is in use')
            # Its presets keep describing the deleted files until a rescan.
            self.stale.update(row['id'] for row in owners)
            return dict(body=dict(success=True))
        if method == 'GET' and path in ('/metrics', '/props'):
            row = self.row(query.get('model', ''))
            if not row:
                return self.error(404, 'model not found', 'not_found_error')
            self.wake(row, query)
            if row['status']['value'] != 'loaded':
                return self.error(400, 'model is not loaded')
            if path == '/props':
                size = self.n_ctx.get(row['id']) or int(
                    option(row, '--ctx-size') or 4096
                )
                return dict(
                    body=dict(
                        default_generation_settings=dict(n_ctx=size, params={}),
                        total_slots=1,
                        model_alias=row['id'],
                    )
                )
            processing, deferred = self.busy.get(row['id'], (0, 0))
            text = (
                '# HELP llamacpp:prompt_tokens_total Number of prompt tokens processed.\n'
                '# TYPE llamacpp:prompt_tokens_total counter\n'
                'llamacpp:prompt_tokens_total 120\n'
                '# HELP llamacpp:requests_processing Number of requests processing.\n'
                '# TYPE llamacpp:requests_processing gauge\n'
                f'llamacpp:requests_processing {processing}\n'
                '# HELP llamacpp:requests_deferred Number of requests deferred.\n'
                '# TYPE llamacpp:requests_deferred gauge\n'
                f'llamacpp:requests_deferred {deferred}\n'
            )
            return dict(body=text.encode(), content_type='text/plain; version=0.0.4')
        if method == 'POST' and path == '/apply-template':
            rendered = dict(messages=body['messages'], tools=body.get('tools'))
            return dict(body=dict(prompt=json.dumps(rendered)))
        if method == 'POST' and path == '/tokenize':
            count = math.ceil(len(body['content']) / 4) + bool(body.get('add_special'))
            return dict(body=dict(tokens=list(range(count))))
        if method == 'POST' and path == '/v1/chat/completions':
            self.completions.append(body)
            row = self.row(body.get('model'))
            if not row:
                return self.error(400, 'model not found')
            if type(row['context_length']) is not int or row['id'] in self.stale:
                # Presets load offline: missing files fail instead of downloading.
                return self.error(
                    500, 'failed to load model: files are missing', 'server_error'
                )
            reply = next(self.replies, None)
            if reply is None:
                return self.error(500, 'no scripted reply', 'server_error')
            return dict(reply=reply)
        return self.error(404, 'File Not Found', 'not_found_error')

    def answer(self, handler):
        raw = handler.rfile.read(int(handler.headers.get('Content-Length') or 0))
        parts = urllib.parse.urlsplit(handler.path)
        query = dict(urllib.parse.parse_qsl(parts.query))
        body = json.loads(raw) if raw else None
        authorization = handler.headers.get('Authorization')
        with self.lock:
            self.seen.append(
                Seen(handler.command, parts.path, query, body, authorization)
            )
            if (
                self.key
                and parts.path != '/health'
                and authorization != 'Bearer ' + self.key
            ):
                response = self.error(401, 'Invalid API Key', 'authentication_error')
            elif (handler.command, parts.path) == ('GET', '/models/sse'):
                response = dict(events=self.events())
            else:
                response = self.route(handler.command, parts.path, query, body)
        if 'events' in response:
            return self.stream(handler, response['events'])
        reply = response.get('reply')
        if callable(reply):
            return reply(handler)
        if isinstance(reply, bytes):
            return self.send(handler, reply, content_type='text/event-stream')
        if isinstance(reply, dict):
            response = reply
        self.send(
            handler,
            response['body'],
            response.get('status', 200),
            response.get('content_type', 'application/json'),
        )

    def events(self):
        """Download progress, as the router streams it from /models/sse."""
        events = [dict(model='other', event='status', data=dict(value='loaded'))]
        for identifier, files in self.progress.items():
            row = self.row(identifier)
            if row and row['status']['value'] == 'downloading':
                events.append(
                    dict(
                        model=identifier,
                        event='download_progress',
                        data=dict(
                            progress={
                                url: dict(done=done, total=total)
                                for url, (done, total) in files.items()
                            }
                        ),
                    )
                )
        return events

    def stream(self, handler, events):
        handler.send_response(200)
        handler.send_header('Content-Type', 'text/event-stream')
        handler.send_header('Cache-Control', 'no-cache')
        handler.end_headers()
        handler.close_connection = True
        handler.wfile.write(b': connected\n\n')
        for event in events:
            handler.wfile.write(b'data: ' + json.dumps(event).encode() + b'\n\n')
        handler.wfile.flush()
        # Like the router, keep the stream open; clients decide when to stop.
        self.closing.wait(self.hold)


class FakeSystemd:
    """Stands in for backend.run(): systemctl for the user's llama-server unit.

    A started unit begins listening once `delay` more status checks have seen
    it activating, as Type=simple reports started before its listener is ready.
    """

    SHOW = ['-p', 'LoadState', '-p', 'ActiveState']

    def __init__(
        self,
        router=None,
        *,
        load='loaded',
        active='active',
        delay=0,
        error='',
        socket='inactive',
    ):
        self.router, self.load, self.active = router, load, active
        # llama-server-proxy.socket: when it listens, connecting starts the unit.
        self.socket = socket
        self.delay, self.error = delay, error
        self.calls, self.timeouts = [], []
        self.pending = delay if active == 'activating' else None

    def __call__(self, args, timeout=5):
        self.calls.append(list(args))
        self.timeouts.append(timeout)
        if args == ['systemctl', '--user', 'is-active', 'llama-server-proxy.socket']:
            return subprocess.CompletedProcess(
                args, 0 if self.socket == 'active' else 3, self.socket + '\n', ''
            )
        if args[:2] != ['systemctl', '--user'] or args[3] != 'llama-server.service':
            raise AssertionError(f'unexpected command {args}')
        verb = args[2]
        if verb == 'show' and args[4:] == self.SHOW:
            if self.pending is not None:
                self.pending -= 1
                if self.pending <= 0:
                    self.pending = None
                    self.active = 'active'
                    self.router.listen()
            return subprocess.CompletedProcess(
                args, 0, f'LoadState={self.load}\nActiveState={self.active}\n', ''
            )
        if verb == 'start' and len(args) == 4:
            if self.error:
                return subprocess.CompletedProcess(args, 1, '', self.error + '\n')
            self.active = 'activating'
            self.pending = self.delay
            if not self.delay:
                self.pending = None
                self.active = 'active'
                self.router.listen()
            return subprocess.CompletedProcess(args, 0, '', '')
        if verb == 'stop' and len(args) == 4:
            self.active = 'inactive'
            self.router.close()
            return subprocess.CompletedProcess(args, 0, '', '')
        raise AssertionError(f'unexpected command {args}')

    def verbs(self):
        return [args[2] for args in self.calls]


@contextlib.contextmanager
def routed(router, systemd=None, **settings):
    """Point the backend at a fake router, with a fake systemctl for its unit."""
    systemd = systemd or FakeSystemd(router)
    values = dict(LLAMA_ARG_PORT=str(router.port), **settings)
    with (
        tempfile.TemporaryDirectory() as cache,
        patch.object(
            backend, 'catalogue_cache', return_value=Path(cache) / 'catalogue.json'
        ),
        patch.dict(os.environ),
        patch.object(backend, 'settings', return_value=values),
        patch.object(backend, 'run', side_effect=systemd),
    ):
        os.environ.pop('LLAMA_API_KEY', None)
        yield systemd


@contextlib.contextmanager
def serving(*rows, replies=(), **options):
    """A listening fake router that the backend is configured to use."""
    with FakeRouter(*rows, **options) as router, routed(router) as systemd:
        router.replies = iter(replies)
        router.systemd = systemd
        yield router


@contextlib.contextmanager
def loopback(respond):
    """Serve respond(handler) on 127.0.0.1 and record (path, Authorization)."""
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def answer(self):
            seen.append((self.path, self.headers.get('Authorization')))
            self.rfile.read(int(self.headers.get('Content-Length') or 0))
            respond(self)

        do_GET = do_POST = answer

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f'http://127.0.0.1:{server.server_address[1]}', seen
    finally:
        server.shutdown()
        server.server_close()


def reply(handler, body, status=200, **headers):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    handler.send_response(status)
    for name, value in headers.items():
        handler.send_header(name, value)
    handler.send_header('Content-Length', str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def event_stream(chunks):
    return io.BytesIO(
        b''.join(
            b'data: ' + json.dumps(chunk, ensure_ascii=False).encode() + b'\n\n'
            for chunk in chunks
        )
        + b'data: [DONE]\n\n'
    )


def answer(text='Done.', finish='stop'):
    return event_stream(
        [{'choices': [{'delta': {'content': text}, 'finish_reason': finish}]}]
    ).getvalue()


DONE = b'data: [DONE]\n\n'


class AssistantBackendTests(unittest.TestCase):
    def test_tool_call_deltas_are_reassembled_approved_executed_and_returned(self):
        first = event_stream(
            [
                {
                    'choices': [
                        {
                            'delta': {
                                'tool_calls': [
                                    {
                                        'index': 0,
                                        'id': 'call-1',
                                        'type': 'function',
                                        'function': {
                                            'name': 'run_command',
                                            'arguments': '{"command":"printf ',
                                        },
                                    }
                                ]
                            },
                            'finish_reason': None,
                        }
                    ]
                },
                {
                    'choices': [
                        {
                            'delta': {
                                'tool_calls': [
                                    {
                                        'index': 0,
                                        'function': {'arguments': 'agent-ok"}'},
                                    }
                                ]
                            },
                            'finish_reason': 'tool_calls',
                        }
                    ]
                },
            ]
        ).getvalue()
        replies = []
        decision = (
            json.dumps({'type': 'approval', 'id': 'call-1', 'approved': True}) + '\n'
        )
        with (
            serving(
                preset(tags=('chat', 'tools')),
                replies=[first, answer('The command returned agent-ok.')],
            ) as router,
            patch.object(backend, 'emit', side_effect=replies.append),
            patch.object(
                backend.uuid, 'uuid4', return_value=json.loads(decision)['id']
            ),
            patch.object(backend.sys, 'stdin', io.StringIO(decision)),
            patch.object(
                backend.select,
                'select',
                side_effect=lambda readers, _w, _e, _t: (readers, [], []),
            ),
        ):
            backend.chat(
                dict(
                    model='local',
                    messages=[dict(role='user', content='Run printf agent-ok')],
                )
            )

        requests = router.completions
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0]['tool_choice'], 'auto')
        self.assertTrue(
            any(
                tool['function']['name'] == 'run_command'
                for tool in requests[0]['tools']
            )
        )
        assistant_call = requests[1]['messages'][-2]
        tool_result = requests[1]['messages'][-1]
        self.assertEqual(
            assistant_call['tool_calls'][0]['function']['arguments'],
            '{"command":"printf agent-ok"}',
        )
        self.assertEqual(tool_result['role'], 'tool')
        self.assertIn('agent-ok', tool_result['content'])
        self.assertEqual(
            [row['activity']['state'] for row in replies if row.get('type') == 'tool'],
            ['pending_approval', 'running', 'completed'],
        )
        self.assertEqual(replies[-1]['type'], 'done')
        self.assertFalse(replies[-1]['limited'])
        self.assertEqual(
            [row['role'] for row in replies[-1]['tool_context']],
            ['assistant', 'tool', 'assistant'],
        )

    def test_rejected_file_write_is_not_applied_and_model_receives_rejection(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'settings.conf'
            target.write_text('old value')
            call = {
                'id': 'write-1',
                'type': 'function',
                'function': {
                    'name': 'write_file',
                    'arguments': json.dumps(
                        {'path': str(target), 'content': 'new value'}
                    ),
                },
            }
            first = event_stream(
                [
                    {
                        'choices': [
                            {
                                'delta': {'tool_calls': [{'index': 0, **call}]},
                                'finish_reason': 'tool_calls',
                            }
                        ]
                    }
                ]
            ).getvalue()
            replies = []
            decision = (
                json.dumps({'type': 'approval', 'id': 'write-1', 'approved': False})
                + '\n'
            )
            with (
                serving(
                    preset(tags=('chat', 'tools')),
                    replies=[first, answer('I left the file unchanged.')],
                ) as router,
                patch.object(backend, 'emit', side_effect=replies.append),
                patch.object(
                    backend.uuid, 'uuid4', return_value=json.loads(decision)['id']
                ),
                patch.object(backend.sys, 'stdin', io.StringIO(decision)),
                patch.object(
                    backend.select,
                    'select',
                    side_effect=lambda readers, _w, _e, _t: (readers, [], []),
                ),
            ):
                backend.chat(
                    dict(
                        model='local',
                        messages=[dict(role='user', content='Change the file')],
                    )
                )

            self.assertEqual(target.read_text(), 'old value')
            rejected = [
                row
                for row in replies
                if row.get('type') == 'tool' and row['activity']['state'] == 'rejected'
            ]
            self.assertEqual(len(rejected), 1)
            self.assertIn('rejected', router.completions[1]['messages'][-1]['content'])

    def test_invalid_tool_arguments_fail_visibly_without_running_a_command(self):
        first = event_stream(
            [
                {
                    'choices': [
                        {
                            'delta': {
                                'tool_calls': [
                                    {
                                        'index': 0,
                                        'id': 'bad-1',
                                        'type': 'function',
                                        'function': {
                                            'name': 'run_command',
                                            'arguments': '{broken',
                                        },
                                    }
                                ]
                            },
                            'finish_reason': 'tool_calls',
                        }
                    ]
                }
            ]
        ).getvalue()
        replies = []
        with (
            serving(
                preset(tags=('chat', 'tools')),
                replies=[first, answer('That call was malformed.')],
            ) as router,
            patch.object(backend, 'emit', side_effect=replies.append),
            patch.object(backend, 'execute_tool') as execute,
        ):
            backend.chat(
                dict(
                    model='local', messages=[dict(role='user', content='run something')]
                )
            )

        execute.assert_not_called()
        self.assertEqual(
            [row['activity']['state'] for row in replies if row.get('type') == 'tool'],
            ['failed'],
        )
        self.assertIn('error', router.completions[1]['messages'][-1]['content'])

    def test_symlink_loop_in_a_tool_path_is_returned_as_a_tool_error(self):
        with tempfile.TemporaryDirectory() as directory:
            loop = Path(directory) / 'loop'
            loop.symlink_to(loop)
            replies = []
            with patch.object(backend, 'emit', side_effect=replies.append):
                result = backend.call_tool(
                    {
                        'id': 'loop-1',
                        'function': {
                            'name': 'read_file',
                            'arguments': json.dumps({'path': str(loop)}),
                        },
                    },
                    1,
                )

            self.assertEqual(result['role'], 'tool')
            self.assertIn(
                'error', json.loads(result['content'])['untrusted_tool_result']
            )
            self.assertEqual(replies[-1]['activity']['state'], 'failed')

    def test_non_tool_model_keeps_ordinary_chat_without_tool_fields(self):
        sent, replies = self.chat(answer('ordinary answer'), tags=('chat',))
        self.assertNotIn('tools', sent[0])
        self.assertNotIn('tool_choice', sent[0])
        self.assertEqual(replies[-1], {'type': 'done', 'limited': False})

    def test_follow_up_reuses_tool_context_only_for_a_compatible_model(self):
        tool_context = [
            {
                'role': 'assistant',
                'content': 'Checking disks.',
                'tool_calls': [
                    {
                        'id': 'disk-call',
                        'type': 'function',
                        'function': {
                            'name': 'inspect_system',
                            'arguments': '{"query":"disks"}',
                        },
                    }
                ],
            },
            {
                'role': 'tool',
                'tool_call_id': 'disk-call',
                'content': '{"untrusted_tool_result":{"stdout":"nvme0n1 1T disk","exit_code":0}}',
            },
            {'role': 'assistant', 'content': 'Your system has one 1 TB NVMe disk.'},
        ]
        messages = [
            {'role': 'user', 'content': 'Check my disks'},
            {
                'role': 'assistant',
                'content': 'Your system has one 1 TB NVMe disk.',
                'tool_context': tool_context,
            },
            {'role': 'user', 'content': 'Which device name did you see?'},
        ]
        for tags in (('chat', 'tools'), ('chat',)):
            sent, _ = self.chat(answer('nvme0n1'), tags=tags, messages=messages)
            sent_messages = sent[0]['messages']
            if 'tools' in tags:
                self.assertEqual(
                    [row['role'] for row in sent_messages[1:]],
                    ['user', 'assistant', 'tool', 'assistant', 'user'],
                )
                self.assertIn('nvme0n1', sent_messages[3]['content'])
            else:
                self.assertEqual(
                    [row['role'] for row in sent_messages[1:]],
                    ['user', 'assistant', 'user'],
                )
                self.assertNotIn('tools', sent[0])

    def test_cancellation_during_approval_marks_the_call_cancelled(self):
        first = event_stream(
            [
                {
                    'choices': [
                        {
                            'delta': {
                                'tool_calls': [
                                    {
                                        'index': 0,
                                        'id': 'cancel-1',
                                        'type': 'function',
                                        'function': {
                                            'name': 'run_command',
                                            'arguments': '{"command":"uname -a"}',
                                        },
                                    }
                                ]
                            },
                            'finish_reason': 'tool_calls',
                        }
                    ]
                }
            ]
        ).getvalue()
        replies = []
        with (
            serving(preset(tags=('chat', 'tools')), replies=[first]),
            patch.object(backend, 'emit', side_effect=replies.append),
            patch.object(backend, 'wait_for_approval', side_effect=backend.Cancelled()),
        ):
            with self.assertRaises(backend.Cancelled):
                backend.chat(
                    dict(model='local', messages=[dict(role='user', content='uname')])
                )
        self.assertEqual(
            [row['activity']['state'] for row in replies if row.get('type') == 'tool'],
            ['pending_approval', 'cancelled'],
        )

    def test_approved_write_refuses_a_file_changed_while_waiting(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'settings.conf'
            target.write_text('before')
            snapshot = backend.write_snapshot(
                {'path': str(target), 'content': 'approved content'}
            )
            target.write_text('changed after approval prompt')
            with self.assertRaisesRegex(
                ValueError, 'changed while approval was pending'
            ):
                backend.write_file(snapshot)
            self.assertEqual(target.read_text(), 'changed after approval prompt')

    def test_approved_write_replaces_only_the_reviewed_user_file(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'settings.conf'
            target.write_text('before')
            call = {
                'id': 'write-ok',
                'type': 'function',
                'function': {
                    'name': 'write_file',
                    'arguments': json.dumps(
                        {'path': str(target), 'content': 'approved content'}
                    ),
                },
            }
            replies = []
            with (
                patch.object(backend, 'emit', side_effect=replies.append),
                patch.object(backend, 'wait_for_approval', return_value=(True, '')),
            ):
                result = backend.call_tool(call, 1)
            self.assertEqual(target.read_text(), 'approved content')
            self.assertEqual(
                json.loads(result['content'])['untrusted_tool_result']['written_bytes'],
                len('approved content'),
            )
            self.assertEqual(
                [row['activity']['state'] for row in replies],
                ['pending_approval', 'running', 'completed'],
            )

    def test_read_file_runs_without_approval_and_limits_regular_text(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'notes.txt'
            target.write_text('local note')
            call = {
                'id': 'read-1',
                'type': 'function',
                'function': {
                    'name': 'read_file',
                    'arguments': json.dumps({'path': str(target)}),
                },
            }
            replies = []
            with (
                patch.object(backend, 'emit', side_effect=replies.append),
                patch.object(backend, 'wait_for_approval') as approval,
            ):
                result = backend.call_tool(call, 1)
            approval.assert_not_called()
            self.assertIn('local note', result['content'])
            self.assertEqual(replies[-1]['activity']['state'], 'completed')

    def test_write_file_refuses_symlinks_and_command_timeout_kills_process_group(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'settings.conf'
            target.write_text('do not replace through a symlink')
            link = Path(directory) / 'alias.conf'
            link.symlink_to(target)
            with self.assertRaisesRegex(ValueError, 'symlinks'):
                backend.write_snapshot({'path': str(link), 'content': 'changed'})
            self.assertEqual(target.read_text(), 'do not replace through a symlink')
        started = backend.time.monotonic()
        result = backend.bounded_process(
            ['/bin/bash', '--noprofile', '--norc', '-c', 'sleep 10 & wait'],
            timeout=0.1,
        )
        self.assertTrue(result['timed_out'])
        self.assertIsNotNone(result['exit_code'])
        self.assertLess(backend.time.monotonic() - started, 3)

    def test_approved_new_file_does_not_overwrite_a_path_that_appears_during_commit(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'new.conf'
            snapshot = backend.write_snapshot(
                {'path': str(target), 'content': 'approved content'}
            )
            link = backend.os.link

            def create_before_link(source, destination, **kwargs):
                target.write_text('another process created this')
                return link(source, destination, **kwargs)

            with patch.object(backend.os, 'link', side_effect=create_before_link):
                with self.assertRaises(FileExistsError):
                    backend.write_file(snapshot)
            self.assertEqual(target.read_text(), 'another process created this')

    def test_plain_chat_uses_only_the_reply_length_instruction(self):
        sent, _ = self.chat(DONE, name='daily', length='balanced')
        self.assertEqual(sent[0]['model'], 'daily')
        self.assertEqual(
            sent[0]['messages'][0],
            dict(role='system', content=backend.LENGTHS['balanced']),
        )

    def test_system_tail_ends_the_system_message(self):
        for tags in (('chat', 'tools'), ('chat',)):
            with (
                serving(preset('local', tags), replies=[DONE]) as router,
                patch.object(backend, 'emit'),
            ):
                backend.chat(
                    dict(model='local', messages=[dict(role='user', content='hi')]),
                    instructions='Be brief.',
                    tools=[],
                    system_tail='It is noon.',
                )
            system = router.completions[0]['messages'][0]['content']
            self.assertTrue(system.startswith('Be brief.'))
            self.assertTrue(system.endswith('\n\nIt is noon.'))
            self.assertEqual('Current local date' in system, 'tools' in tags)

    def test_requests_bypass_proxies_and_never_follow_redirects(self):
        def respond(handler):
            if handler.path == '/health':
                reply(handler, dict(status='ok'))
            else:
                reply(handler, {}, 302, Location='/health')

        with (
            loopback(respond) as (url, seen),
            patch.dict(
                os.environ,
                http_proxy='http://127.0.0.1:9',
                HTTP_PROXY='http://127.0.0.1:9',
                no_proxy='',
                NO_PROXY='',
            ),
            patch.object(backend, 'settings', return_value={}),
        ):
            os.environ.pop('LLAMA_API_KEY', None)
            self.assertEqual(backend.get_json(url + '/health'), dict(status='ok'))
            with self.assertRaises(backend.urllib.error.HTTPError) as caught:
                backend.get_json(url + '/moved')
            caught.exception.close()
        self.assertEqual([path for path, _ in seen], ['/health', '/moved'])

    def test_a_stream_cut_by_the_server_keeps_its_text_and_reports_a_disconnect(self):
        event = b'data: {"choices":[{"delta":{"content":"partial \xe2\x9c\x93"}}]}\n\n'

        def cut(handler):
            handler.send_response(200)
            handler.send_header('Content-Type', 'text/event-stream')
            handler.send_header('Transfer-Encoding', 'chunked')
            handler.end_headers()
            handler.wfile.write(b'%x\r\n%s\r\n' % (len(event), event))
            handler.wfile.flush()
            # No terminating chunk: the model instance died mid-reply.
            handler.close_connection = True

        replies = []
        with (
            serving(preset(), replies=[cut]),
            patch.object(backend, 'emit', side_effect=replies.append),
        ):
            with self.assertRaisesRegex(ValueError, 'disconnected'):
                backend.chat(
                    dict(model='local', messages=[dict(role='user', content='hi')])
                )
        self.assertEqual(''.join(row['text'] for row in replies), 'partial ✓')

    def test_text_received_before_a_stream_error_is_not_lost(self):
        replies = []
        stream = (
            b'data: {"choices":[{"delta":{"content":"kept"}}]}\n\n'
            b'data: 7\n\n'
            b'data: {"choices":[{"delta":null}]}\n\n'
            b'data: {"error":"backend crashed"}\n\n'
        )
        with (
            serving(preset(), replies=[stream]),
            patch.object(backend, 'emit', side_effect=replies.append),
            patch.object(backend.time, 'monotonic', return_value=0),
        ):
            with self.assertRaisesRegex(ValueError, 'backend crashed'):
                backend.chat(
                    dict(model='local', messages=[dict(role='user', content='hi')])
                )
        self.assertEqual([row['text'] for row in replies], ['kept'])

    def test_user_turns_left_by_a_failed_reply_are_sent_as_one_turn(self):
        note = dict(name='notes.txt', kind='text', text='Reference')
        sent, _ = self.chat(
            DONE,
            messages=[
                dict(role='user', content='first'),
                dict(role='user', content='second', attachments=[note]),
                dict(role='assistant', content='answer'),
                dict(role='user', content='third'),
            ],
        )
        messages = sent[0]['messages'][1:]
        self.assertEqual(
            [row['role'] for row in messages], ['user', 'assistant', 'user']
        )
        self.assertEqual(
            [part['text'] for part in messages[0]['content']],
            ['first', 'second', 'Attached file: notes.txt\n\nReference'],
        )
        self.assertEqual(messages[2]['content'], 'third')

    def chat(
        self, *replies, tags=('chat', 'reasoning', 'vision'), name='local', **values
    ):
        """One turn against a fake router; returns its chat requests and events."""
        emitted = []
        with (
            serving(preset(name, tags), replies=replies) as router,
            patch.object(backend, 'emit', side_effect=emitted.append),
        ):
            backend.chat(
                dict(
                    model=name,
                    **dict(messages=[dict(role='user', content='hello')]) | values,
                )
            )
        return router.completions, emitted

    def test_thinking_style_and_multimodal_messages_reach_the_router(self):
        document = dict(name='notes.txt', kind='text', text='Frozen reference')
        image = dict(
            name='image.png', kind='image', data='data:image/png;base64,aGVsbG8='
        )
        sent, _ = self.chat(
            DONE,
            thinking='off',
            style='precise',
            messages=[dict(role='user', content='Look', attachments=[document, image])],
        )
        request = sent[0]
        # llama.cpp's switch is a chat template argument, not a request field.
        self.assertEqual(request['chat_template_kwargs'], dict(enable_thinking=False))
        self.assertNotIn('enable_thinking', request)
        self.assertEqual(request['temperature'], 0.2)
        self.assertEqual(request['messages'][1]['content'][2]['type'], 'image_url')
        self.assertIn('Frozen reference', request['messages'][1]['content'][1]['text'])
        sent, _ = self.chat(DONE)
        self.assertNotIn('chat_template_kwargs', sent[0])
        self.assertNotIn('enable_thinking', sent[0])
        self.assertNotIn('temperature', sent[0])

    def test_thinking_override_does_not_require_a_reasoning_tag(self):
        sent, _ = self.chat(DONE, thinking='off', tags=('chat', 'vision'))
        self.assertEqual(sent[0]['chat_template_kwargs'], dict(enable_thinking=False))
        sent, _ = self.chat(DONE, thinking='on', tags=('chat',))
        self.assertEqual(sent[0]['chat_template_kwargs'], dict(enable_thinking=True))
        with self.assertRaisesRegex(ValueError, 'vision'):
            self.chat(
                DONE,
                tags=('chat',),
                messages=[
                    dict(
                        role='user',
                        content='Look',
                        attachments=[
                            dict(
                                name='image',
                                kind='image',
                                data='data:image/png;base64,aGVsbG8=',
                            )
                        ],
                    )
                ],
            )

    def test_stream_unicode_reasoning_and_finish(self):
        def event(delta, finish=None):
            return (
                'data: '
                + json.dumps(dict(choices=[dict(delta=delta, finish_reason=finish)]))
                + '\r\n\r\n'
            )

        stream = ': ping\r\n\r\n' + event(dict(reasoning_content='private thought'))
        stream += (
            event(dict(content='Xin chào 👋'))
            + event({}, 'length')
            + 'data: [DONE]\r\n\r\n'
        )
        sent, replies = self.chat(stream.encode(), length='brief')
        self.assertEqual(''.join(row.get('text', '') for row in replies), 'Xin chào 👋')
        self.assertTrue(any(row.get('thinking') for row in replies))
        self.assertEqual(replies[-1], dict(type='done', limited=True))
        self.assertEqual(
            ''.join(row.get('reasoning', '') for row in replies), 'private thought'
        )
        self.assertEqual(sent[0]['messages'][-1], dict(role='user', content='hello'))
        self.assertEqual(sent[0]['messages'][0]['content'], backend.LENGTHS['brief'])

    def test_reply_verbosity_does_not_cap_the_combined_thinking_and_answer(self):
        for length in backend.LENGTHS:
            with self.subTest(length=length):
                sent, _ = self.chat(DONE, length=length)
                payload = sent[0]
                self.assertNotIn('max_tokens', payload)
                self.assertNotIn('max_completion_tokens', payload)
                self.assertEqual(
                    payload['messages'][0]['content'], backend.LENGTHS[length]
                )

    def test_incomplete_stream_and_server_errors_remain_failures(self):
        with self.assertRaisesRegex(ValueError, 'disconnected'):
            self.chat(b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n')
        with self.assertRaisesRegex(ValueError, 'out of memory'):
            self.chat(b'data: {"error":{"message":"out of memory"}}\n\n')

    def test_send_refuses_entries_that_are_not_chat_presets(self):
        rows = [
            preset('kokoro', ('speech',), repository='ggml-org/Kokoro-82M-GGUF'),
            cached('other/cached-GGUF:Q8_0'),
        ]
        for model in ('missing', 'kokoro', 'other/cached-GGUF:Q8_0'):
            with (
                self.subTest(model=model),
                serving(*rows) as router,
                self.assertRaisesRegex(ValueError, 'unavailable'),
            ):
                backend.chat(dict(model=model))
            self.assertEqual(
                [(seen.method, seen.path) for seen in router.seen], [('GET', '/models')]
            )


class RouterControlTests(unittest.TestCase):
    """The backend's control of the llama.cpp router and its user unit."""

    def test_each_chat_quant_has_a_card_before_download(self):
        path = support.REPO / 'modules/ai/llama-cpp/files/etc/llama/server/models.ini'
        presets = configparser.ConfigParser(interpolation=None)
        presets.read_string('[router]\n' + path.read_text())
        refs = {
            presets[name]['hf-repo']
            for name in presets.sections()
            if 'chat' in presets[name].get('tags', '').split(',')
        }
        self.assertEqual(set(backend.model_cards()), refs)
        for ref in refs:
            with self.subTest(ref=ref):
                row = preset('test', repository=ref, downloaded=False)
                model, = backend.chat_models([row])
                self.assertFalse(model['downloaded'])
                self.assertGreater(model['downloadGB'], 0)
                self.assertTrue(model['publisher'] and model['summary'])
                self.assertNotEqual(model['label'], model['id'])

    def test_replaced_model_is_listed_only_while_installed(self):
        old = preset('old')
        new = preset('new', downloaded=False)
        cards = {
            backend.repository(old): {'replacedBy': 'new'},
            backend.repository(new): {'label': 'New release'},
        }
        with patch.object(backend, 'model_cards', return_value=cards):
            models = backend.chat_models([old, new])
            self.assertEqual(models[0]['replacement'], 'New release')
            old['context_length'] = None
            self.assertEqual([m['id'] for m in backend.chat_models([old, new])], ['new'])
            self.assertEqual(backend.chat_models([old])[0]['id'], 'old')

    def test_chat_models_are_the_curated_presets(self):
        rows = [
            preset('Zeta'),
            preset('local', ('chat', 'tools', 'vision', 'reasoning')),
            preset('new', ('chat', 'tools'), downloaded=False),
            preset('fitted', context=None),
            preset('kokoro', ('speech',), repository='ggml-org/Kokoro-82M-GGUF'),
            preset('embed', ('embedding',)),
            cached('other/cached-GGUF:Q8_0') | dict(tags=['chat']),
        ]
        with serving(*rows):
            models = backend.status()['models']
        self.assertEqual(
            [row['id'] for row in models], ['fitted', 'local', 'Zeta', 'new']
        )
        self.assertEqual(
            models[1],
            dict(
                id='local',
                label='local',
                downloaded=True,
                size=0.5,
                labels=['chat', 'tools', 'vision', 'reasoning'],
                supportsTools=True,
                target='local',
                repository='fixture/local-GGUF:Q4_K_M',
                context=32768,
            ),
        )
        new = models[-1]
        # Listed before download, which happens on request or the first message.
        self.assertFalse(new['downloaded'])
        self.assertEqual(new['size'], 0)
        self.assertEqual(new['repository'], 'fixture/new-GGUF:Q4_K_M')
        self.assertEqual(new['context'], 32768)
        # Without a configured size, the router fits a window to memory.
        self.assertEqual(models[0]['context'], 65536)
        self.assertFalse(models[2]['supportsTools'])

    def test_status_reports_instances_without_waking_them(self):
        rows = [
            preset('busy', state='loaded'),
            preset('queued', state='loaded'),
            preset('idle', state='loaded'),
            preset('sleepy', state='sleeping'),
            preset('warming', state='loading'),
            preset('cold'),
        ]
        with serving(*rows) as router:
            router.busy.update(busy=(1, 0), queued=(0, 2))
            result = backend.status()
        self.assertTrue(result['online'])
        self.assertEqual(
            result['loaded'],
            [
                dict(id='busy', state='loaded', busy=True, pinned=False),
                dict(id='queued', state='loaded', busy=True, pinned=False),
                dict(id='idle', state='loaded', busy=False, pinned=False),
                dict(id='sleepy', state='sleeping', busy=False, pinned=False),
                dict(id='warming', state='loading', busy=False, pinned=False),
            ],
        )
        # Status only reads: no inference, no loading and no sleeping model woken.
        self.assertEqual(router.woken, [])
        self.assertEqual({seen.method for seen in router.seen}, {'GET'})
        self.assertFalse([seen for seen in router.seen if seen.path.startswith('/v1/')])
        self.assertTrue(
            all(
                seen.query.get('autoload') == 'false'
                for seen in router.seen
                if 'model' in seen.query
            )
        )
        self.assertEqual(
            sorted(seen.query['model'] for seen in router.requests('GET', '/metrics')),
            ['busy', 'idle', 'queued'],
        )
        self.assertEqual(
            [row['status']['value'] for row in router.rows],
            ['loaded', 'loaded', 'loaded', 'sleeping', 'loading', 'unloaded'],
        )

    def test_download_progress_comes_from_router_events(self):
        rows = [
            preset('new', downloaded=False),
            preset(
                'vision',
                ('chat', 'vision'),
                downloaded=False,
                repository='fixture/Vision-GGUF',
            ),
            preset('broken', downloaded=False),
            cached('fixture/new-GGUF:Q4_K_M', 'downloading'),
            cached('FIXTURE/vision-gguf:Q8_0', 'downloading'),
            cached('fixture/broken-GGUF:Q4_K_M', 'incomplete'),
            cached('someone/else-GGUF:Q4_K_M', 'downloading'),
        ]
        files = 'https://huggingface.co/fixture/new-GGUF/resolve/main/'
        with serving(*rows) as router:
            router.progress['fixture/new-GGUF:Q4_K_M'] = {
                files + 'model.gguf': (300, 1000),
                files + 'mmproj.gguf': (100, 200),
            }
            router.progress['FIXTURE/vision-gguf:Q8_0'] = {files + 'v.gguf': (5, 10)}
            router.progress['someone/else-GGUF:Q4_K_M'] = {files + 'e.gguf': (1, 4)}
            downloads = backend.status()['downloads']
        self.assertEqual(
            downloads,
            [
                dict(
                    model_name='new',
                    repository='fixture/new-GGUF:Q4_K_M',
                    running=True,
                    status='downloading',
                    error='',
                    bytes_downloaded=400,
                    bytes_total=1200,
                ),
                dict(
                    model_name='vision',
                    repository='FIXTURE/vision-gguf:Q8_0',
                    running=True,
                    status='downloading',
                    error='',
                    bytes_downloaded=5,
                    bytes_total=10,
                ),
                dict(
                    model_name='broken',
                    repository='fixture/broken-GGUF:Q4_K_M',
                    running=False,
                    status='error',
                    error='The download did not finish.',
                ),
                # Another client's download (Pi, for example) is shown as-is.
                dict(
                    model_name='someone/else-GGUF:Q4_K_M',
                    repository='someone/else-GGUF:Q4_K_M',
                    running=True,
                    status='downloading',
                    error='',
                    bytes_downloaded=1,
                    bytes_total=4,
                ),
            ],
        )

    def test_status_does_not_wait_for_progress_a_download_has_not_reported(self):
        rows = [
            preset('new', downloaded=False),
            cached('fixture/new-GGUF:Q4_K_M', 'downloading'),
        ]
        with serving(*rows):
            started = time.monotonic()
            downloads = backend.status()['downloads']
            elapsed = time.monotonic() - started
        self.assertEqual(downloads[0]['model_name'], 'new')
        self.assertTrue(downloads[0]['running'])
        self.assertNotIn('bytes_total', downloads[0])
        # The router keeps its event stream open; status reads it briefly.
        self.assertLess(elapsed, 3)

    def test_download_requests_the_presets_files_once(self):
        reference = 'fixture/new-GGUF:Q4_K_M'
        with serving(preset(), preset('new', downloaded=False)) as router:
            router.progress[reference] = {'https://example.invalid/model.gguf': (1, 4)}
            result = backend.control('download', dict(model='new'))
            self.assertEqual(result['downloads'][0]['model_name'], 'new')
            self.assertTrue(result['downloads'][0]['running'])
            backend.control('download', dict(model='new'))
            backend.control('download', dict(model='local'))
        self.assertEqual(router.writes(), [('POST', '/models', dict(model=reference))])
        # An interrupted download keeps its partial files; requesting it resumes.
        rows = [preset('new', downloaded=False), cached(reference, 'incomplete')]
        with serving(*rows) as router:
            router.progress[reference] = {'https://example.invalid/model.gguf': (3, 4)}
            result = backend.control('download', dict(model='new'))
        self.assertEqual(router.writes(), [('POST', '/models', dict(model=reference))])
        self.assertEqual(result['downloads'][0]['bytes_downloaded'], 3)
        self.assertEqual(router.row(reference)['status']['value'], 'downloading')
        for row, message in [
            (preset('new', downloaded=False, repository=''), 'no download source'),
            (preset('kokoro', ('speech',), downloaded=False), 'no longer available'),
        ]:
            with (
                self.subTest(model=row['id']),
                serving(row) as router,
                self.assertRaisesRegex(ValueError, message),
            ):
                backend.control('download', dict(model=row['id']))
            self.assertEqual(router.writes(), [])

    def test_cancel_stops_the_download_and_discards_its_files(self):
        reference = 'fixture/new-GGUF:Q4_K_M'
        with serving(
            preset('new', downloaded=False), cached(reference, 'downloading')
        ) as router:
            router.progress[reference] = {'https://example.invalid/model.gguf': (1, 2)}
            result = backend.control('cancel', dict(model='new'))
        self.assertEqual(
            router.writes(),
            [
                ('POST', '/models/unload', dict(model=reference)),
                ('DELETE', '/models', dict(model=reference)),
            ],
        )
        self.assertEqual(result['downloads'], [])
        self.assertFalse(result['models'][0]['downloaded'])
        self.assertEqual([row['id'] for row in router.rows], ['new'])
        # Cancelling also discards an interrupted download's partial files.
        with serving(
            preset('new', downloaded=False), cached(reference, 'incomplete')
        ) as router:
            self.assertEqual(
                backend.control('cancel', dict(model='new'))['downloads'], []
            )
        self.assertEqual(
            router.writes(), [('DELETE', '/models', dict(model=reference))]
        )
        with serving(preset('new', downloaded=False)) as router:
            backend.control('cancel', dict(model='new'))
        self.assertEqual(router.writes(), [])

    def test_unload_releases_only_an_idle_running_instance(self):
        for state, expected in [
            ('loaded', [('POST', '/models/unload', dict(model='local'))]),
            ('sleeping', [('POST', '/models/unload', dict(model='local'))]),
            ('unloaded', []),
        ]:
            with self.subTest(state=state), serving(preset(state=state)) as router:
                result = backend.control('unload', dict(model='local'))
            self.assertEqual(router.writes(), expected)
            self.assertEqual(result['loaded'], [])
            self.assertEqual(router.woken, [])

    def test_unload_and_delete_refuse_a_model_that_is_loading_or_answering(self):
        for operation in ('unload', 'delete'):
            for state, busy in [
                ('loaded', (1, 0)),
                ('loaded', (0, 1)),
                ('loading', (0, 0)),
            ]:
                with (
                    self.subTest(operation=operation, state=state, busy=busy),
                    serving(preset(state=state)) as router,
                ):
                    router.busy['local'] = busy
                    with self.assertRaisesRegex(ValueError, 'loading or answering'):
                        backend.control(operation, dict(model='local'))
                self.assertEqual(router.writes(), [])

    def test_delete_respects_shared_coding_weights(self):
        for state in ('loading', 'loaded', 'sleeping'):
            with self.subTest(state=state), serving(
                preset(), preset('long', ('coding',), state, repository='fixture/local-GGUF:Q4_K_M')
            ) as router:
                self.assertEqual(backend.status()['models'][0]['sharedWith'], ['long'])
                with self.assertRaisesRegex(ValueError, 'Unload long first'):
                    backend.control('delete', dict(model='local'))
                self.assertEqual(router.writes(), [])

    def test_delete_unloads_removes_files_by_reference_and_rescans(self):
        reference = 'fixture/local-GGUF:Q4_K_M'
        for state, unload in [
            ('loaded', True),
            ('sleeping', True),
            ('unloaded', False),
        ]:
            with (
                self.subTest(state=state),
                serving(preset(state=state), preset('code')) as router,
            ):
                result = backend.control('delete', dict(model='local'))
            self.assertEqual(
                router.writes(),
                [('POST', '/models/unload', dict(model='local'))] * unload
                + [('DELETE', '/models', dict(model=reference))],
            )
            # The router describes deleted preset files until it rescans.
            removed = router.seen.index(router.requests('DELETE', '/models')[0])
            self.assertIn(
                dict(reload='1'),
                [
                    seen.query
                    for seen in router.seen[removed:]
                    if seen.path == '/models'
                ],
            )
            entry = next(row for row in result['models'] if row['id'] == 'local')
            self.assertFalse(entry['downloaded'])
            self.assertTrue(
                next(row for row in result['models'] if row['id'] == 'code')[
                    'downloaded'
                ]
            )
            self.assertEqual(result['loaded'], [])

    def test_delete_refuses_models_without_complete_files(self):
        reference = 'fixture/new-GGUF:Q4_K_M'
        for rows in [
            [preset('new', downloaded=False)],
            [preset('new', downloaded=False), cached(reference, 'downloading')],
        ]:
            with (
                self.subTest(rows=len(rows)),
                serving(*rows) as router,
                self.assertRaisesRegex(ValueError, 'not downloaded|finish downloading'),
            ):
                router.progress[reference] = {
                    'https://example.invalid/model.gguf': (1, 2)
                }
                backend.control('delete', dict(model='new'))
            self.assertEqual(router.writes(), [])

    def test_explicit_start_uses_the_user_unit_and_waits_for_its_listener(self):
        router = FakeRouter(preset(), listening=False)
        systemd = FakeSystemd(router, active='inactive', delay=2)
        with (
            router,
            routed(router, systemd),
            patch.object(backend.shutil, 'which', return_value='/usr/bin/llama-server'),
            patch.object(backend.time, 'sleep') as sleep,
        ):
            offline = backend.status()
            result = backend.control('connect')
        self.assertFalse(offline['online'])
        self.assertEqual(offline['error'], '')
        self.assertTrue(result['online'])
        self.assertEqual(result['state'], 'active')
        # Never enabled, never a system unit: started on demand for this session.
        # A stopped unit's socket is checked before connecting to its port.
        self.assertEqual(
            systemd.verbs(),
            ['show', 'is-active', 'show', 'is-active', 'show', 'start', 'show', 'show'],
        )
        self.assertEqual(
            systemd.calls[5], ['systemctl', '--user', 'start', 'llama-server.service']
        )
        self.assertEqual(systemd.timeouts[5], 45)
        self.assertEqual(sleep.call_count, 1)

    def test_start_waits_for_a_unit_that_is_already_starting(self):
        router = FakeRouter(preset(), listening=False)
        systemd = FakeSystemd(router, active='activating', delay=3)
        with router, routed(router, systemd), patch.object(backend.time, 'sleep'):
            self.assertTrue(backend.control('start')['online'])
        self.assertNotIn('start', systemd.verbs())

    def test_start_reports_a_missing_or_failing_unit(self):
        for systemd, message, verbs in [
            (
                FakeSystemd(load='not-found', active='inactive'),
                'Install llama-cpp',
                ['show'],
            ),
            (
                FakeSystemd(active='inactive', error='Job failed.'),
                'Job failed.',
                ['show', 'start'],
            ),
        ]:
            with (
                self.subTest(message=message),
                FakeRouter(listening=False) as router,
                routed(router, systemd),
                self.assertRaisesRegex(ValueError, message),
            ):
                systemd.router = router
                backend.control('start')
            self.assertEqual(systemd.verbs(), verbs)

    def test_connect_reuses_a_running_server(self):
        with serving(preset()) as router:
            self.assertTrue(backend.control('connect')['online'])
        self.assertEqual(router.systemd.verbs(), ['show'])

    def test_status_never_connects_to_a_router_stopped_behind_its_socket(self):
        # Listening here only to catch a connection; the real socket would
        # start the router instead.
        router = FakeRouter(preset('local'))
        systemd = FakeSystemd(router, active='inactive', socket='active')
        with router, routed(router, systemd):
            backend.remember_catalogue(
                [preset('local', state='loaded'), cached('other/cached-GGUF:Q8_0')]
            )
            result = backend.status()
            stored = json.loads(backend.catalogue_cache().read_text())
        self.assertEqual(router.seen, [])
        self.assertFalse(result['online'])
        self.assertEqual(result['error'], '')
        self.assertEqual([row['id'] for row in result['models']], ['local'])
        self.assertTrue(result['models'][0]['downloaded'])
        self.assertEqual((result['loaded'], result['downloads']), ([], []))
        # Presets only, without runtime state: a stopped router holds nothing.
        self.assertEqual([row['id'] for row in stored], ['local'])
        self.assertEqual(set(stored[0]['status']), {'args'})

    def test_status_remembers_what_a_running_router_lists(self):
        with serving(preset('local', state='loaded')):
            backend.status()
            stored = json.loads(backend.catalogue_cache().read_text())
            backend.status()
        self.assertEqual([row['id'] for row in stored], ['local'])
        self.assertNotIn('value', stored[0]['status'])

    def test_downloads_and_deletes_start_a_router_stopped_behind_its_socket(self):
        router = FakeRouter(preset('new', downloaded=False), listening=False)
        systemd = FakeSystemd(router, active='inactive', socket='active')
        with (
            router,
            routed(router, systemd),
            patch.object(backend.shutil, 'which', return_value='/usr/bin/llama-server'),
            patch.object(backend.time, 'sleep'),
        ):
            backend.control('download', dict(model='new'))
        self.assertEqual(systemd.verbs().count('start'), 1)
        self.assertEqual(
            router.writes(),
            [('POST', '/models', dict(model='fixture/new-GGUF:Q4_K_M'))],
        )

    def test_unload_and_cancel_leave_a_stopped_router_stopped(self):
        router = FakeRouter(preset('local'), listening=False)
        systemd = FakeSystemd(router, active='inactive', socket='active')
        with router, routed(router, systemd):
            for op in ('unload', 'cancel'):
                with self.subTest(op=op):
                    self.assertFalse(backend.control(op, dict(model='local'))['online'])
        self.assertNotIn('start', systemd.verbs())
        self.assertEqual(router.seen, [])

    def test_stop_uses_the_user_unit_unless_work_is_in_progress(self):
        reference = 'fixture/new-GGUF:Q4_K_M'
        for rows, busy in [
            ([preset(state='loaded')], (1, 0)),
            ([preset('new', downloaded=False), cached(reference, 'downloading')], None),
        ]:
            with (
                self.subTest(busy=busy),
                serving(*rows) as router,
                self.assertRaisesRegex(ValueError, 'downloading or serving'),
            ):
                router.busy['local'] = busy or (0, 0)
                router.progress[reference] = {
                    'https://example.invalid/model.gguf': (1, 2)
                }
                backend.control('stop')
            self.assertNotIn('stop', router.systemd.verbs())
        with serving(preset(state='loaded')) as router:
            self.assertFalse(backend.control('stop')['online'])
        self.assertIn(
            ['systemctl', '--user', 'stop', 'llama-server.service'],
            router.systemd.calls,
        )

    def test_stop_leaves_a_server_started_outside_systemd_alone(self):
        router = FakeRouter(preset())
        systemd = FakeSystemd(router, active='inactive')
        with (
            router,
            routed(router, systemd),
            self.assertRaisesRegex(ValueError, 'outside systemd'),
        ):
            backend.control('stop')
        self.assertNotIn('stop', systemd.verbs())

    def test_status_names_a_foreign_listener_and_accepts_any_running_server(self):
        def respond(handler):
            reply(handler, b'<html>Another app</html>')

        with (
            loopback(respond) as (url, _),
            patch.dict(os.environ),
            patch.object(
                backend,
                'settings',
                return_value=dict(LLAMA_ARG_PORT=url.rsplit(':', 1)[1]),
            ),
            patch.object(backend, 'run', side_effect=FakeSystemd(active='inactive')),
            patch.object(backend.shutil, 'which', return_value=None),
        ):
            os.environ.pop('LLAMA_API_KEY', None)
            result = backend.status()
        self.assertFalse(result['online'])
        self.assertFalse(result['installed'])
        self.assertIn('Port ' + url.rsplit(':', 1)[1], result['error'])
        self.assertIn('did not answer as llama.cpp', result['error'])
        router = FakeRouter(preset())
        with (
            router,
            routed(router, FakeSystemd(router, load='not-found', active='inactive')),
            patch.object(backend.shutil, 'which', return_value=None),
        ):
            result = backend.status()
        self.assertTrue(result['online'])
        self.assertTrue(result['installed'])
        self.assertFalse(result['service'])
        self.assertEqual(result['url'], router.url)

    def test_running_or_failed_unit_without_a_listener_is_explained(self):
        for active, message in [
            ('active', 'not responding'),
            ('failed', 'failed to start'),
            ('inactive', ''),
        ]:
            router = FakeRouter(listening=False)
            with (
                self.subTest(active=active),
                router,
                routed(router, FakeSystemd(router, active=active)),
            ):
                result = backend.status()
            self.assertFalse(result['online'])
            self.assertEqual(result['state'], active)
            if message:
                self.assertIn(message, result['error'])
            else:
                self.assertEqual(result['error'], '')

    def test_port_comes_from_the_unit_environment_file_and_the_host_stays_loopback(
        self,
    ):
        default = 'http://127.0.0.1:9931'
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(os.environ, XDG_CONFIG_HOME=directory),
        ):
            settings = Path(directory) / 'llama/server/environment.conf'
            self.assertEqual(backend.server_url(), default)
            settings.parent.mkdir(parents=True)
            for text, url in [
                (
                    'LLAMA_ARG_HOST=0.0.0.0\nLLAMA_ARG_PORT=12345\n',
                    'http://127.0.0.1:12345',
                ),
                (
                    '# LLAMA_ARG_PORT=1\nLLAMA_ARG_PORT="8080"\n',
                    'http://127.0.0.1:8080',
                ),
                ("  LLAMA_ARG_PORT='8081'  \n", 'http://127.0.0.1:8081'),
                ('HF_TOKEN=unrelated\nexport LLAMA_ARG_PORT=1\n', default),
                ('LLAMA_ARG_PORT=\n', default),
                ('', default),
            ]:
                with self.subTest(text=text):
                    settings.write_text(text)
                    self.assertEqual(backend.server_url(), url)
            for port in ('0', '70000', '80a', '٣٣', '-1', '1e3'):
                with self.subTest(port=port):
                    settings.write_text(f'LLAMA_ARG_PORT={port}\n')
                    with self.assertRaisesRegex(ValueError, 'port'):
                        backend.server_url()
            settings.write_text('LLAMA_ARG_PORT=12345\n')
            with patch.object(Path, 'read_text', side_effect=PermissionError):
                self.assertEqual(backend.server_url(), default)

    def test_api_key_comes_from_the_environment_then_the_unit_environment_file(self):
        router = FakeRouter(preset(), key='file key')
        with (
            router,
            tempfile.TemporaryDirectory() as directory,
            patch.dict(os.environ, XDG_CONFIG_HOME=directory),
            patch.object(backend, 'run', side_effect=FakeSystemd(router)),
        ):
            os.environ.pop('LLAMA_API_KEY', None)
            settings = Path(directory) / 'llama/server/environment.conf'
            settings.parent.mkdir(parents=True)
            settings.write_text(
                f'# Router settings\nLLAMA_ARG_PORT={router.port}\n'
                'HF_TOKEN=unrelated\nLLAMA_API_KEY="file key"\n'
            )
            accepted = backend.status()
            with patch.dict(os.environ, LLAMA_API_KEY='shell key'):
                rejected = backend.status()
                router.key = 'shell key'
                self.assertTrue(backend.status()['models'])
        self.assertTrue(accepted['online'])
        self.assertEqual(accepted['error'], '')
        self.assertTrue(rejected['online'])
        self.assertEqual(
            rejected['error'],
            'llama.cpp returned HTTP 401. Check its API key and settings.',
        )
        self.assertEqual(
            [seen.authorization for seen in router.seen],
            ['Bearer file key', 'Bearer shell key', 'Bearer shell key'],
        )

    def test_first_send_downloads_the_preset_then_chats(self):
        reference = 'fixture/new-GGUF:Q4_K_M'
        # An earlier interrupted download is resumed rather than discarded.
        rows = [preset('new', downloaded=False), cached(reference, 'incomplete')]
        emitted = []
        with (
            serving(*rows, replies=[answer('Ready.')], download_polls=2) as router,
            patch.object(backend, 'emit', side_effect=emitted.append),
            patch.object(backend.time, 'sleep'),
        ):
            backend.chat(
                dict(model='new', messages=[dict(role='user', content='hello')])
            )
        self.assertEqual(router.writes()[0], ('POST', '/models', dict(model=reference)))
        self.assertEqual(
            [path for _, path, _ in router.writes()[1:]], ['/v1/chat/completions']
        )
        # The request followed complete files; a preset never downloads on load.
        self.assertEqual(len(router.completions), 1)
        self.assertEqual(router.completions[0]['model'], 'new')
        self.assertEqual(''.join(row.get('text', '') for row in emitted), 'Ready.')
        self.assertEqual(emitted[-1]['type'], 'done')

    def test_first_send_reuses_a_running_download(self):
        reference = 'fixture/new-GGUF:Q4_K_M'
        rows = [preset('new', downloaded=False), cached(reference, 'downloading')]
        with (
            serving(*rows, replies=[DONE], download_polls=3) as router,
            patch.object(backend, 'emit'),
            patch.object(backend.time, 'sleep'),
        ):
            backend.chat(
                dict(model='new', messages=[dict(role='user', content='hello')])
            )
        self.assertEqual(
            [path for _, path, _ in router.writes()], ['/v1/chat/completions']
        )

    def test_first_send_reports_a_failed_download_without_chatting(self):
        with (
            serving(preset('new', downloaded=False), download_polls=1) as router,
            patch.object(backend, 'emit'),
            patch.object(backend.time, 'sleep'),
        ):
            router.failing = True
            with self.assertRaisesRegex(ValueError, 'download failed'):
                backend.chat(
                    dict(model='new', messages=[dict(role='user', content='hello')])
                )
        self.assertEqual(router.completions, [])

    def test_downloaded_only_callers_never_start_a_download(self):
        with serving(preset('new', downloaded=False)) as router:
            with self.assertRaisesRegex(ValueError, 'Download this model'):
                backend.chat(
                    dict(model='new', messages=[dict(role='user', content='hello')]),
                    downloaded_only=True,
                )
        self.assertEqual(router.writes(), [])


# Stands in for backend.py in the QML fixtures, speaking its status contract.
FAKE_BACKEND = """import json,sys,time,os,pathlib
value=json.loads(sys.stdin.readline())
if value['op'] in ('attach','paste'):
    if value['op']=='attach':
        import attachments
        print(json.dumps(attachments.prepare(value['urls'])),flush=True)
    else:
        path=pathlib.Path(os.environ['XDG_STATE_HOME'])/'clipboard.json'
        print(path.read_text(),flush=True)
    sys.exit(0)
def job(**values):
    return dict(model_name='new',repository='fixture/new-GGUF:Q4_K_M',running=True,status='downloading',error='',bytes_downloaded=25,bytes_total=100)|values
def save(path,state):
    path.parent.mkdir(parents=True,exist_ok=True);temporary=path.with_suffix('.'+value['op']);temporary.write_text(json.dumps(state));temporary.replace(path)
if value['op']=='chat':
    log=pathlib.Path(os.environ['XDG_STATE_HOME'])/'request.json'
    log.parent.mkdir(parents=True,exist_ok=True);log.write_text(json.dumps(value))
    path=log.with_name('fixture.json');state=json.loads(path.read_text())
    if value['model']=='new' and not state['new']:
        # A first message downloads the preset through the router, which lists
        # the job, then waits for the files. A running download is reused.
        if not any(row['running'] for row in state['downloads']):
            state['downloads']=[job()];state['chatDownloads']=state.get('chatDownloads',0)+1;save(path,state)
        deadline=time.monotonic()+12
        while not json.loads(path.read_text())['new']:
            if time.monotonic()>deadline:raise RuntimeError('Download fixture timed out')
            time.sleep(.05)
    print(json.dumps(dict(type='delta',text='',reasoning='A short model thought.',thinking=True)),flush=True)
    limited=value['messages'][-1]['content']=='reasoning only' and value.get('thinking')!='off'
    if not limited:print(json.dumps(dict(type='delta',text='A compact **answer**.\\n\\n```python\\nprint("hello")\\n```')),flush=True)
    if value['messages'][-1]['content']=='wait': time.sleep(8)
    if value['messages'][-1]['content']=='pause': time.sleep(.6)
    if value['messages'][-1]['content']=='flood':
        print(json.dumps(dict(type='delta',text='x'*170000)),flush=True);time.sleep(8)
    print(json.dumps(dict(type='done',limited=limited)),flush=True)
else:
    path=pathlib.Path(os.environ['XDG_STATE_HOME'])/'fixture.json'
    state=json.loads(path.read_text()) if path.exists() else dict(online=True,loaded=True,new=False,downloads=[])
    op=value['op']
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.with_name('operations.log').open('a') as log:log.write(op+(' reload' if value.get('reload') is True else '')+'\\n')
    if op=='status':
        with path.with_name('polls.log').open('a') as log:log.write('status\\n')
    if op in ('connect','start'):
        if state.get('connectError'):
            print(json.dumps(dict(type='error',error=state['connectError'])),flush=True);sys.exit(0)
        state['online']=not state.get('connectOffline')
    if op=='stop':state['online']=False
    if op=='unload':state['loaded']=False;state.pop('instances',None)
    if op=='delete':
        if state.get('deleteError'):
            print(json.dumps(dict(type='error',error=state['deleteError'])),flush=True);sys.exit(0)
        state['deleted']=state.get('deleted',[])+[value['model']]
        if value['model']=='local':state['loaded']=False
    if op=='cancel':state['cancelled']=state.get('cancelled',0)+1;state['downloads']=[]
    if op=='download':
        state['manualDownloads']=state.get('manualDownloads',0)+1
        state['downloads']=[job()]
    if op!='status' or not path.exists():save(path,state)
    models=[dict(id='local',downloaded=True,size=0.5,labels=['chat','vision','reasoning']),dict(id='code',downloaded=True,size=2,labels=['chat']),dict(id='new',downloaded=state['new'],size=2.5 if state['new'] else 0,labels=['chat'])]
    for row in models:
        row.update(label=row['id'],supportsTools='tools' in row['labels'],target=row['id'],repository='fixture/'+row['id']+'-GGUF:Q4_K_M',context=32768)
        if row['id']=='new' and state.get('card'):row.update(state['card'])
        if row['id']=='local' and state.get('sharedWith'):row['sharedWith']=state['sharedWith']
        if row['id'] in state.get('deleted',[]):row.update(downloaded=False,size=0)
    models.sort(key=lambda row:(not row['downloaded'],row['id']))
    loaded=state.get('instances',[dict(id='local',state='loaded',busy=False,pinned=False)] if state['loaded'] else [])
    online=state['online']
    print(json.dumps(dict(online=online,installed=True,service=True,state='active' if online else 'inactive',url='http://127.0.0.1:9931',models=models if online or state.get('cached') else [],loaded=loaded if online else [],downloads=state['downloads'] if online else [],error='')),flush=True)
"""

AGENT_FAKE_BACKEND = """import json,sys,os,pathlib
value=json.loads(sys.stdin.readline())
if value['op']=='status':
    print(json.dumps(dict(online=True,installed=True,service=True,state='active',url='http://127.0.0.1:9931',loaded=[dict(id='local',state='loaded',busy=False,pinned=False)],downloads=[],error='',models=[dict(id='local',label='local',downloaded=True,size=1,labels=['chat','tools'],supportsTools=True,target='local',repository='fixture/local-GGUF:Q4_K_M',context=32768)])),flush=True)
    sys.exit(0)
if value['op']!='chat':
    print(json.dumps(dict(type='error',error='unexpected operation')),flush=True)
    sys.exit(0)
print(json.dumps(dict(type='delta',text='I will check that command.',reasoning='',thinking=False)),flush=True)
activity=dict(id='approval-1',name='run_command',arguments=dict(command='uname -a'),state='pending_approval',summary='Waiting for your approval.',result={})
print(json.dumps(dict(type='tool',activity=activity)),flush=True)
decision=json.loads(sys.stdin.readline())
state=pathlib.Path(os.environ['XDG_STATE_HOME']);state.mkdir(parents=True,exist_ok=True)
(state/'decisions.log').open('a').write(json.dumps(decision)+'\\n')
activity['state']='rejected' if decision.get('approved') is not True else 'completed'
activity['summary']='Rejected; operation was not run.' if decision.get('approved') is not True else 'Command exited 0.'
activity['result']={'error':'The user rejected this operation.','rejected':True} if decision.get('approved') is not True else {'stdout':'Linux fixture','stderr':'','exit_code':0}
print(json.dumps(dict(type='tool',activity=activity)),flush=True)
write_activity=dict(id='write-2',name='write_file',arguments=dict(path='/tmp/assistant.conf',content='safe = true\\n'),state='pending_approval',summary='Waiting for your approval.',result={})
print(json.dumps(dict(type='tool',activity=write_activity)),flush=True)
write_decision=json.loads(sys.stdin.readline())
(state/'decisions.log').open('a').write(json.dumps(write_decision)+'\\n')
write_activity['state']='completed' if write_decision.get('approved') is True else 'rejected'
write_activity['summary']='Wrote /tmp/assistant.conf.' if write_decision.get('approved') is True else 'Rejected; operation was not run.'
write_activity['result']={'path':'/tmp/assistant.conf','written_bytes':11,'duration_ms':1} if write_decision.get('approved') is True else {'error':'The user rejected this operation.','rejected':True}
print(json.dumps(dict(type='tool',activity=write_activity)),flush=True)
print(json.dumps(dict(type='delta',text='I did not run the command.',reasoning='',thinking=False)),flush=True)
print(json.dumps(dict(type='done',limited=False)),flush=True)
"""


@unittest.skipUnless(support.QS, 'Quickshell is required')
class AssistantDrawerTests(unittest.TestCase):
    def run_qml(self, body, setup=None, **options):
        # A reply that outlives its page notifies; never on the session bus.
        return support.run_qml(self, body, setup, **{'isolate_bus': True, **options})

    def test_header_and_picker_controls_drive_the_router_through_the_backend(self):
        reference = 'fixture/new-GGUF:Q4_K_M'
        router = FakeRouter(
            preset('answering', state='loaded'),
            preset('local', ('chat', 'tools', 'vision', 'reasoning'), state='loaded'),
            preset('sleepy', state='sleeping'),
            preset('warming', state='loading'),
            preset('new', downloaded=False),
            preset('kokoro', ('speech',), repository='ggml-org/Kokoro-82M-GGUF'),
            cached('other/cached-GGUF:Q8_0'),
            listening=False,
        )
        router.busy['answering'] = (1, 0)
        router.progress[reference] = {
            'https://huggingface.co/fixture/new-GGUF/resolve/main/model.gguf': (
                250,
                1000,
            )
        }

        def setup(root):
            folder = root / 'config/llama/server'
            folder.mkdir(parents=True)
            (folder / 'environment.conf').write_text(f'LLAMA_ARG_PORT={router.port}\n')

        with (
            tempfile.TemporaryDirectory() as directory,
            router,
            patch.dict(os.environ),
        ):
            tools = Path(directory)
            calls, started = tools / 'systemctl.log', tools / 'started'
            # The user unit starts on request; its router listens soon after.
            (tools / 'systemctl').write_text(
                '#!/usr/bin/env python3\n'
                'import pathlib, sys\n'
                f'log, started = pathlib.Path({str(calls)!r}), pathlib.Path({str(started)!r})\n'
                "with log.open('a') as file:\n"
                "    file.write(' '.join(sys.argv[1:]) + '\\n')\n"
                "if sys.argv[1:3] == ['--user', 'show']:\n"
                "    print('LoadState=loaded')\n"
                "    print('ActiveState=' + ('active' if started.exists() else 'inactive'))\n"
                "elif sys.argv[1:3] == ['--user', 'start']:\n"
                '    started.touch()\n'
                'else:\n'
                '    sys.exit(1)\n'
            )
            (tools / 'llama-server').write_text('#!/bin/sh\nexit 1\n')
            for name in ('systemctl', 'llama-server'):
                (tools / name).chmod(0o755)
            os.environ['PATH'] = directory + os.pathsep + os.environ['PATH']
            os.environ.pop('LLAMA_API_KEY', None)
            stop = threading.Event()

            def unit():
                while not stop.wait(0.02):
                    if started.exists():
                        router.listen()
                        return

            threading.Thread(target=unit, daemon=True).start()
            try:
                log = self.run_qml(
                    """import QtQuick
import Quickshell
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {id:window;implicitWidth:480;implicitHeight:760;visible:true;color:Theme.background
  Loader {id:header;x:16;y:0;sourceComponent:drawer.headerActions}
  AssistantDrawer {id:drawer;x:16;y:40;width:448;height:704;active:true}
 }
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 function row(name){return find(drawer.modelPopup.contentItem,"assistantModelRow:"+name);}
 function action(name){return find(drawer.modelPopup.contentItem,"assistantModelAction:"+name);}
 function remove(name){return find(drawer.modelPopup.contentItem,"assistantModelDelete:"+name);}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>100)throw new Error("timeout "+stage+" "+AssistantService.error);
  if(!header.item)return;
  const server=find(header.item,"assistantServer");
  if(stage===0){
   if(!AssistantService.checked||AssistantService.checking)return;
   check(!AssistantService.online&&!AssistantService.error&&server.text==="Start llama.cpp"&&server.enabled,"stopped router has no start control: "+server.text+" "+AssistantService.error);
   check(!find(header.item,"assistantOpenApp"),"the header still opens another app");
   server.clicked();
  }else if(stage===1){
   if(AssistantService.checking||!AssistantService.online)return;
   check(server.text==="Stop llama.cpp"&&!AssistantService.error,"started router has no stop control: "+AssistantService.error);
   drawer.modelPopup.open();
  }else if(stage===2){
   if(AssistantService.checking||!row("new"))return;
   const rows=drawer.modelPopup.rows.map(entry=>entry.id).join(",");
   check(rows==="answering,local,sleepy,warming,new","picker lists more than the chat presets: "+rows);
   const states=["answering","local","sleepy","warming","new"].map(name=>row(name).parent.instanceState).join(",");
   check(states==="Answering,Loaded,Sleeping,Loading…,","instance states are not distinct: "+states);
   check(remove("local").enabled&&remove("sleepy").enabled&&!remove("answering").enabled&&!remove("warming").enabled,"deletion ignores running work");
   check(action("new").visible&&action("new").text==="Download model"&&action("new").iconName==="download","undownloaded preset has no download action");
   find(drawer.modelPopup.contentItem,"assistantModelsRefresh").clicked();
  }else if(stage===3){
   if(AssistantService.checking)return;
   action("new").clicked();
  }else if(stage===4){
   if(AssistantService.checking)return;
   const job=AssistantService.selectedDownload;
   check(AssistantService.selectedModel==="new"&&job?.running&&drawer.modelPopup.progress(job)===0.25,"router progress missing: "+JSON.stringify(job));
   check(find(drawer,"assistantStatus").text==="Downloading new · 25%","download status missing: "+find(drawer,"assistantStatus").text);
   check(action("new").text==="Cancel download"&&action("new").iconName==="x","a running download cannot be cancelled");
   action("new").clicked();
  }else if(stage===5){
   if(AssistantService.checking)return;
   check(!AssistantService.downloading&&!AssistantService.selectedDownload&&action("new").text==="Download model","the cancelled download is still listed");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
                    setup,
                )
            finally:
                stop.set()
            calls = calls.read_text().splitlines()
        # Handlers for signals the service no longer has are dead code.
        self.assertNotIn('Detected function', log)
        self.assertEqual(
            router.writes(),
            [
                ('POST', '/models', dict(model=reference)),
                ('POST', '/models/unload', dict(model=reference)),
                ('DELETE', '/models', dict(model=reference)),
            ],
        )
        # Refresh rescans; nothing the drawer polls loads or wakes a model.
        self.assertIn(
            dict(reload='1'), [seen.query for seen in router.requests('GET', '/models')]
        )
        self.assertEqual(router.woken, [])
        self.assertFalse([seen for seen in router.seen if seen.path.startswith('/v1/')])
        self.assertEqual(calls.count('--user start llama-server.service'), 1)
        self.assertEqual(
            set(calls),
            {
                '--user start llama-server.service',
                '--user show llama-server.service -p LoadState -p ActiveState',
                # Before connecting to a stopped unit: would its socket start it?
                '--user is-active llama-server-proxy.socket',
            },
        )

    def test_tool_activity_shows_exact_preview_and_rejection_continues_chat(self):
        def setup(root):
            (root / 'drawers/assistant/backend.py').write_text(AGENT_FAKE_BACKEND)

        self.run_qml(
            """import QtQuick
import Quickshell
import Quickshell.Io
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 property bool previewStarted:false
 property bool previewReady:false
 property var firstCard:null
 FloatingWindow {id:window;implicitWidth:420;implicitHeight:580;visible:true;color:Theme.background
  Item {id:preview;anchors.fill:parent
  Rectangle {anchors.fill:parent;color:Theme.background}
  AssistantDrawer {id:drawer;x:12;y:12;width:396;height:556;active:true}
  }
 }
 FileView {id:decisionFile;path:Quickshell.env("XDG_STATE_HOME")+"/decisions.log";blockLoading:true;printErrors:false}
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>90)throw new Error("timeout stage "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.checked||!AssistantService.online||AssistantService.checking)return;
   check(AssistantService.supportsTools,"tool-calling model capability was lost");
   AssistantService.draft="Run uname -a";check(AssistantService.send(),"agent send refused");
  }else if(stage===1){
   const card=find(drawer,"assistantToolActivity:approval-1");if(!card)return;
   check(find(card,"assistantToolApprove:approval-1").enabled,"approval control is unavailable");
   check(find(card,"assistantToolInput:approval-1").text==="uname -a","command preview is not exact");
   const disclosure=find(card,"assistantToolDetails:approval-1");
   check(disclosure.expanded,"approval preview did not start expanded");
   disclosure.clicked();check(!disclosure.expanded,"approval row cannot collapse");
   disclosure.clicked();check(disclosure.expanded&&find(card,"assistantToolApprove:approval-1").visible,"approval row did not restore review controls");
   check(find(drawer,"assistantSegment:1:0").item.segmentText.includes("I will check"),"activity replaced the assistant preface");
   check(!AssistantService.decideTool("missing",true),"unknown approval was sent");
   firstCard=card;card.showDetails=true;
   find(card,"assistantToolReject:approval-1").clicked();
   check(!AssistantService.decideTool("approval-1",true),"duplicate approval was sent");
  }else if(stage===2){
   const rows=JSON.parse(AssistantService.messages.get(1).toolActivitiesJson);
   if(rows.length<2||rows[1].state!=="pending_approval")return;
   check(rows[0].state==="rejected","rejection state missing");
   check(find(drawer,"assistantToolActivity:approval-1")===firstCard&&firstCard.showDetails,"tool update recreated the expanded row");
   const writeCard=find(drawer,"assistantToolActivity:write-2");
   check(find(writeCard,"assistantToolInput:write-2").text.includes("safe = true"),"full proposed file content is not shown");
   const folder=Quickshell.env("DISPLAY_PREVIEW_DIR");
   if(folder&&!previewStarted){
    previewStarted=true;
    preview.grabToImage(result=>{result.saveToFile(folder+"/assistant-agent.png");previewReady=true;});
    return;
   }
   if(folder&&!previewReady)return;
   find(writeCard,"assistantToolApprove:write-2").clicked();
  }else if(stage===3){
   if(AssistantService.generating)return;
   const rows=JSON.parse(AssistantService.messages.get(1).toolActivitiesJson);
   check(rows[0].state==="rejected"&&rows[1].state==="completed","tool decisions were not reflected");
   check(AssistantService.messages.get(1).body.includes("did not run"),"assistant did not continue after rejection");
   check(find(drawer,"assistantToolOutput:approval-1").text.includes("rejected"),"expanded result is missing");
   decisionFile.reload();decisionFile.waitForJob();
   const decisions=decisionFile.text().trim().split("\\n").map(JSON.parse);
   check(decisions.length===2&&decisions[0].approved===false&&decisions[1].approved===true,"tool decisions were not sent to the backend");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
            setup,
        )

    def test_stop_keeps_tool_context_and_terminal_states_in_the_conversation(self):
        def setup(root):
            preamble = AGENT_FAKE_BACKEND.split(
                "print(json.dumps(dict(type='delta',text='I will check that command.'"
            )[0]
            script = (
                preamble
                + """import signal,time
completed=dict(id='read-1',name='read_file',arguments={'path':'/tmp/example'},state='completed',summary='Read file.',result={'content':'confirmed configuration'})
running=dict(id='run-2',name='run_command',arguments={'command':'sleep 20'},state='running',summary='Running',result={})
context=[{'role':'assistant','content':None,'tool_calls':[{'id':'read-api','type':'function','function':{'name':'read_file','arguments':'{}'}}]},{'role':'tool','tool_call_id':'read-api','content':'confirmed configuration'},{'role':'assistant','content':'Workflow interrupted.'}]
def stop(*args):
    print(json.dumps(dict(type='context',tool_context=context)),flush=True)
    print(json.dumps(dict(type='cancelled')),flush=True)
    sys.exit(0)
signal.signal(signal.SIGTERM,stop)
print(json.dumps(dict(type='tool',activity=completed)),flush=True)
print(json.dumps(dict(type='tool',activity=running)),flush=True)
time.sleep(10)
"""
            )
            (root / 'drawers/assistant/backend.py').write_text(script)

        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {implicitWidth:380;implicitHeight:500;visible:true
  AssistantDrawer {id:drawer;anchors.fill:parent;active:true}
 }
 function check(value,message){if(!value)throw new Error(message);}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>80)throw new Error("timeout stage "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   AssistantService.draft="Investigate";check(AssistantService.send(),"send failed");
  }else if(stage===1){
   const rows=JSON.parse(AssistantService.messages.get(1).toolActivitiesJson);
   if(rows.length<2)return;
   AssistantService.cancel();
  }else if(stage===2){
   if(AssistantService.generating)return;
   const row=AssistantService.messages.get(1);
   const activities=JSON.parse(row.toolActivitiesJson);
   check(row.state==="stopped","interruption was not shown");
   check(activities[0].state==="completed"&&activities[1].state==="cancelled","terminal tool states were lost");
   check(row.toolContextJson.includes("confirmed configuration"),"Stop discarded completed results");
   check(!AssistantService.error,"cancellation became an error: "+AssistantService.error);
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
            setup,
        )

    def test_composer_popups_fit_a_short_narrow_drawer(self):
        def setup(root):
            (root / 'drawers/assistant/backend.py').write_text(FAKE_BACKEND)

        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {id:window;implicitWidth:380;implicitHeight:420;visible:true
  AssistantDrawer {id:drawer;x:12;y:12;width:356;height:396;active:true}
 }
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 function fits(popup){const surface=popup.contentItem.parent;const p=surface.mapToItem(window.contentItem,0,0);check(p.x>=0&&p.y>=0&&p.x+surface.width<=window.width&&p.y+surface.height<=window.height,"popup escapes viewport: "+p.x+","+p.y+" "+surface.width+"x"+surface.height);}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>80)throw new Error("timeout stage "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   find(drawer,"assistantModel").clicked();
  }else if(stage===1){
   if(!drawer.modelPopup.visible||AssistantService.checking)return;
   fits(drawer.modelPopup);drawer.modelPopup.close();
   find(drawer,"assistantOptions").clicked();
  }else if(stage===2){
   if(!drawer.optionsPopup.visible)return;
   fits(drawer.optionsPopup);
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
            setup,
        )

    def test_opening_drawer_and_model_picker_never_start_the_router(self):
        def setup(root):
            (root / 'drawers/assistant/backend.py').write_text(FAKE_BACKEND)
            (root / 'state').mkdir()
            (root / 'state/fixture.json').write_text(
                json.dumps(
                    dict(
                        online=False, cached=True, loaded=False, new=False, downloads=[]
                    )
                )
            )

        self.run_qml(
            """import QtQuick
import Quickshell
import Quickshell.Io
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {implicitWidth:480;implicitHeight:760;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:728;active:true}
 }
 FileView {id:operations;path:Quickshell.env("XDG_STATE_HOME")+"/operations.log";blockLoading:true;printErrors:false}
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>90)throw new Error("timeout "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.checked||AssistantService.checking)return;
   check(!AssistantService.online&&AssistantService.models.length===3,"opening drawer started the engine or lost the last listing");
   check(find(drawer,"assistantModel").enabled,"cold model picker is disabled");
   drawer.optionsPopup.open();
   check(!find(drawer.optionsPopup.contentItem,"assistantBackend"),"options still offer an inference backend");
   drawer.optionsPopup.close();
   AssistantService.draft="keep this draft";drawer.active=false;
  }else if(stage===1){
   // A fast status reply can precede the asynchronous page load.
   AssistantService.drawerOpen=true;
  }else if(stage===2){
   if(AssistantService.checking)return;
   drawer.active=true;
   check(!AssistantService.checking,"page activation repeated the completed status request");
   operations.reload();operations.waitForJob();
   check(operations.text().trim()==="status\\nstatus"&&!AssistantService.online,"expected one status per open");
   find(drawer,"assistantModel").clicked();
  }else if(stage===3){
   if(AssistantService.checking)return;
   check(drawer.modelPopup.visible&&drawer.modelPopup.rows.length===3&&!AssistantService.online,"picker started the router or lost the last listing");
   check(find(drawer.modelPopup.contentItem,"assistantModelAction:new").enabled,"a stopped router cannot be asked to download");
   find(drawer.modelPopup.contentItem,"assistantModelRow:code").clicked();
   check(AssistantService.selectedModel==="code"&&AssistantService.canSend,"cold picker cannot select a model");
   AssistantService.drawerOpen=false;
   drawer.active=false;
  }else if(stage===4){
   operations.reload();operations.waitForJob();
   const log=operations.text().trim().split("\\n");
   check(log.every(op=>op==="status"),"drawer made unsolicited lifecycle calls: "+log);
   check(!AssistantService.online&&AssistantService.draft==="keep this draft"&&!AssistantService.messages.count,"closing idle drawer started the router or lost draft");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
            setup,
        )

    def test_cold_send_and_retry_validate_saved_choice_without_persisted_catalogue(
        self,
    ):
        for saved, start_error in [
            ('local', ''),
            ('missing', ''),
            ('local', 'Cannot start llama.cpp'),
        ]:
            with self.subTest(saved=saved, start_error=start_error):

                def setup(root):
                    (root / 'drawers/assistant/backend.py').write_text(FAKE_BACKEND)
                    (root / 'state').mkdir()
                    (root / 'state/fixture.json').write_text(
                        json.dumps(
                            dict(
                                online=False,
                                loaded=False,
                                new=False,
                                downloads=[],
                                connectError=start_error,
                            )
                        )
                    )
                    (root / 'config/quickshell/desktop/assistant.json').write_text(
                        json.dumps(dict(model=saved, thinking={saved: 'off'}))
                    )
                    (root / 'context.txt').write_text('Frozen context')

                self.run_qml(
                    """import QtQuick
import Quickshell
import Quickshell.Io
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 readonly property string saved:SAVED_CHOICE
 readonly property bool fails:EXPECTED_FAILURE
 FloatingWindow {implicitWidth:480;implicitHeight:760;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:728;active:true}
 }
 FileView {id:payload;path:Quickshell.env("XDG_STATE_HOME")+"/request.json";blockLoading:true;printErrors:false}
 function check(value,message){if(!value)throw new Error(message);}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>90)throw new Error("timeout "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.checked||AssistantService.checking)return;
   check(!AssistantService.online&&!AssistantService.selectedEntry&&AssistantService.selectedModel===saved,"cold saved choice unavailable or opening started the engine");
   AssistantService.draft="hello";AssistantService.attachUrls([Qt.resolvedUrl("context.txt")]);
  }else if(stage===1){
   if(AssistantService.preparing)return;
   check(AssistantService.canSend&&AssistantService.send(),"cold Send cannot start llama.cpp");
   if(!fails)AssistantService.draft="next draft";
   drawer.active=false;
  }else if(stage===2){
   if(AssistantService.checking||AssistantService.generating)return;
   if(fails){
    check(!!AssistantService.error&&!AssistantService.messages.count&&AssistantService.draft==="hello"&&AssistantService.attachments.length===1,"startup failure or missing saved model lost the frozen draft or submitted another model");
    console.log("DISPLAY_PASS");Qt.quit();return;
   }
   check(AssistantService.online&&AssistantService.messages.count===2&&AssistantService.draft==="next draft","first cold reply failed or lost next typing");
   payload.reload();payload.waitForJob();const sent=JSON.parse(payload.text());
   check(sent.model===saved&&sent.thinking==="off"&&sent.messages[0].content==="hello"&&sent.messages[0].attachments[0].text==="Frozen context","cold send lost settings, prompt or frozen files");
   AssistantService.setServer(false);
  }else if(stage===3){
   if(AssistantService.checking)return;
   check(!AssistantService.online,"explicit Stop failed");
   AssistantService.retry();
  }else if(stage===4){
   if(AssistantService.checking||AssistantService.generating)return;
   check(AssistantService.online&&!AssistantService.error&&AssistantService.messages.count===2&&AssistantService.messages.get(1).state==="done"&&AssistantService.draft==="next draft","offline retry did not start on demand or lost the conversation");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""".replace('SAVED_CHOICE', json.dumps(saved)).replace(
                        'EXPECTED_FAILURE',
                        json.dumps(bool(start_error or saved == 'missing')),
                    ),
                    setup,
                )

    def test_unified_rows_tooltips_selection_and_native_delete_are_independent(self):
        def setup(root):
            (root / 'drawers/assistant/backend.py').write_text(FAKE_BACKEND)
            (root / 'state').mkdir()
            (root / 'state/fixture.json').write_text(
                json.dumps(
                    dict(
                        online=True,
                        loaded=True,
                        new=False,
                        downloads=[],
                        card=dict(label='Fresh 8B', publisher='Example · France',
                                  downloadGB=5.2, summary='Draft short letters.'),
                        sharedWith=['long'],
                        deleteError='Disk is read-only',
                    )
                )
            )

        self.run_qml(
            """import QtQuick
import QtTest
import Quickshell
import Quickshell.Io
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {id:window;implicitWidth:360;implicitHeight:500;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:328;height:468;active:true}
 }
 TestCase {id:input;name:"Model picker";when:false;parent:window.contentItem}
 FileView {id:fixture;path:Quickshell.env("XDG_STATE_HOME")+"/fixture.json";blockLoading:true;printErrors:false}
 Process {id:allowDelete
  command:["python3","-c","import pathlib,json,sys;p=pathlib.Path(sys.argv[1]);v=json.loads(p.read_text());v.pop('deleteError');t=p.with_suffix('.allow');t.write_text(json.dumps(v));t.replace(p)",Quickshell.env("XDG_STATE_HOME")+"/fixture.json"]
 }
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 function model(name){return find(drawer.modelPopup.contentItem,"assistantModelRow:"+name);}
 function action(name){return find(drawer.modelPopup.contentItem,"assistantModelAction:"+name);}
 function remove(name){return find(drawer.modelPopup.contentItem,"assistantModelDelete:"+name);}
 function tip(name){return model(name).data.find(item=>item.objectName==="assistantModelToolTip:"+name);}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>90)throw new Error("timeout "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   AssistantService.draft="hello";check(AssistantService.send(),"send refused");
  }else if(stage===1){
   if(AssistantService.generating)return;
   AssistantService.draft="keep this draft";drawer.modelPopup.open();
  }else if(stage===2){
   check(drawer.modelPopup.rows.map(row=>row.id).join(",")==="code,local,new"&&!find(drawer.modelPopup.contentItem,"assistantModelFilter"),"downloaded and available models are not in one ordered list");
   check(remove("code").visible&&remove("local").visible&&!remove("new").visible&&!action("code").visible&&action("new").visible,"download and delete actions do not match model availability");
   check(remove("local").holdDuration===1300&&remove("local").armed,"deleting a model is not a deliberate hold");
   input.mouseClick(model("code"),2,model("code").height-2);
  }else if(stage===3){
   check(AssistantService.selectedModel==="code"&&!drawer.modelPopup.visible,"row padding cannot select model");
   drawer.modelPopup.open();
  }else if(stage===4){
   check(!find(model("code"),"assistantModelStatus:code").visible,"idle row shows redundant metadata");
   check(tip("new").text.includes("Draft short letters.")&&tip("new").text.includes("No desktop tools")&&tip("new").text.includes("France"),"missing undownloaded model details");
   check(find(model("new"),"assistantModelStatus:new").text.includes("5.2 GB"),"missing size before download");
   check(tip("local")?.target===model("local")&&tip("local").text.includes("500 MB")&&tip("local").text.includes("fixture/local-GGUF:Q4_K_M")&&tip("local").text.includes("token context"),"metadata tooltip is not attached to whole row: "+tip("local")?.text);
   const search=find(drawer.modelPopup.contentItem,"assistantModelSearch");
   for(const term of ["france","short letters","Fresh 8B"]){
    search.text=term;
    check(drawer.modelPopup.rows.length===1&&drawer.modelPopup.rows[0].id==="new","card search missed "+term);
   }
   search.clear();
   input.mouseMove(model("local"),2,model("local").height-2);
  }else if(stage===5){
   if(!tip("local").requested)return;
   const idle=AssistantService.loaded;
   check(remove("local").hint.includes("long"),"missing shared download warning");
   AssistantService.loaded=[{id:"long",state:"loaded",busy:false,pinned:false}];
   check(!remove("local").enabled&&remove("local").hint.includes("Unload long"),"shared weights in use are deletable");
   for(const instance of [{state:"loaded",busy:true},{state:"loading",busy:false}]){
    AssistantService.loaded=[Object.assign({id:"local",pinned:false},instance)];
    check(!AssistantService.canDeleteModel("local")&&!remove("local").enabled,"an answering or loading model is deletable");
    AssistantService.deleteModel("local");check(!AssistantService.working,"guard sent unsafe deletion");
   }
   AssistantService.loaded=[{id:"local",state:"sleeping",busy:false,pinned:false}];
   check(AssistantService.canDeleteModel("local")&&remove("local").enabled,"a sleeping model cannot be deleted");
   AssistantService.loaded=idle;
   input.mouseClick(remove("local"));
   check(!AssistantService.working&&drawer.modelPopup.visible&&AssistantService.selectedModel==="code","a click without holding deleted or selected a model");
   remove("local").confirmed();
  }else if(stage===6){
   if(AssistantService.checking)return;
   check(AssistantService.error==="Disk is read-only"&&find(drawer.modelPopup.contentItem,"assistantModelError").text===AssistantService.error&&AssistantService.models.find(row=>row.id==="local").downloaded,"failed delete changed model state or hid error");
   check(drawer.modelPopup.visible&&AssistantService.selectedModel==="code","delete click selected row or closed picker");
   allowDelete.running=true;
  }else if(stage===7){
   if(allowDelete.running)return;
   remove("local").confirmed();
  }else if(stage===8){
   if(AssistantService.checking)return;
   check(!AssistantService.error&&!AssistantService.models.find(row=>row.id==="local").downloaded&&!AssistantService.selectedLoaded,"native deletion did not refresh installed/loaded state");
   check(drawer.modelPopup.visible&&AssistantService.selectedModel==="code"&&AssistantService.messages.count===2&&AssistantService.draft==="keep this draft","deletion changed selection, conversation or draft");
   fixture.reload();fixture.waitForJob();const state=JSON.parse(fixture.text());check(state.deleted.join(",")==="local"&&!state.loaded,"delete did not unload and target exactly one model");
   check(!remove("local").visible&&action("local").visible,"deleted model did not regain a download action");
  }else if(stage===9){
   input.mouseClick(model("local"),2,model("local").height-2);
  }else if(stage===10){
   check(AssistantService.selectedModel==="local"&&!AssistantService.modelAvailable&&AssistantService.canSend&&!drawer.modelPopup.visible,"deleted catalogue model cannot be selected again: "+JSON.stringify({model:AssistantService.selectedModel,available:AssistantService.modelAvailable,canSend:AssistantService.canSend,busy:AssistantService.busy,popup:drawer.modelPopup.visible,button:model("local")?.mapToItem(window.contentItem,0,0),height:model("local")?.height,width:model("local")?.width}));
   drawer.modelPopup.open();
  }else if(stage===11){
   check(drawer.modelPopup.rows[0].id==="code"&&drawer.modelPopup.rows.slice(1).every(row=>!row.downloaded),"deletion did not retain downloaded-first ordering");
   const folder=Quickshell.env("DISPLAY_PREVIEW_DIR");
   if(folder)drawer.modelPopup.contentItem.parent.grabToImage(result=>result.saveToFile(folder+"/assistant-models-unified.png"));
  }else if(stage===12){
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
            setup,
        )

    def test_first_send_downloads_through_the_router_and_survives_stop_retry(self):
        def setup(root):
            (root / 'drawers/assistant/backend.py').write_text(FAKE_BACKEND)
            (root / 'reference.txt').write_text('Frozen first-use context')

        self.run_qml(
            """import QtQuick
import Quickshell
import Quickshell.Io
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {implicitWidth:480;implicitHeight:760;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:728;active:true}
 }
 FileView {id:payload;path:Quickshell.env("XDG_STATE_HOME")+"/request.json";blockLoading:true;printErrors:false}
 FileView {id:fixture;path:Quickshell.env("XDG_STATE_HOME")+"/fixture.json";blockLoading:true;printErrors:false}
 FileView {id:polls;path:Quickshell.env("XDG_STATE_HOME")+"/polls.log";blockLoading:true;printErrors:false}
 Process {id:completeDownload
  command:["python3","-c","import pathlib,json,sys;p=pathlib.Path(sys.argv[1]);v=json.loads(p.read_text());v.update(new=True,downloads=[]);t=p.with_suffix('.complete');t.write_text(json.dumps(v));t.replace(p)",Quickshell.env("XDG_STATE_HOME")+"/fixture.json"]
 }
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>100)throw new Error("timeout "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   AssistantService.draft="first request";
   drawer.modelPopup.open();
  }else if(stage===1){
   const action=find(drawer.modelPopup.contentItem,"assistantModelRow:new");if(!action)return;
   action.clicked();
   check(AssistantService.selectedModel==="new"&&!AssistantService.modelAvailable&&AssistantService.canSend,"undownloaded selection cannot send");
   check(!AssistantService.downloading&&!AssistantService.generating,"selection started a download");
   AssistantService.chooseThinking("off");
   AssistantService.attachUrls([Qt.resolvedUrl("reference.txt")]);
  }else if(stage===2){
   if(AssistantService.preparing)return;
   check(AssistantService.attachments.length===1,"context import failed");
   check(AssistantService.send(),"first send refused");
   AssistantService.draft="next draft";drawer.active=false;
  }else if(stage===3){
   fixture.reload();fixture.waitForJob();polls.reload();polls.waitForJob();
   if(!JSON.parse(fixture.text()).chatDownloads||polls.text().trim().split("\\n").length<2||AssistantService.checking||!AssistantService.selectedDownload)return;
   check(AssistantService.generating&&!AssistantService.observed&&!AssistantService.modelAvailable,"download request did not survive closing drawer");
   payload.reload();payload.waitForJob();const sent=JSON.parse(payload.text());
   check(sent.model==="new"&&sent.thinking==="off"&&sent.messages.length===1,"first-use request lost settings or context");
   check(sent.messages[0].content==="first request"&&sent.messages[0].attachments[0].text==="Frozen first-use context","request lost frozen draft or attachment");
   check(AssistantService.selectedDownload.running&&find(drawer,"assistantStatus").text==="Downloading new · 25%","the router's download has no status: "+find(drawer,"assistantStatus").text);
   AssistantService.cancel();
  }else if(stage===4){
   if(AssistantService.generating||AssistantService.checking)return;
   check(AssistantService.messages.get(1).state==="stopped"&&!AssistantService.error,"download wait could not be stopped");
   fixture.reload();fixture.waitForJob();
   check(JSON.parse(fixture.text()).downloads[0].running&&!JSON.parse(fixture.text()).cancelled&&!AssistantService.modelAvailable,"stopping the reply interfered with the router's download");
   AssistantService.retry();check(AssistantService.messages.get(1).state==="streaming","undownloaded model cannot retry");
  }else if(stage===5){
   if(!AssistantService.generating)return;
   completeDownload.running=true;
  }else if(stage===6){
   if(completeDownload.running||AssistantService.generating)return;
   drawer.active=true;
  }else if(stage===7){
   if(AssistantService.checking||!AssistantService.modelAvailable)return;
   check(!AssistantService.error&&!AssistantService.downloading,"the download did not become ready");
   check(AssistantService.messages.count===2&&AssistantService.messages.get(1).state==="done"&&AssistantService.messages.get(1).body.includes("answer"),"first message did not answer exactly once");
   check(AssistantService.draft==="next draft"&&!AssistantService.attachments.length,"download lost new typing or retained submitted attachments");
   fixture.reload();fixture.waitForJob();const state=JSON.parse(fixture.text());
   check(state.chatDownloads===1&&!state.manualDownloads,"the retry started another download or the drawer issued its own");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
            setup,
        )

    def test_thinking_only_cutoff_guidance_and_off_for_an_unlabelled_model(self):
        def setup(root):
            (root / 'drawers/assistant/backend.py').write_text(FAKE_BACKEND)

        self.run_qml(
            """import QtQuick
import Quickshell
import Quickshell.Io
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {implicitWidth:480;implicitHeight:760;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:728;active:true}
 }
 FileView {id:payload;path:Quickshell.env("XDG_STATE_HOME")+"/request.json";blockLoading:true;printErrors:false}
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>90)throw new Error("timeout "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   AssistantService.chooseModel("code");
   check(!AssistantService.selectedEntry.labels.includes("reasoning"),"fixture has reasoning label");
   AssistantService.draft="reasoning only";check(AssistantService.send(),"send refused");
  }else if(stage===1){
   if(AssistantService.generating)return;
   check(AssistantService.messages.get(1).state==="limited"&&!AssistantService.messages.get(1).body&&!!AssistantService.messages.get(1).reasoning,"cutoff hid reasoning or invented an answer");
   check(AssistantService.error.includes("output limit")&&AssistantService.error.includes("Thinking → Off"),"thinking-only cutoff has no useful guidance");
   drawer.optionsPopup.open();
  }else if(stage===2){
   const choice=find(drawer.optionsPopup.contentItem,"assistantThinking");
   check(choice.visible,"thinking control hidden without catalogue label");
   choice.activated(2);check(AssistantService.thinkingMode==="off","cannot disable thinking");
   drawer.optionsPopup.close();
   find(drawer,"assistantRetry:1").clicked();
  }else if(stage===3){
   if(AssistantService.generating)return;
   check(!AssistantService.error&&AssistantService.messages.count===2&&AssistantService.messages.get(1).state==="done"&&AssistantService.messages.get(1).body.includes("answer"),"retry after disabling thinking failed");
   payload.reload();payload.waitForJob();const sent=JSON.parse(payload.text());
   check(sent.thinking==="off"&&sent.messages.length===1&&sent.messages[0].content==="reasoning only","retry resent thinking or lost native control");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
            setup,
        )

    def test_saved_choice_and_picker_search_by_repository_and_capability(self):
        def setup(root):
            (root / 'drawers/assistant/backend.py').write_text(FAKE_BACKEND)
            (root / 'config/quickshell/desktop/assistant.json').write_text(
                json.dumps(dict(model='code', length='balanced'))
            )

        self.run_qml(
            """import QtQuick
import Quickshell
import Quickshell.Io
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {implicitWidth:480;implicitHeight:760;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:728;active:true}
 }
 FileView {id:payload;path:Quickshell.env("XDG_STATE_HOME")+"/request.json";blockLoading:true;printErrors:false}
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 function search(text){find(drawer.modelPopup.contentItem,"assistantModelSearch").text=text;return drawer.modelPopup.rows.map(row=>row.id).join(",");}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>90)throw new Error("timeout "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   check(AssistantService.selectedModel==="code"&&AssistantService.responseLength==="balanced","saved choice missing");
   check(!AssistantService.selectedLoaded&&!AssistantService.canRelease,"an idle preset shares another model's instance");
   drawer.modelPopup.open();
  }else if(stage===1){
   if(AssistantService.checking)return;
   check(search("")==="code,local,new","downloaded presets are not listed first");
   check(search("local-gguf")==="local","search ignores the Hugging Face repository");
   check(search("vision")==="local","search ignores capability tags");
   check(search("fixture/")==="code,local,new"&&search("missing")==="","search matches the wrong presets");
   check(find(drawer.modelPopup.contentItem,"assistantModelResults").footerItem.children[0].text==="No matching local models","empty search has no explanation");
   search("local");find(drawer.modelPopup.contentItem,"assistantModelRow:local").clicked();
   check(AssistantService.selectedModel==="local"&&!drawer.modelPopup.visible,"search result cannot be selected");
   AssistantService.draft="hello";check(AssistantService.send(),"send refused");
  }else if(stage===2){
   if(AssistantService.generating)return;
   payload.reload();payload.waitForJob();const sent=JSON.parse(payload.text());
   check(sent.model==="local"&&sent.length==="balanced"&&!("backend" in sent)&&!("reset_backend" in sent),"request carries the wrong model or retired backend fields");
   drawer.width=308;drawer.height=408;drawer.modelPopup.open();
  }else if(stage===3){
   check(drawer.modelPopup.width<=drawer.width,"narrow picker overflow");
   drawer.active=false;check(!drawer.modelPopup.visible,"dismissal retained the picker");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
            setup,
        )

    def test_markdown_for_both_speakers_and_full_width_multiline_composer(self):
        source = (
            '    indented code\n\n# Notes\nFirst **bold** line\nSecond *italic* line\n\n'
            '- first item\n- second item\n\n'
            '| Left | Right |\n| --- | --- |\n| a | b |\n\n'
            '> quoted first\n> quoted second\n\n'
            '```python\nprint("hello")\n\nprint("goodbye")\n```\n\n'
            'Inline `literal **code**` stays literal.\n'
            'Multiline ``code\nspan`` ends here.\n'
            'Unclosed `backtick\nkeeps a newline.\n\n'
            '~~~text\nfenced\nlines\n~~~\n\n'
            '![Image label](https://example.invalid/no-fetch.png)\n'
            '<img src="https://example.invalid/no-fetch.png">'
        )

        def setup(root):
            (root / 'drawers/assistant/backend.py').write_text(FAKE_BACKEND)

        self.run_qml(
            r"""import QtQuick
import QtQuick.Controls
import QtTest
import Quickshell
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 id:root
 property int stage:0
 property int tries:0
 readonly property string source: MARKDOWN_SOURCE
 FloatingWindow {id:window;implicitWidth:480;implicitHeight:760;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:728;active:true}
 }
 TestCase {id:input;name:"Assistant input";when:false;parent:window.contentItem}
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 function rendered(page,message){const out=[];for(let i=0;;i++){const part=find(page,"assistantSegment:"+message+":"+i);if(!part)break;if(!["text","code"].includes(part.entry.kind))continue;const item=part.item;out.push(item.code?item.segmentText:item.getText(0,item.length).replace(/[\u2028\u2029]/g,"\n"));}return out.join("\n");}
 function prose(page,message){const out=[];for(let i=0;;i++){const part=find(page,"assistantSegment:"+message+":"+i);if(!part)break;if(part.entry.kind==="text")out.push(part.item.segmentText);}return out.join("\n");}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>80)throw new Error("timeout "+stage+" "+AssistantService.error);
  const composer=find(drawer,"assistantComposer");
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   AssistantService.draft=root.source;
   composer.forceActiveFocus();
  }else if(stage===1){
   check(composer.text===root.source&&composer.textFormat===TextEdit.PlainText,"draft Markdown was transformed");
   check(composer.width>drawer.width-32,"buttons still narrow the editor");
   const attach=find(drawer,"assistantAttach"),send=find(drawer,"assistantSend");
   const editor=find(drawer,"assistantEditor");
   check(attach.mapToItem(drawer,0,0).y>=editor.mapToItem(drawer,0,0).y+editor.height,"actions overlap editor");
   check(attach.y===send.y&&send.width>=32,"actions have inconsistent placement");
   check(find(drawer,"assistantInput").height<190,"long draft has unbounded height");
   composer.cursorPosition=composer.length;input.keyClick(Qt.Key_Return,Qt.ShiftModifier);
   check(AssistantService.messages.count===0&&AssistantService.draft===root.source+"\n","Shift+Enter submitted or lost source");
   input.keyClick(Qt.Key_Return);
  }else if(stage===2){
   if(AssistantService.generating||AssistantService.messages.count!==2)return;
   check(AssistantService.messages.get(0).body===root.source+"\n"&&!AssistantService.draft,"send modified Markdown source or retained draft");
   if(!find(drawer,"assistantSegment:0:0")||!find(drawer,"assistantSegment:1:0"))return;
   const rendered=root.rendered(drawer,0);
   check(rendered.includes("First bold line\nSecond italic line"),"Markdown or typed newlines not rendered: "+JSON.stringify(rendered));
   check(!rendered.includes("**bold**")&&!rendered.includes("*italic*")&&!rendered.includes("```")&&!rendered.includes("~~~"),"Markdown delimiters visible");
   check(rendered.includes('literal **code**'),"inline code was altered");
   check(rendered.includes("code span")&&rendered.includes("Unclosed `backtick\nkeeps a newline."),"inline code broke chat newlines");
   check(rendered.includes('print("hello")\n\nprint("goodbye")'),"fenced code changed: "+JSON.stringify({rendered,source:root.source}));
   check(rendered.includes("fenced\nlines")&&rendered.includes("quoted first\nquoted second"),"fences or quote breaks lost");
   check(rendered.includes("first item")&&rendered.includes("Left")&&rendered.includes("Image label"),"list/table/image labels missing");
   check(!prose(drawer,0).includes('![')&&!prose(drawer,0).includes('<img'),"inline media still enabled");
   check(root.rendered(drawer,1).includes("A compact answer.")&&!root.rendered(drawer,1).includes("**"),"assistant Markdown not rendered");
   AssistantService.messages.setProperty(1,"body","Streaming **bold**\nnext line\n\n```text\npartial");
  }else if(stage===3){
   const answer=root.rendered(drawer,1);
   check(answer.includes("Streaming bold\nnext line")&&answer.includes("partial"),"partial Markdown cannot render");
   AssistantService.messages.setProperty(1,"body",AssistantService.messages.get(1).body+"\nfinished\n```");
   AssistantService.draft="";check(AssistantService.editLast(),"cannot restore Markdown for editing");
   drawer.width=308;drawer.height=408;
  }else if(stage===4){
   check(AssistantService.draft===root.source+"\n"&&composer.text===root.source+"\n","edit lost raw Markdown");
   check(composer.width>drawer.width-32,"narrow editor is not full width");
   const folder=Quickshell.env("DISPLAY_PREVIEW_DIR");
   if(folder)drawer.grabToImage(result=>result.saveToFile(folder+"/assistant-composer.png"));
  }else if(stage===5){
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""".replace('MARKDOWN_SOURCE', json.dumps(source)),
            setup,
        )

    def test_files_thinking_previews_paste_and_last_message_edit(self):
        def setup(root):
            from test_assistant_attachments import png

            (root / 'drawers/assistant/backend.py').write_text(FAKE_BACKEND)
            (root / 'image.png').write_bytes(png())
            (root / 'notes.txt').write_text('Frozen reference text')
            (root / 'state').mkdir()
            (root / 'state/clipboard.json').write_text(
                json.dumps(dict(items=[], text='XYZ', error=''))
            )

        self.run_qml(
            """import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import Quickshell
import Quickshell.Io
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 id:root
 property int stage:0
 property int tries:0
 property var image:null
 FloatingWindow {implicitWidth:480;implicitHeight:760;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:728;active:true}
 }
 FileView {id:request;path:Quickshell.env("XDG_STATE_HOME")+"/request.json";blockLoading:true;printErrors:false}
 Process {id:mutate;command:["python3","-c","import pathlib,sys;pathlib.Path(sys.argv[1]).write_text('Changed original')",Quickshell.shellPath("notes.txt")]}
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>100)throw new Error("timeout "+stage+" "+AssistantService.error+" "+AssistantService.attachmentError);
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   AssistantService.chooseModel("code");AssistantService.attachUrls([Quickshell.shellPath("image.png"),Quickshell.shellPath("notes.txt")]);
  }else if(stage===1){
   if(AssistantService.preparing)return;
   check(AssistantService.attachments.length===2&&!AssistantService.canSend&&!!AssistantService.attachmentHint,"image capability was not enforced");
   image=AssistantService.attachments.find(item=>item.kind==="image");
   check(find(drawer,"assistantDraftAttachments").visible,"no attachment chips");
   drawer.modelPopup.open();check(drawer.modelPopup.rows.length===1&&drawer.modelPopup.rows[0].id==="local","non-vision models still offered for images");drawer.modelPopup.close();
   drawer.attachmentPreview.file=image;drawer.attachmentPreview.open();mutate.running=true;
  }else if(stage===2){
   if(mutate.running)return;
   check(drawer.attachmentPreview.visible&&find(drawer.attachmentPreview.contentItem,"assistantImagePreview").status===Image.Ready,"image preview missing");drawer.escapeHandler();check(!drawer.attachmentPreview.visible,"Escape did not close preview");
   drawer.attachmentDialog.currentFolder=Qt.resolvedUrl(".");drawer.attachmentDialog.open();
  }else if(stage===3){
   check(drawer.attachmentDialog.visible&&drawer.attachmentDialog.popupType===Popup.Item&&(drawer.attachmentDialog.options&FileDialog.DontUseNativeDialog)!==0,"file picker escaped shell layer");
   drawer.active=false;check(!drawer.attachmentDialog.visible&&AssistantService.attachments.length===2,"dismissal lost pending attachments or picker");drawer.active=true;
  }else if(stage===4){
   if(AssistantService.checking)return;
   AssistantService.chooseModel("local");AssistantService.chooseThinking("off");AssistantService.chooseStyle("precise");
   check(AssistantService.thinkingMode==="off","thinking choice missing");
   AssistantService.draft="Describe the files";check(AssistantService.send(),"multimodal send refused");
  }else if(stage===5){
   if(AssistantService.generating)return;
   check(AssistantService.messages.count===2&&AssistantService.attachments.length===0&&AssistantService.needsVision,"sent attachments or image context lost");
   request.reload();const sent=JSON.parse(request.text());
   check(sent.thinking==="off"&&sent.style==="precise"&&sent.messages[0].attachments.find(item=>item.kind==="text").text==="Frozen reference text","request options or frozen file content lost");
   check(AssistantService.messages.get(1).reasoning==="A short model thought.","thinking not retained separately");
   const folder=Quickshell.env("DISPLAY_PREVIEW_DIR");if(folder)drawer.grabToImage(result=>result.saveToFile(folder+"/assistant-attachments.png"));
  }else if(stage===6){
   AssistantService.chooseModel("code");AssistantService.draft="Follow up";check(!AssistantService.canSend,"model switch silently dropped images");
   AssistantService.draft="";check(AssistantService.editLast(),"last message cannot edit");
  }else if(stage===7){
   check(AssistantService.messages.count===0&&AssistantService.attachments.length===2,"editing failed to restore snapshots");
   AssistantService.removeAttachment(image.id);check(!AssistantService.needsVision&&AssistantService.canSend,"document unnecessarily requires vision");
   AssistantService.draft="ab";AssistantService.paste(1,1);
  }else if(stage===8){
   if(AssistantService.preparing)return;
   check(AssistantService.draft==="aXYZb"&&AssistantService.attachments.length===1,"clipboard text replaced draft or attachments: "+JSON.stringify({draft:AssistantService.draft,files:AssistantService.attachments.length,error:AssistantService.attachmentError}));
   AssistantService.chooseModel("code");check(AssistantService.attachments.length===1,"model switch lost draft attachments");
   drawer.width=308;drawer.height=408;drawer.optionsPopup.open();
  }else if(stage===9){
   check(find(drawer,"assistantAttach").width>20&&find(drawer,"assistantComposer").width>80,"narrow composer overflow");
   check(find(drawer.optionsPopup.contentItem,"assistantThinking").visible,"thinking control hidden by incomplete catalogue labels");
   drawer.active=false;check(!drawer.optionsPopup.visible,"dismissal retained options");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
            setup,
            isolate_bus=True,
        )

    def test_catalogue_download_cancel_retry_and_scoped_memory_release(self):
        def setup(root):
            (root / 'drawers/assistant/backend.py').write_text(FAKE_BACKEND)

        self.run_qml(
            """import QtQuick
import QtTest
import Quickshell
import Quickshell.Io
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {id:window;implicitWidth:480;implicitHeight:760;visible:true;color:Theme.background
  Loader {id:header;x:16;y:0;sourceComponent:drawer.headerActions}
  AssistantDrawer {id:drawer;x:16;y:40;width:448;height:704;active:true}
 }
 TestCase {id:input;name:"Catalogue download";when:false;parent:window.contentItem}
 FileView {id:fixture;path:Quickshell.env("XDG_STATE_HOME")+"/fixture.json";blockLoading:true;printErrors:false}
 Process {id:completeDownload
  command:["python3","-c","import pathlib,json,sys;p=pathlib.Path(sys.argv[1]);v=json.loads(p.read_text());v.update(new=True,downloads=[]);t=p.with_suffix('.complete');t.write_text(json.dumps(v));t.replace(p)",Quickshell.env("XDG_STATE_HOME")+"/fixture.json"]
  onExited:AssistantService.refresh()
 }
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 function action(){return find(drawer.modelPopup.contentItem,"assistantModelAction:new");}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>100)throw new Error("timeout "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   AssistantService.chooseModel("code");
   drawer.modelPopup.open();
  }else if(stage===1){
   check(!find(drawer.modelPopup.contentItem,"assistantModelFilter")&&drawer.modelPopup.rows.map(row=>row.id).join(",")==="code,local,new","picker did not merge and order downloaded models first");
  }else if(stage===2){
   if(AssistantService.checking||!action())return;
   check(action().visible&&action().enabled&&action().text==="Download model"&&action().iconName==="download","missing initial download button");
   check(!AssistantService.draft&&!AssistantService.canSend,"initial download test has a prompt");
   input.mouseClick(action());
  }else if(stage===3){
   if(AssistantService.checking)return;
   check(AssistantService.selectedModel==="new"&&AssistantService.downloading&&!AssistantService.modelAvailable,"download selection missing");
   check(drawer.modelPopup.visible&&!AssistantService.draft&&!AssistantService.messages.count,"download closed the picker or changed the chat");
   check(drawer.modelPopup.progress(AssistantService.selectedDownload)===0.25,"wrong byte progress");
   AssistantService.draft="keep this draft";
   drawer.active=false;
   check(AssistantService.downloading&&!drawer.modelPopup.visible,"closing drawer cancelled the router's download");
   drawer.active=true;
  }else if(stage===4){
   if(AssistantService.checking)return;
   check(AssistantService.downloading,"reconnect lost download");
   drawer.modelPopup.open();
  }else if(stage===5){
   if(!action())return;
   check(action().iconName==="x"&&action().text==="Cancel download","download cannot be cancelled");action().clicked();
  }else if(stage===6){
   if(AssistantService.checking)return;
   check(!AssistantService.downloading&&!AssistantService.selectedDownload&&!AssistantService.modelAvailable,"cancel not reflected");
   check(action().text==="Download model"&&action().iconName==="download","cancelled download cannot start again");
   fixture.reload();fixture.waitForJob();check(JSON.parse(fixture.text()).cancelled===1,"cancel was not sent");
   const folder=Quickshell.env("DISPLAY_PREVIEW_DIR");
   if(folder)drawer.modelPopup.contentItem.parent.grabToImage(result=>result.saveToFile(folder+"/assistant-models.png"));
   action().clicked();
  }else if(stage===7){
   if(AssistantService.checking)return;
   check(AssistantService.downloading,"download did not start again");
   completeDownload.running=true;
  }else if(stage===8){
   if(completeDownload.running||AssistantService.checking||!AssistantService.modelAvailable)return;
   check(!AssistantService.downloading&&!action().visible,"finished download still offers a download");
   check(AssistantService.draft==="keep this draft","download lost draft");
   fixture.reload();fixture.waitForJob();check(JSON.parse(fixture.text()).manualDownloads===2,"download requests were not sent once each");
  }else if(stage===9){
   const model=find(drawer.modelPopup.contentItem,"assistantModelRow:new");if(!model)return;
   model.clicked();
   check(!drawer.modelPopup.visible&&AssistantService.selectedModel==="new","installed selection failed");
   AssistantService.chooseModel("local");
   check(AssistantService.canRelease,"loaded idle model cannot release memory");
   find(header.item,"assistantNew").clicked();
   check(!AssistantService.draft&&!!AssistantService.selectedLoaded,"new chat did not clear the draft while keeping the model loaded");
   AssistantService.draft="keep after unload";
   const release=find(header.item,"assistantRelease");
   check(release.enabled,"header memory release is unavailable");
   release.clicked();
  }else if(stage===10){
   if(AssistantService.checking)return;
   check(!AssistantService.selectedLoaded&&!AssistantService.canRelease,"release did not follow the router's state");
   check(AssistantService.draft==="keep after unload","memory release discarded the draft");
   AssistantService.loaded=[{id:"local",state:"loading",busy:false,pinned:false}];
   check(!AssistantService.canRelease&&!find(header.item,"assistantRelease").enabled,"a loading model can be released");
   AssistantService.loaded=[{id:"local",state:"sleeping",busy:false,pinned:false}];
   check(AssistantService.canRelease,"a sleeping model cannot be released");
   drawer.width=308;drawer.height=408;drawer.modelPopup.open();
  }else if(stage===11){
   check(drawer.modelPopup.width<=drawer.width,"picker exceeds narrow drawer");
   drawer.active=false;
   check(!drawer.modelPopup.visible,"dismissal retained picker");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
            setup,
        )

    def test_chat_survives_page_and_cancels_retry_preferences_and_server_controls(self):
        def setup(root):
            (root / 'drawers/assistant/backend.py').write_text(FAKE_BACKEND)

        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 id:root
 property int stage:0
 property int tries:0
 FloatingWindow {id:window;implicitWidth:480;implicitHeight:720;visible:true;color:Theme.background
  Loader {id:page;x:16;y:16;width:448;height:688;sourceComponent:AssistantDrawer{active:true}}
  Loader {id:header;x:16;y:0;sourceComponent:page.item?.headerActions??null}
 }
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>90)throw new Error("timeout stage "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.checked||AssistantService.checking)return;
   check(AssistantService.online&&AssistantService.models.length===3,"existing server status missing");
   check(find(header.item,"assistantServer").text==="Stop llama.cpp"&&find(header.item,"assistantServer").enabled,"header service control missing");
   check(!find(header.item,"assistantOpenApp"),"the header still opens another app");
   check(!find(page.item.optionsPopup.contentItem,"assistantBackend"),"options still offer an inference backend");
   check(!find(page.item.optionsPopup.contentItem,"assistantServer"),"options duplicates service control");
   check(!find(page.item,"assistantStart")&&!find(page.item,"assistantManageModels"),"duplicate empty-state actions");
   check(AssistantService.selectedModel==="local","loaded model not selected");
   AssistantService.chooseModel("code");AssistantService.chooseLength("balanced");
   check(AssistantService.selectedModel==="code","model selection was not remembered");
   AssistantService.draft="wait";check(AssistantService.send(),"send refused");
  }else if(stage===1){
   if(!AssistantService.messages.get(1).body)return;
   check(AssistantService.generating,"not streaming");
   page.active=false;
   check(AssistantService.generating&&!AssistantService.observed,"page destruction stopped generation");
   page.active=true;
  }else if(stage===2){
   check(AssistantService.messages.count===2&&AssistantService.generating,"reopen lost chat");
   check(find(page.item,"assistantSend").text==="Stop reply","no stop control");
   AssistantService.cancel();
  }else if(stage===3){
   if(AssistantService.generating)return;
   check(AssistantService.messages.get(1).state==="stopped"&&!!AssistantService.messages.get(1).body,"cancel lost partial answer");
   AssistantService.messages.setProperty(0,"body","hello");AssistantService.retry();
  }else if(stage===4){
   if(AssistantService.generating)return;
   check(!AssistantService.error&&AssistantService.messages.count===2&&AssistantService.messages.get(1).state==="done","retry failed "+AssistantService.error);
   const answerParts=[];
   for(let i=0;;i++){const part=find(page.item,"assistantSegment:1:"+i);if(!part)break;if(part.entry.kind==="text")answerParts.push(part.item.segmentText);}
   check(answerParts.some(text=>text.includes("answer")),"answer not rendered");
   const folder=Quickshell.env("DISPLAY_PREVIEW_DIR");
   if(folder)page.item.grabToImage(result=>result.saveToFile(folder+"/assistant-chat.png"));
   find(page.item,"assistantOptions").clicked();
  }else if(stage===5){
   check(page.item.optionsPopup.visible,"options missing");
   page.item.active=false;
   check(!page.item.optionsPopup.visible,"dismissal retained options");
   AssistantService.newChat();
   find(header.item,"assistantServer").clicked();
  }else if(stage===6){
   if(AssistantService.checking)return;
   check(!AssistantService.online&&find(page.item,"assistantComposer").enabled,"stopping disabled draft entry");
   check(find(header.item,"assistantServer").text==="Start llama.cpp","stopped server offers no start");
   const folder=Quickshell.env("DISPLAY_PREVIEW_DIR");
   if(folder)page.item.grabToImage(result=>result.saveToFile(folder+"/assistant-offline.png"));
   AssistantService.draft="hello";check(AssistantService.send(),"send did not reconnect");AssistantService.draft="next prompt";
  }else if(stage===7){
   if(AssistantService.checking||AssistantService.generating)return;
   check(AssistantService.online&&AssistantService.messages.count===2,"send did not reconnect and answer");
   check(AssistantService.messages.get(0).body==="hello"&&AssistantService.draft==="next prompt","startup lost the frozen prompt or new draft");
   page.item.active=true;
   page.width=308;page.height=408;
  }else if(stage===8){
   check(find(page.item,"assistantModel").width>50&&find(page.item,"assistantComposer").height>20,"narrow drawer overflow");
   const folder=Quickshell.env("DISPLAY_PREVIEW_DIR");
   if(folder)page.item.grabToImage(result=>result.saveToFile(folder+"/assistant-narrow.png"));
  }else if(stage===9){
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
            setup,
        )


HARNESS = """
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 function say(speaker,body){AssistantService.messages.append({speaker,body,modelName:"local",state:"done",filesJson:"[]",hasImages:false,reasoning:"",reasoningBlocksJson:"[]",toolContextJson:"[]",toolActivitiesJson:"[]"});}
 function rendered(page,message){const out=[];for(let i=0;;i++){const part=find(page,"assistantSegment:"+message+":"+i);if(!part)break;if(!["text","code"].includes(part.entry.kind))continue;const item=part.item;out.push(item.code?item.segmentText:item.getText(0,item.length).replace(/[\\u2028\\u2029]/g,"\\n"));}return out.join("\\n");}
"""

# Everything a reply could use to make Qt's Markdown renderer load a URL. @U@ is
# the loopback canary; each case is rendered on its own.
REMOTE_CONTENT = {
    'image': '![a](@U@image.png)',
    'doubled': '!![a](@U@doubled.png)',
    'tripled': '!!![a](@U@tripled.png)',
    'reference': '![a][r]\n\n[r]: @U@reference.png',
    'collapsed': '![r][]\n\n[r]: @U@collapsed.png',
    'shortcut': '![r]\n\n[r]: @U@shortcut.png',
    'linked': '[![a](@U@linked.png)](https://example.invalid)',
    'tag': '<img src="@U@tag.png">',
    'table': '<table background="@U@table.png"><tr><td>x</td></tr></table>',
    'cell': '<table><tr><td background="@U@cell.png">x</td></tr></table>',
    'block': '<div style="background-image:url(@U@block.png)">x</div>',
    'inline': 'text <span style="background-image:url(@U@inline.png)">x</span>',
    'body': '<body background="@U@body.png">x</body>',
    'upper': '<TABLE BACKGROUND="@U@upper.png"><TR><TD>x</TD></TR></TABLE>',
    'closing': '</p><body background="@U@closing.png">',
    'comment': '<!-- x -->\n<table background="@U@comment.png"><tr><td>x</td></tr></table>',
    'wrapped': '<body\r\nbackground="@U@wrapped.png">x</body>',
    'span in block': '<div>\n`<table background="@U@spanblock.png"><tr><td>x</td></tr></table>`\n</div>',
    'span after break': '<br>\n`<table background="@U@spanbreak.png"><tr><td>x</td></tr></table>`',
    'span across blocks': '`a\n\n<table background="@U@spanblocks.png"><tr><td>x</td></tr></table>\n\n`',
    'escaped span': '\\`<span style="background-image:url(@U@escaped.png)">x</span>`',
    'between spans': '`a` <span style="background-image:url(@U@between.png)">x</span> `b`',
    'quoted fence': '> ```\n<table background="@U@quoted.png"><tr><td>x</td></tr></table>\n> ```',
    'nested fence': '- item\n\n      ```\n      x\n<table background="@U@nested.png"><tr><td>x</td></tr></table>',
    'indented': 'text\n\n    code\n\n<table background="@U@indented.png"><tr><td>x</td></tr></table>',
    'table row': '| a | b |\n|---|---|\n| `x | <b style="background-image:url(@U@row.png)">y</b> ` | z |',
}


@unittest.skipUnless(support.QS, 'Quickshell is required')
class AssistantPresentationTests(unittest.TestCase):
    def run_qml(self, body, setup=None, **options):
        def prepare(root):
            (root / 'drawers/assistant/backend.py').write_text(FAKE_BACKEND)
            if setup:
                setup(root)

        return support.run_qml(
            self,
            body.replace('HARNESS', HARNESS),
            prepare,
            **{'isolate_bus': True, **options},
        )

    def test_thinking_and_inspection_use_compact_clickable_activity_rows(self):
        self.run_qml(
            """import QtQuick
import QtTest
import Quickshell
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 property var firstThinking:null
 FloatingWindow {id:window;implicitWidth:480;implicitHeight:600;visible:true;color:Theme.background
  Item {id:preview;anchors.fill:parent
   Rectangle {anchors.fill:parent;color:Theme.background}
   AssistantDrawer {id:drawer;x:16;y:16;width:448;height:568;active:true}
  }
 }
 TestCase {id:input;when:false;parent:window.contentItem}
HARNESS
 function tool(state){return {id:"machine",name:"inspect_system",arguments:{query:"failed_services"},state,summary:"Inspected services.",result:state==="completed"?{stdout:"No failed services.",exit_code:0}:{}};}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>80)throw new Error("timeout stage "+stage+" "+AssistantService.error);
  const thinking=find(drawer,"assistantReasoning:1:0");
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   say("user","Inspect services");say("assistant","");
   AssistantService.messages.setProperty(1,"state","streaming");
   AssistantService.receive(JSON.stringify({type:"delta",reasoning:"First inspection thought.",thinking:true}));
  }else if(stage===1){
   if(!thinking)return;
   firstThinking=thinking;
   const spinner=find(thinking,"assistantReasoning:1:0Spinner"),chevron=find(thinking,"assistantReasoning:1:0Chevron");
   check(spinner.visible&&spinner.running&&!chevron.visible,"thinking indicator missing");
   check(spinner.mapToItem(thinking,0,0).x<thinking.width/2,"spinner was pushed to the far right");
   check(!find(drawer,"assistantProgress:1").visible,"thinking has a duplicate status row");
   // Click blank row space clear of the conversation scrollbar overlay.
   input.mouseClick(thinking,thinking.width-24,thinking.height/2);input.wait(20);
   check(thinking.expanded,"thinking row is not fully clickable");
   drawer.active=false;check(!spinner.running,"dismissed thinking still animates");drawer.active=true;
   AssistantService.receive(JSON.stringify({type:"tool",activity:tool("running")}));
  }else if(stage===2){
   const card=find(drawer,"assistantToolActivity:machine");if(!card)return;
   check(card.title==="Inspect system · failed services","inspection label failed: "+card.title);
   const row=find(card,"assistantToolDetails:machine");
   check(find(row,"assistantToolDetails:machineSpinner").visible,"tool has no inline spinner");
   input.mouseClick(row,row.width-24,row.height/2);input.wait(20);
   check(card.showDetails,"tool row is not fully clickable");
   AssistantService.receive(JSON.stringify({type:"tool",activity:tool("completed")}));
  }else if(stage===3){
   const card=find(drawer,"assistantToolActivity:machine"),row=find(card,"assistantToolDetails:machine");
   check(card.showDetails&&card.resultText.includes("No failed services"),"completion lost details or output");
   check(!find(row,"assistantToolDetails:machineSpinner").visible&&find(row,"assistantToolDetails:machineChevron").visible,"completed tool did not become a disclosure");
   check(find(thinking,"assistantReasoning:1:0Chevron").visible,"completed thinking did not become a disclosure");
   row.clicked();
   AssistantService.receive(JSON.stringify({type:"delta",reasoning:"Second inspection thought.",thinking:true}));
  }else if(stage===4){
   const second=find(drawer,"assistantReasoning:1:1");if(!second)return;
   const card=find(drawer,"assistantToolActivity:machine");
   check(thinking===firstThinking&&thinking.expanded,"later thinking recreated or collapsed the earlier phase");
   check(!find(thinking,"assistantReasoning:1:0Spinner").visible,"earlier thinking restarted");
   check(find(second,"assistantReasoning:1:1Spinner").visible,"new thinking phase has no progress indicator");
   check(second.mapToItem(drawer,0,0).y>card.mapToItem(drawer,0,0).y+card.height,"new thinking phase appeared above its tool");
   second.clicked();
   check(find(drawer,"assistantReasoningText:1:0").text==="First inspection thought.","earlier thought changed");
   check(find(drawer,"assistantReasoningText:1:1").text==="Second inspection thought.","new phase contains earlier thinking");
   AssistantService.receive(JSON.stringify({type:"delta",reasoning:" Continued.",thinking:true}));
   AssistantService.receive(JSON.stringify({type:"delta",text:"No failed services were found.",thinking:false}));
   AssistantService.receive(JSON.stringify({type:"done",limited:false}));
  }else if(stage===5){
   check(!AssistantService.error,"successful tool reply reported an error");
   check(!find(thinking,"assistantReasoning:1:0Spinner").running,"finished thinking still animates");
   const second=find(drawer,"assistantReasoning:1:1");
   check(!find(second,"assistantReasoning:1:1Spinner").running,"last thinking phase still animates");
   check(find(drawer,"assistantReasoningText:1:1").text==="Second inspection thought. Continued.","streaming did not append to the current phase");
   const blocks=JSON.parse(AssistantService.messages.get(1).reasoningBlocksJson);
   check(blocks.length===2&&blocks.every(block=>block.state==="completed"),"thinking phase lifecycle was lost");
   const folder=Quickshell.env("DISPLAY_PREVIEW_DIR");
   if(folder){preview.grabToImage(result=>{result.saveToFile(folder+"/assistant-thinking-timeline.png");console.log("DISPLAY_PASS");Qt.quit();});return;}
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}"""
        )

    def test_thinking_timeline_preserves_text_and_tools_at_shared_offsets(self):
        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {implicitWidth:480;implicitHeight:600;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:568;active:true}
 }
HARNESS
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>80)throw new Error("timeout stage "+stage);
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   say("user","Investigate");say("assistant","");
   AssistantService.messages.setProperty(1,"state","streaming");
   AssistantService.receive(JSON.stringify({type:"delta",reasoning:"Before inspection.",text:"A preface.\\n",thinking:true}));
   AssistantService.receive(JSON.stringify({type:"tool",activity:{id:"machine",name:"inspect_system",arguments:{query:"machine"},state:"completed",summary:"Inspected.",result:{stdout:"Linux 7.2",exit_code:0}}}));
   AssistantService.receive(JSON.stringify({type:"delta",reasoning:"After inspection.",text:"The final answer.",thinking:true}));
   AssistantService.receive(JSON.stringify({type:"done",limited:false}));
  }else{
   const first=find(drawer,"assistantReasoning:1:0"),second=find(drawer,"assistantReasoning:1:1");
   const preface=find(drawer,"assistantSegment:1:1"),tool=find(drawer,"assistantToolActivity:machine"),answer=find(drawer,"assistantSegment:1:4");
   if(!first||!second||!preface?.item||!answer?.item||!tool)return;
   const positions=[first,preface,tool,second,answer].map(item=>item.mapToItem(drawer,0,0).y);
   check(positions.every((position,index)=>index===0||position>positions[index-1]),"thinking/text/tool order is wrong: "+positions);
   check(preface.item.segmentText.includes("A preface.")&&answer.item.segmentText.includes("The final answer."),"text segments were lost");
   first.clicked();second.clicked();
   check(find(drawer,"assistantReasoningText:1:0").text==="Before inspection.","first thinking text is wrong");
   check(find(drawer,"assistantReasoningText:1:1").text==="After inspection.","second thinking text is wrong");
   check(!AssistantService.thinking&&!find(second,"assistantReasoning:1:1Spinner").running,"mixed reasoning/text delta left thinking active");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}"""
        )

    def test_open_thinking_phase_finishes_on_cancellation_or_disconnect(self):
        def setup(root):
            prefix = AGENT_FAKE_BACKEND.split(
                "print(json.dumps(dict(type='delta',text='I will check that command.'"
            )[0]
            (root / 'drawers/assistant/backend.py').write_text(
                prefix
                + """import time
print(json.dumps(dict(type='delta',reasoning='Thought held open.',thinking=True)),flush=True)
if value['messages'][-1]['content']=='cancel':time.sleep(10)
"""
            )

        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {implicitWidth:480;implicitHeight:600;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:568;active:true}
 }
HARNESS
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>80)throw new Error("timeout stage "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   AssistantService.draft="cancel";check(AssistantService.send(),"send failed");
  }else if(stage===1){
   if(!AssistantService.messages.get(1).reasoning)return;
   AssistantService.cancel();
  }else if(stage===2){
   if(AssistantService.generating)return;
   const row=AssistantService.messages.get(1),blocks=JSON.parse(row.reasoningBlocksJson);
   check(row.state==="stopped"&&blocks.length===1&&blocks[0].state==="cancelled","cancellation left thinking open");
   check(row.reasoning==="Thought held open."&&!find(drawer,"assistantReasoning:1:0Spinner").running,"cancellation lost thinking or kept it animated");
   AssistantService.newChat();AssistantService.draft="disconnect";check(AssistantService.send(),"second send failed");
  }else if(stage===3){
   if(AssistantService.generating)return;
   const row=AssistantService.messages.get(1),blocks=JSON.parse(row.reasoningBlocksJson);
   check(row.state==="error"&&blocks.length===1&&blocks[0].state==="failed","disconnect left thinking open");
   check(row.reasoning==="Thought held open."&&!AssistantService.thinking,"disconnect discarded thinking");
   check(!find(drawer,"assistantReasoning:1:0Spinner").running,"disconnected thinking still animates");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
            setup,
        )

    def test_empty_final_tool_reply_is_reported_even_with_a_preface(self):
        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 FloatingWindow {implicitWidth:480;implicitHeight:600;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:568;active:true}
 }
HARNESS
 Timer {interval:200;repeat:true;running:true;onTriggered:{try{
  if(!AssistantService.online||AssistantService.checking)return;
  say("user","What kernel?");say("assistant","I will check.");
  AssistantService.applyToolActivity({id:"machine",name:"inspect_system",arguments:{query:"machine"},state:"completed",summary:"Inspected machine.",result:{stdout:"Linux 7.2",exit_code:0}});
  AssistantService.receive(JSON.stringify({type:"done",limited:false,empty_answer:true}));
  check(AssistantService.messages.get(1).state==="error","preface disguised a missing final answer");
  check(AssistantService.error.includes("after tool calls"),"missing answer blamed thinking without evidence");
  check(AssistantService.messages.get(1).toolActivitiesJson.includes("Linux 7.2"),"missing answer discarded the tool result");
  console.log("DISPLAY_PASS");Qt.quit();
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
}"""
        )

    def test_account_photo_refresh_fallback_and_presentation_only(self):
        def setup(root):
            photo = (root / 'icons/user-round.svg').as_uri()
            (root / 'profile.json').write_text(json.dumps({'avatar': photo + '?v=1'}))
            (root / 'broken-photo.png').write_text('not an image')
            (root / 'drawers/spaces/profile.py').write_text(
                'from pathlib import Path\nprint(Path('
                + repr(str(root / 'profile.json'))
                + ').read_text())\n'
            )

        self.run_qml(
            """import QtQuick
import Quickshell
import Quickshell.Io
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {implicitWidth:480;implicitHeight:600;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:568;active:true}
 }
 FileView {id:profile;path:Quickshell.shellPath("profile.json");blockLoading:true}
 FileView {id:request;path:Quickshell.env("XDG_STATE_HOME")+"/request.json";blockLoading:true;printErrors:false}
HARNESS
 function updatePhoto(source){
  profile.setText(JSON.stringify({avatar:source}));profile.waitForJob();
  drawer.active=false;drawer.active=true;
 }
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>80)throw new Error("timeout stage "+stage+" "+AssistantService.error);
  const avatar=find(drawer,"assistantAvatar:0");
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   say("user","Hello");say("assistant","Hi");
  }else if(stage===1){
   if(!avatar||avatar.status!==Image.Ready)return;
   check(String(avatar.source).endsWith("?v=1"),"account photo was not loaded");
   check(!find(drawer,"assistantAvatarFallback:0").visible,"photo retained generic user icon");
   check(!String(find(drawer,"assistantAvatar:1").source)&&find(drawer,"assistantAvatarFallback:1").name==="bot","assistant used the account photo");
   updatePhoto("");
  }else if(stage===2){
   if(String(avatar.source))return;
   check(find(drawer,"assistantAvatarFallback:0").visible,"missing photo has no generic fallback");
   updatePhoto(Qt.resolvedUrl("broken-photo.png"));
  }else if(stage===3){
   if(avatar.status!==Image.Error)return;
   check(find(drawer,"assistantAvatarFallback:0").visible,"invalid photo has no generic fallback");
   check(!AssistantService.error,"invalid photo broke chat");
   updatePhoto(Qt.resolvedUrl("icons/user-round.svg")+"?v=2");
  }else if(stage===4){
   if(avatar.status!==Image.Ready||!String(avatar.source).endsWith("?v=2"))return;
   check(!find(drawer,"assistantAvatarFallback:0").visible,"changed photo retained fallback");
   AssistantService.draft="hello";check(AssistantService.send(),"chat with an account photo failed");
  }else if(stage===5){
   if(AssistantService.generating)return;
   request.reload();request.waitForJob();
   const payload=JSON.parse(request.text());
   check(!JSON.stringify(payload).includes(drawer.accountAvatar),"account photo entered model context");
   check(payload.messages.every(row=>!(row.attachments||[]).length),"account photo became an attachment");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
            setup,
        )

    def test_replies_cannot_make_the_renderer_fetch_anything(self):
        def respond(handler):
            reply(handler, b'', 404)

        with loopback(respond) as (url, seen):
            cases = {
                name: text.replace('@U@', url + '/')
                for name, text in REMOTE_CONTENT.items()
            }
            self.run_qml(
                """import QtQuick
import QtQuick.Controls
import Quickshell
import "ui"
import "drawers"
import "drawers/assistant"
import "drawers/assistant/Markdown.js" as Markdown
ShellRoot {
 property int stage:0
 property int tries:0
 readonly property var cases:(CASES)
 FloatingWindow {implicitWidth:900;implicitHeight:760;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:728;active:true}
  Column {x:480;width:400
   // The harness must notice a fetch, or an empty log proves nothing.
   TextArea {width:400;readOnly:true;textFormat:TextEdit.MarkdownText;text:"![control](CONTROL)"}
   Repeater {model:Object.keys(cases)
    delegate:Column {id:sample;required property string modelData
     Repeater {model:Markdown.segments(cases[sample.modelData])
      delegate:TextArea {required property var modelData;width:400;readOnly:true
       textFormat:modelData.kind==="code"?TextEdit.PlainText:TextEdit.MarkdownText;text:modelData.text}
     }
    }
   }
  }
 }
HARNESS
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>80)throw new Error("timeout "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   say("user",[cases.image,cases.table,cases.doubled].join("\\n\\n"));
   say("assistant",[cases.inline,cases.reference,cases.body].join("\\n\\n"));
  }else if(stage===1){
   if(!find(drawer,"assistantSegment:1:0"))return;
   check(rendered(drawer,0).includes("<table")&&rendered(drawer,1).includes("<span"),"raw HTML is not shown as text");
  }else if(stage===16){
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""".replace('CASES', json.dumps(cases)).replace('CONTROL', url + '/control.png')
            )
        self.assertEqual(sorted({path for path, _ in seen}), ['/control.png'])

    def test_code_is_exact_and_streaming_keeps_earlier_segments(self):
        body = (
            'Use `vec![1]` and `<div>` inline, or <https://example.invalid/docs>.\n\n'
            '1. First\n    - nested item\n2. Second<br>line\n\n'
            '   ```rust\n   let v = vec![1, 2];\n     <img src="x.png"> '
            + 'wide ' * 60
            + '\n   ```\n\nAfter'
        )
        code = 'let v = vec![1, 2];\n  <img src="x.png"> ' + 'wide ' * 60
        self.run_qml(
            """import QtQuick
import QtQuick.Controls
import QtTest
import Quickshell
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 id:root
 property int stage:0
 property int tries:0
 property var first:null
 property real position:0
 readonly property string body:BODY
 readonly property string code:CODE
 FloatingWindow {id:window;implicitWidth:480;implicitHeight:500;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:468;active:true}
  TextEdit {id:sink;visible:false;textFormat:TextEdit.PlainText}
 }
 TestCase {id:input;name:"Assistant reply";when:false;parent:window.contentItem}
HARNESS
 function part(index){return find(drawer,"assistantSegment:1:"+index);}
 function pasted(){sink.clear();sink.paste();return sink.text;}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>80)throw new Error("timeout "+stage+" "+AssistantService.error);
  const view=find(drawer,"assistantConversation");
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   say("user","Question\\n\\n".repeat(12));say("assistant",root.body);
  }else if(stage===1){
   if(!part(2)||!part(2).item||!view.atYEnd)return;
   check(!part(0).item.code&&part(1).item.code&&!part(2).item.code&&!part(3),"reply is not prose, code, prose");
   check(part(1).item.segmentText===root.code,"fenced code is not shown exactly: "+JSON.stringify(part(1).item.segmentText));
   const prose=rendered(drawer,1);
   check(prose.includes("vec![1]")&&prose.includes("<div>"),"inline code was altered: "+JSON.stringify(prose));
   check(prose.includes("nested item")&&prose.includes("Second line")&&prose.includes("https://example.invalid/docs"),"list, break or link lost: "+JSON.stringify(prose));
   const box=part(1).item;
   check(box.view.contentWidth>box.view.width&&box.width<=view.width&&box.mapToItem(drawer,box.width,0).x<=drawer.width,"long code line widens the page instead of scrolling");
   root.first=part(0).item;root.first.select(4,9);
   AssistantService.messages.setProperty(1,"body",root.body+" the reply\\n\\nand more");
  }else if(stage===2){
   check(part(0).item===root.first&&root.first.selectedText==="vec![","streaming rebuilt earlier text and dropped its selection");
   check(!part(3)&&rendered(drawer,1).includes("After the reply\\nand more"),"streamed text is missing");
   find(drawer,"assistantCopy:1").clicked();
   check(pasted()===AssistantService.messages.get(1).body,"Copy message is not the original Markdown: "+JSON.stringify(pasted()));
   find(part(1).item,"assistantCodeCopy").clicked();
   check(pasted()===root.code,"Copy code is not the exact block");
   input.mouseWheel(part(1).item,20,20,-120,0);
  }else if(stage===3){
   check(part(1).item.view.contentX>0,"a long code line cannot be scrolled sideways");
   root.position=view.contentY;
   input.mouseWheel(part(1).item,20,20,0,120);
  }else if(stage===4){
   check(view.contentY<root.position,"a code block swallows vertical scrolling");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""".replace('BODY', json.dumps(body)).replace('CODE', json.dumps(code))
        )

    def test_growing_reply_follows_the_tail_until_the_reader_scrolls_away(self):
        self.run_qml(
            """import QtQuick
import QtTest
import Quickshell
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 property real position:0
 FloatingWindow {id:window;implicitWidth:480;implicitHeight:500;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:468;active:true}
 }
 TestCase {id:input;name:"Assistant scroll";when:false;parent:window.contentItem}
HARNESS
 function grow(){const row=AssistantService.messages.get(1);AssistantService.messages.setProperty(1,"body",row.body+"More prose for the reply.\\n\\n```sh\\necho step\\n```\\n\\n");}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>80)throw new Error("timeout "+stage+" "+AssistantService.error);
  const view=find(drawer,"assistantConversation"),latest=find(drawer,"assistantLatest");
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   say("user","Question");say("assistant","Start\\n\\n");
  }else if(stage<8){
   check(view.atYEnd&&!latest.visible,"growing reply left the tail at step "+stage);
   grow();
  }else if(stage===8){
   check(view.atYEnd&&view.contentHeight>view.height,"reply did not outgrow the view while following");
   input.mouseWheel(view,40,40,0,240);
  }else if(stage===9){
   check(!view.atYEnd&&latest.visible,"scrolling up did not leave the tail");
   position=view.contentY;grow();
  }else if(stage===10){
   check(view.contentY===position&&latest.visible,"new text pulled the reader back to the tail");
   latest.clicked();
  }else if(stage===11){
   check(view.atYEnd&&!latest.visible,"Latest reply did not return to the tail");
   grow();
  }else if(stage===12){
   check(view.atYEnd,"following did not resume");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}"""
        )

    def test_status_returns_after_hiding_and_starters_keep_the_composer_bound(self):
        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {implicitWidth:480;implicitHeight:760;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:728;active:true}
 }
HARNESS
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>80)throw new Error("timeout "+stage+" "+AssistantService.error);
  const status=find(drawer,"assistantStatus"),composer=find(drawer,"assistantComposer");
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   check(!status.visible&&!status.text,"a ready model still shows a status line");
   const starters=find(drawer,"assistantStarters"),input=find(drawer,"assistantInput");
   check(starters.visible&&starters.mapToItem(drawer,0,0).x>=0&&starters.mapToItem(drawer,starters.width,0).x<=drawer.width,"prompt starters overflow the drawer");
   check(starters.mapToItem(drawer,0,starters.height).y<=input.mapToItem(drawer,0,0).y,"empty state overlaps the composer");
   find(drawer,"assistantStarter:Explain a topic").clicked();
   check(composer.text==="Explain this topic: "&&AssistantService.draft===composer.text&&composer.cursorPosition===composer.length&&composer.activeFocus,"starter did not fill the draft");
   composer.insert(composer.length,"QML");
   check(AssistantService.draft==="Explain this topic: QML"&&AssistantService.send(),"typing after a starter is not the draft");
  }else if(stage===1){
   if(AssistantService.generating)return;
   check(AssistantService.messages.count===2&&composer.text===""&&AssistantService.draft==="","a starter detached the composer from the draft: "+JSON.stringify(composer.text));
   AssistantService.setServer(false);
  }else if(stage===2){
   if(AssistantService.checking||AssistantService.online)return;
   check(status.visible&&status.text.includes("stopped"),"status line never returns once hidden");
   drawer.width=300;drawer.height=400;
  }else if(stage===3){
   AssistantService.newChat();AssistantService.attachmentError="A long attachment problem that wraps over several lines in a narrow drawer.";
  }else if(stage===4){
   check(!find(drawer,"assistantStarters").visible,"starters that cannot fit are still shown");
   const empty=find(drawer,"assistantEmpty");
   check(empty.visible&&empty.height<=empty.parent.height,"empty state overflows a short drawer: "+empty.height+" > "+empty.parent.height);
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}"""
        )

    def test_runaway_reply_is_cut_at_the_context_limit(self):
        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {implicitWidth:480;implicitHeight:760;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:728;active:false}
 }
HARNESS
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>80)throw new Error("timeout "+stage+" "+AssistantService.error);
  if(stage===0){
   AssistantService.refresh();
  }else if(stage===1){
   if(!AssistantService.online||AssistantService.checking)return;
   AssistantService.draft="flood";check(AssistantService.send(),"send refused");
  }else if(stage===2){
   if(AssistantService.generating)return;
   const row=AssistantService.messages.get(1);
   check(row.state==="limited"&&row.body.length===AssistantService.maximumReply&&!AssistantService.error&&!AssistantService.cancelling,"runaway reply was not cut: "+row.state+" "+row.body.length+" "+AssistantService.error);
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}"""
        )

    def test_reply_finishing_after_dismissal_notifies_once(self):
        def setup(root):
            (root / 'bin').mkdir()
            tool = root / 'bin/notify-send'
            tool.write_text(
                '#!/bin/sh\nprintf \'%s|\' "$@" >> "$XDG_STATE_HOME/notifications.log"\n'
                'echo >> "$XDG_STATE_HOME/notifications.log"\n'
            )
            tool.chmod(0o755)
            (root / 'state').mkdir()
            (root / 'state/notifications.log').write_text('')
            os.environ['PATH'] = f'{root / "bin"}{os.pathsep}{os.environ["PATH"]}'

        with patch.dict(os.environ):
            self.run_qml(
                """import QtQuick
import Quickshell
import Quickshell.Io
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {implicitWidth:480;implicitHeight:760;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:728;active:true}
 }
 FileView {id:notes;path:Quickshell.env("XDG_STATE_HOME")+"/notifications.log";blockLoading:true;printErrors:false}
HARNESS
 function sent(){notes.reload();notes.waitForJob();return notes.text().trim().split("\\n").filter(Boolean);}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>80)throw new Error("timeout "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   AssistantService.draft="hello";check(AssistantService.send(),"send refused");
  }else if(stage===1){
   if(AssistantService.generating)return;
   AssistantService.draft="pause";check(AssistantService.send(),"second send refused");drawer.active=false;
  }else if(stage===2){
   if(AssistantService.generating||!sent().length)return;
   AssistantService.draft="pause";check(AssistantService.send(),"third send refused");
  }else if(stage===3){
   if(!AssistantService.messages.get(5).body)return;
   AssistantService.cancel();
  }else if(stage===4){
   if(AssistantService.generating)return;
  }else if(stage===6){
   const log=sent();
   check(log.length===1&&log[0].includes("|Assistant|local finished replying.|")&&log[0].includes("--app-name=Assistant"),"expected one notification for the unobserved reply only: "+JSON.stringify(log));
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
                setup,
            )

    def test_failed_model_download_can_be_retried_from_the_picker(self):
        def setup(root):
            (root / 'state').mkdir()
            (root / 'state/fixture.json').write_text(
                json.dumps(
                    dict(
                        online=True,
                        loaded=True,
                        new=False,
                        downloads=[
                            dict(
                                model_name='new',
                                repository='fixture/new-GGUF:Q4_K_M',
                                running=False,
                                status='error',
                                error='The download did not finish.',
                            )
                        ],
                    )
                )
            )

        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {implicitWidth:480;implicitHeight:760;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:728;active:true}
 }
HARNESS
 function action(){return find(drawer.modelPopup.contentItem,"assistantModelAction:new");}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>80)throw new Error("timeout "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   drawer.modelPopup.open();
  }else if(stage===1){
   if(!action()||AssistantService.checking)return;
   check(action().visible&&action().enabled&&action().text==="Retry download"&&action().iconName==="download","a failed download offers no retry");
   const tip=find(drawer.modelPopup.contentItem,"assistantModelRow:new").data.find(item=>item.objectName==="assistantModelToolTip:new");
   check(tip.text.includes("The download did not finish."),"the failure is not explained: "+tip.text);
   action().clicked();
  }else if(stage===2){
   if(AssistantService.checking)return;
   check(!AssistantService.error&&AssistantService.downloading&&AssistantService.selectedDownload.running,"retry did not restart the download: "+AssistantService.error);
   check(action().text==="Cancel download"&&action().iconName==="x","a restarted download cannot be cancelled");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
            setup,
        )

    def test_server_that_never_answers_keeps_the_draft_and_says_so(self):
        def setup(root):
            (root / 'state').mkdir()
            (root / 'state/fixture.json').write_text(
                json.dumps(
                    dict(
                        online=False,
                        loaded=False,
                        new=False,
                        downloads=[],
                        connectOffline=True,
                    )
                )
            )
            (root / 'config/quickshell/desktop/assistant.json').write_text(
                json.dumps(dict(model='local'))
            )

        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {implicitWidth:480;implicitHeight:760;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:728;active:true}
 }
HARNESS
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>80)throw new Error("timeout "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.checked||AssistantService.checking)return;
   AssistantService.draft="  ";check(!AssistantService.canSend,"blank draft can be sent");
   AssistantService.draft="hello";check(AssistantService.send(),"cold send refused");
  }else if(stage===1){
   if(AssistantService.checking)return;
   check(AssistantService.error.includes("did not start")&&find(drawer,"assistantError").text===AssistantService.error,"a start that never answers is silent: "+AssistantService.error);
   check(AssistantService.draft==="hello"&&!AssistantService.messages.count&&AssistantService.canSend,"failed start lost the draft");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
            setup,
        )

    def test_helpers_that_cannot_start_report_instead_of_waiting(self):
        # dbus-run-session could not start either; nothing here notifies.
        with (
            tempfile.TemporaryDirectory() as empty,
            patch.dict(os.environ, PATH=empty),
        ):
            self.run_qml(
                """import QtQuick
import Quickshell
import "ui"
import "drawers"
import "drawers/assistant"
ShellRoot {
 property int stage:0
 property int tries:0
 FloatingWindow {implicitWidth:480;implicitHeight:760;visible:true;color:Theme.background
  AssistantDrawer {id:drawer;x:16;y:16;width:448;height:728;active:true}
 }
HARNESS
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>60)throw new Error("timeout "+stage+" checked "+AssistantService.checked+" "+AssistantService.error+" "+AssistantService.attachmentError);
  if(stage===0){
   if(!AssistantService.checked)return;
   check(!AssistantService.checking&&AssistantService.error.includes("Could not check")&&!find(drawer,"assistantStatus").text.includes("Checking"),"a status helper that cannot start waits forever");
   AssistantService.attachUrls(["file:///nonexistent"]);AssistantService.attachUrls(["file:///other"]);
  }else if(stage===1){
   if(AssistantService.preparing)return;
   check(AssistantService.attachmentError.includes("Could not prepare")&&find(drawer,"assistantAttach").enabled,"an importer that cannot start blocks its queue");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
                isolate_bus=False,
            )
