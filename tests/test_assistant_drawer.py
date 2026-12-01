"""Local assistant service boundaries, SSE failures and the compact drawer."""

import contextlib
import http.server
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import support

sys.path.insert(0, str(support.DESKTOP / 'drawers/assistant'))
backend = support.load(
    'desktop_assistant', support.DESKTOP / 'drawers/assistant/backend.py'
)


def model(name='local', **values):
    return dict(id=name, downloaded=True, labels=['chat'], recipe='llamacpp', **values)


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
        )
        final = event_stream(
            [
                {
                    'choices': [
                        {
                            'delta': {'content': 'The command returned agent-ok.'},
                            'finish_reason': 'stop',
                        }
                    ]
                },
            ]
        )
        replies, requests = [], []

        def request(url, payload=None, **_kwargs):
            requests.append(json.loads(json.dumps(payload)))
            return first if len(requests) == 1 else final

        decision = (
            json.dumps({'type': 'approval', 'id': 'call-1', 'approved': True}) + '\n'
        )
        with (
            patch.object(backend, 'service', return_value=('user', {})),
            patch.object(backend, 'server_url', return_value='http://localhost:13305'),
            patch.object(
                backend,
                'get_json',
                return_value=dict(
                    data=[model() | dict(labels=['chat', 'tool-calling'])]
                ),
            ),
            patch.object(backend, 'request', side_effect=request),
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
            )
            final = event_stream(
                [
                    {
                        'choices': [
                            {
                                'delta': {'content': 'I left the file unchanged.'},
                                'finish_reason': 'stop',
                            }
                        ]
                    }
                ]
            )
            replies, requests = [], []

            def request(url, payload=None, **_kwargs):
                requests.append(json.loads(json.dumps(payload)))
                return first if len(requests) == 1 else final

            decision = (
                json.dumps({'type': 'approval', 'id': 'write-1', 'approved': False})
                + '\n'
            )
            with (
                patch.object(backend, 'service', return_value=('user', {})),
                patch.object(
                    backend, 'server_url', return_value='http://localhost:13305'
                ),
                patch.object(
                    backend,
                    'get_json',
                    return_value=dict(
                        data=[model() | dict(labels=['chat', 'tool-calling'])]
                    ),
                ),
                patch.object(backend, 'request', side_effect=request),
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
            self.assertIn('rejected', requests[1]['messages'][-1]['content'])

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
        )
        final = event_stream(
            [
                {
                    'choices': [
                        {
                            'delta': {'content': 'That call was malformed.'},
                            'finish_reason': 'stop',
                        }
                    ]
                }
            ]
        )
        replies, requests = [], []

        def request(url, payload=None, **_kwargs):
            requests.append(json.loads(json.dumps(payload)))
            return first if len(requests) == 1 else final

        with (
            patch.object(backend, 'service', return_value=('user', {})),
            patch.object(backend, 'server_url', return_value='http://localhost:13305'),
            patch.object(
                backend,
                'get_json',
                return_value=dict(
                    data=[model() | dict(labels=['chat', 'tool-calling'])]
                ),
            ),
            patch.object(backend, 'request', side_effect=request),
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
        self.assertIn('error', requests[1]['messages'][-1]['content'])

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
        sent, replies = self.chat(
            event_stream(
                [
                    {
                        'choices': [
                            {
                                'delta': {'content': 'ordinary answer'},
                                'finish_reason': 'stop',
                            }
                        ]
                    }
                ]
            ).getvalue(),
            _labels=['chat'],
        )
        self.assertNotIn('tools', sent[0][1])
        self.assertNotIn('tool_choice', sent[0][1])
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
        captured, replies = [], []

        def request(url, payload=None, **_kwargs):
            captured.append(json.loads(json.dumps(payload)))
            return event_stream(
                [
                    {
                        'choices': [
                            {'delta': {'content': 'nvme0n1'}, 'finish_reason': 'stop'}
                        ]
                    }
                ]
            )

        for labels in (['chat', 'tool-calling'], ['chat']):
            captured.clear()
            with (
                patch.object(backend, 'service', return_value=('user', {})),
                patch.object(
                    backend, 'server_url', return_value='http://localhost:13305'
                ),
                patch.object(
                    backend,
                    'get_json',
                    return_value=dict(data=[model() | dict(labels=labels)]),
                ),
                patch.object(backend, 'request', side_effect=request),
                patch.object(backend, 'emit', side_effect=replies.append),
            ):
                backend.chat(dict(model='local', messages=messages))
            sent_messages = captured[0]['messages']
            if 'tool-calling' in labels:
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
                self.assertNotIn('tools', captured[0])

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
        )
        replies = []
        with (
            patch.object(backend, 'service', return_value=('user', {})),
            patch.object(backend, 'server_url', return_value='http://localhost:13305'),
            patch.object(
                backend,
                'get_json',
                return_value=dict(
                    data=[model() | dict(labels=['chat', 'tool-calling'])]
                ),
            ),
            patch.object(backend, 'request', return_value=first),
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

    def test_plain_chat_and_alias_use_only_the_reply_length_instruction(self):
        sent, _ = self.chat(b'data: [DONE]\n\n', _model='daily', length='balanced')
        self.assertEqual(sent[0][1]['model'], 'daily')
        self.assertEqual(
            sent[0][1]['messages'][0],
            dict(role='system', content=backend.LENGTHS['balanced']),
        )

    def test_alias_metadata_matches_concrete_models_and_excludes_cloud_targets(self):
        rows = [
            model(),
            model('daily'),
            model('chain'),
            model('remote') | dict(recipe='cloud'),
        ]
        catalogue = backend.chat_models(
            dict(data=rows),
            aliases=dict(daily='builtin.local', chain='daily', remote='cloud.model'),
        )
        self.assertEqual([row['id'] for row in catalogue], ['chain', 'daily', 'local'])
        self.assertEqual([row['target'] for row in catalogue], ['local'] * 3)
        self.assertTrue(catalogue[0]['alias'])
        self.assertFalse(catalogue[-1]['alias'])

    def test_unavailable_alias_metadata_does_not_block_public_model_listing(self):
        with patch.object(
            backend,
            'get_json',
            side_effect=backend.urllib.error.HTTPError(
                'local', 403, 'Forbidden', {}, None
            ),
        ):
            self.assertEqual(backend.model_aliases('http://localhost:13305'), {})

    def test_only_downloaded_local_chat_models_are_offered(self):
        rows = [
            model(),
            model('code'),
            model('cloud') | dict(recipe='cloud'),
            model('router') | dict(recipe='collection.router'),
            model('missing') | dict(downloaded=False),
            model('embed') | dict(labels=['embeddings']),
            model('audio') | dict(labels=['transcription']),
        ]
        self.assertEqual(
            [row['id'] for row in backend.chat_models(dict(data=rows))],
            ['code', 'local'],
        )

    def test_running_system_service_wins_over_disabled_user_service(self):
        with patch.object(
            backend,
            'unit_state',
            side_effect=[
                dict(LoadState='loaded', ActiveState='inactive'),
                dict(LoadState='loaded', ActiveState='active'),
            ],
        ):
            self.assertEqual(backend.service()[0], 'system')

    def test_explicit_start_uses_user_unit_without_enabling_it(self):
        with (
            patch.object(
                backend, 'service', return_value=('user', dict(ActiveState='inactive'))
            ),
            patch.object(
                backend, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')
            ) as run,
            patch.object(
                backend, 'status', return_value=dict(online=True, state='active')
            ),
        ):
            self.assertTrue(backend.control('start')['online'])
        run.assert_called_once_with(
            ['systemctl', '--user', 'start', 'lemond.service'], timeout=45
        )

    def test_stop_uses_the_running_service_scope(self):
        with (
            patch.object(
                backend, 'service', return_value=('system', dict(ActiveState='active'))
            ),
            patch.object(
                backend, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')
            ) as run,
            patch.object(backend, 'status', return_value=dict(online=False)),
        ):
            self.assertFalse(backend.control('stop')['online'])
        run.assert_called_once_with(['systemctl', 'stop', 'lemond.service'], timeout=45)

    def test_user_port_is_read_without_honoring_a_remote_host(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(os.environ, XDG_CONFIG_HOME=directory),
        ):
            config = Path(directory) / 'lemonade'
            config.mkdir()
            (config / 'config.json').write_text(
                json.dumps(dict(port=12345, host='remote.example'))
            )
            self.assertEqual(backend.server_url('user'), 'http://localhost:12345')

    def test_unreadable_or_damaged_server_settings_fall_back_to_the_default_port(self):
        # The system instance keeps its settings in a directory private to its user.
        with patch.object(Path, 'read_text', side_effect=PermissionError):
            self.assertEqual(backend.server_url('system'), 'http://localhost:13305')
        self.assertEqual(
            backend.config_dir('system'), Path('/var/lib/lemonade/.config/lemonade')
        )
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'config.json'
            with patch.object(backend, 'config_dir', return_value=Path(directory)):
                for content in ('{broken', '[]', '{}'):
                    config.write_text(content)
                    self.assertEqual(
                        backend.server_url('user'), 'http://localhost:13305'
                    )
                for port in ('"80"', '70000', '0', 'true'):
                    config.write_text('{"port": %s}' % port)
                    with self.assertRaisesRegex(ValueError, 'port'):
                        backend.server_url('user')

    def test_api_keys_come_from_the_environment_then_the_user_unit_file(self):
        def respond(handler):
            reply(handler, {})

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(os.environ, XDG_CONFIG_HOME=directory),
            loopback(respond) as (url, seen),
        ):
            for name in ('LEMONADE_API_KEY', 'LEMONADE_ADMIN_API_KEY'):
                os.environ.pop(name, None)
            (Path(directory) / 'lemonade').mkdir()
            (Path(directory) / 'lemonade/lemond.conf').write_text(
                '# optional keys\nHF_TOKEN=unrelated\n'
                'LEMONADE_API_KEY="file key"\nLEMONADE_ADMIN_API_KEY=admin\n'
            )
            with patch.object(backend, 'SCOPE', 'user'):
                backend.get_json(url + '/v1/health')
                backend.get_json(url + '/internal/aliases')
                with patch.dict(os.environ, LEMONADE_API_KEY='shell'):
                    backend.get_json(url + '/v1/models')
            # /etc/default/lemond is root-only; never borrow the user's file.
            with patch.object(backend, 'SCOPE', 'system'):
                backend.get_json(url + '/v1/downloads')
        self.assertEqual(
            seen,
            [
                ('/v1/health', 'Bearer file key'),
                ('/internal/aliases', 'Bearer admin'),
                ('/v1/models', 'Bearer shell'),
                ('/v1/downloads', None),
            ],
        )

    def test_requests_bypass_proxies_and_never_follow_redirects(self):
        def respond(handler):
            if handler.path == '/v1/health':
                reply(handler, dict(status='ok'))
            else:
                reply(handler, {}, 302, Location='/v1/health')

        with (
            loopback(respond) as (url, seen),
            patch.dict(
                os.environ,
                http_proxy='http://127.0.0.1:9',
                HTTP_PROXY='http://127.0.0.1:9',
                no_proxy='',
                NO_PROXY='',
            ),
        ):
            self.assertEqual(backend.get_json(url + '/v1/health'), dict(status='ok'))
            with self.assertRaises(backend.urllib.error.HTTPError) as caught:
                backend.get_json(url + '/moved')
            caught.exception.close()
        self.assertEqual([path for path, _ in seen], ['/v1/health', '/moved'])

    def test_a_stream_cut_by_the_server_keeps_its_text_and_reports_a_disconnect(self):
        event = b'data: {"choices":[{"delta":{"content":"partial \xe2\x9c\x93"}}]}\n\n'

        def respond(handler):
            if handler.path.startswith('/v1/models'):
                return reply(handler, dict(data=[model()]))
            handler.send_response(200)
            handler.send_header('Content-Type', 'text/event-stream')
            handler.send_header('Transfer-Encoding', 'chunked')
            handler.end_headers()
            handler.wfile.write(b'%x\r\n%s\r\n' % (len(event), event))
            handler.wfile.flush()
            # No terminating chunk: the backend process died mid-reply.
            handler.close_connection = True

        replies = []
        with (
            loopback(respond) as (url, _),
            patch.object(backend, 'service', return_value=('user', {})),
            patch.object(backend, 'server_url', return_value=url),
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
            patch.object(backend, 'service', return_value=('user', {})),
            patch.object(backend, 'server_url', return_value='http://localhost:13305'),
            patch.object(backend, 'get_json', return_value=dict(data=[model()])),
            patch.object(backend, 'request', return_value=io.BytesIO(stream)),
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
            b'data: [DONE]\n\n',
            messages=[
                dict(role='user', content='first'),
                dict(role='user', content='second', attachments=[note]),
                dict(role='assistant', content='answer'),
                dict(role='user', content='third'),
            ],
        )
        messages = sent[0][1]['messages'][1:]
        self.assertEqual(
            [row['role'] for row in messages], ['user', 'assistant', 'user']
        )
        self.assertEqual(
            [part['text'] for part in messages[0]['content']],
            ['first', 'second', 'Attached file: notes.txt\n\nReference'],
        )
        self.assertEqual(messages[2]['content'], 'third')

    def test_start_waits_for_a_unit_that_is_already_starting(self):
        with (
            patch.object(
                backend,
                'service',
                return_value=('user', dict(ActiveState='activating')),
            ),
            patch.object(backend, 'run') as run,
            patch.object(backend.time, 'sleep'),
            patch.object(
                backend,
                'status',
                side_effect=[dict(online=False, state='activating'), dict(online=True)],
            ) as status,
        ):
            self.assertTrue(backend.control('start')['online'])
        run.assert_not_called()
        self.assertEqual(status.call_count, 2)

    def test_status_names_a_foreign_listener_and_accepts_any_running_server(self):
        def health(url):
            if url.endswith('/health'):
                return dict(models_generation=1)
            return dict(data=[]) if '/models' in url else []

        for answer, online in ((ValueError('not JSON'), False), (health, True)):
            with (
                self.subTest(online=online),
                patch.object(backend, 'service', return_value=('', {})),
                patch.object(
                    backend, 'server_url', return_value='http://localhost:13305'
                ),
                patch.object(backend.shutil, 'which', return_value=None),
                patch.object(backend, 'get_json', side_effect=answer),
            ):
                result = backend.status()
            self.assertEqual(result['online'], online)
            self.assertEqual(result['installed'], online)
            self.assertEqual('Port 13305' in result['error'], not online)

    def chat(self, stream, **values):
        sent, replies = [], []
        labels = values.pop('_labels', ['chat', 'reasoning', 'vision'])
        identifier = values.pop('_model', 'local')
        downloaded = values.pop('_downloaded', True)

        def request(url, payload=None, **kwargs):
            sent.append((url, payload))
            return io.BytesIO(stream)

        with (
            patch.object(backend, 'service', return_value=('user', {})),
            patch.object(backend, 'server_url', return_value='http://localhost:13305'),
            patch.object(
                backend,
                'get_json',
                return_value=dict(
                    data=[
                        model(identifier) | dict(labels=labels, downloaded=downloaded)
                    ]
                ),
            ),
            patch.object(backend, 'request', side_effect=request),
            patch.object(backend, 'emit', side_effect=replies.append),
        ):
            backend.chat(
                dict(
                    model=identifier,
                    **dict(messages=[dict(role='user', content='hello')]) | values,
                )
            )
        return sent, replies

    def test_thinking_style_and_multimodal_messages_reach_lemonade(self):
        document = dict(name='notes.txt', kind='text', text='Frozen reference')
        image = dict(
            name='image.png', kind='image', data='data:image/png;base64,aGVsbG8='
        )
        sent, _ = self.chat(
            b'data: [DONE]\n\n',
            thinking='off',
            style='precise',
            messages=[dict(role='user', content='Look', attachments=[document, image])],
        )
        request = sent[0][1]
        self.assertIs(request['enable_thinking'], False)
        self.assertEqual(request['temperature'], 0.2)
        self.assertEqual(request['messages'][1]['content'][2]['type'], 'image_url')
        self.assertIn('Frozen reference', request['messages'][1]['content'][1]['text'])
        sent, _ = self.chat(b'data: [DONE]\n\n')
        self.assertNotIn('enable_thinking', sent[0][1])
        self.assertNotIn('temperature', sent[0][1])

    def test_thinking_override_does_not_require_a_reasoning_catalogue_label(self):
        sent, _ = self.chat(
            b'data: [DONE]\n\n', thinking='off', _labels=['chat', 'vision']
        )
        self.assertIs(sent[0][1]['enable_thinking'], False)
        sent, _ = self.chat(b'data: [DONE]\n\n', thinking='on', _labels=['chat'])
        self.assertIs(sent[0][1]['enable_thinking'], True)
        with self.assertRaisesRegex(ValueError, 'vision'):
            self.chat(
                b'data: [DONE]\n\n',
                _labels=['chat'],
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
        self.assertEqual(sent[0][1]['messages'][-1], dict(role='user', content='hello'))
        self.assertEqual(sent[0][1]['messages'][0]['content'], backend.LENGTHS['brief'])

    def test_reply_verbosity_does_not_cap_the_combined_thinking_and_answer(self):
        for length in backend.LENGTHS:
            with self.subTest(length=length):
                sent, _ = self.chat(b'data: [DONE]\n\n', length=length)
                payload = sent[0][1]
                self.assertNotIn('max_tokens', payload)
                self.assertNotIn('max_completion_tokens', payload)
                self.assertEqual(
                    payload['messages'][0]['content'], backend.LENGTHS[length]
                )

    def test_first_message_uses_lemonade_native_download_and_load(self):
        sent, _ = self.chat(b'data: [DONE]\n\n', _model='new', _downloaded=False)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], 'http://localhost:13305/v1/chat/completions')
        self.assertEqual(sent[0][1]['model'], 'new')

    def test_backend_choice_loads_or_reuses_the_model_and_respects_busy_state(self):
        def exercise(
            choice,
            loaded=None,
            reset=False,
            installed=True,
            recipe='llamacpp',
            backend_state=None,
        ):
            calls = []

            def get(url):
                if '/models?' in url:
                    return {'data': [model() | {'recipe': recipe}]}
                if url.endswith('/system-info'):
                    return {
                        'recipes': {
                            'llamacpp': {
                                'backends': {
                                    'rocm': {
                                        'state': backend_state
                                        or (
                                            'installed' if installed else 'installable'
                                        ),
                                        'message': 'Backend update is required before use.'
                                        if backend_state == 'update_required'
                                        else '',
                                        'action': 'lemonade backends install llamacpp:rocm',
                                    },
                                    'vulkan': {'state': 'installed'},
                                }
                            }
                        }
                    }
                if url.endswith('/internal/aliases'):
                    return {'aliases': []}
                if url.endswith('/health'):
                    return {'all_models_loaded': [loaded] if loaded else []}
                raise AssertionError(url)

            def request(url, payload=None, **kwargs):
                calls.append((url, payload))
                return io.BytesIO(
                    b'{}' if url.endswith('/load') else b'data: [DONE]\n\n'
                )

            with (
                patch.object(backend, 'service', return_value=('user', {})),
                patch.object(
                    backend, 'server_url', return_value='http://localhost:13305'
                ),
                patch.object(backend, 'get_json', side_effect=get),
                patch.object(backend, 'request', side_effect=request),
                patch.object(backend, 'emit'),
                patch.object(backend.PromptBudget, 'refresh'),
            ):
                backend.chat(
                    dict(
                        model='local',
                        backend=choice,
                        reset_backend=reset,
                        messages=[dict(role='user', content='hello')],
                    )
                )
            return calls

        loaded_vulkan = {
            'model_name': 'local',
            'recipe_options': {'llamacpp_backend': 'vulkan'},
        }
        calls = exercise('rocm', loaded_vulkan)
        self.assertEqual(
            calls[0][1], {'model_name': 'local', 'llamacpp_backend': 'rocm'}
        )
        self.assertTrue(calls[1][0].endswith('/chat/completions'))
        loaded_rocm = {
            'model_name': 'local',
            'recipe_options': {'llamacpp_backend': 'rocm'},
        }
        self.assertEqual(len(exercise('rocm', loaded_rocm)), 1)
        for state in ('update_available', 'update_required'):
            with self.subTest(state=state):
                calls = exercise('rocm', backend_state=state)
                self.assertTrue(calls[0][0].endswith('/load'))
                self.assertEqual(
                    calls[0][1],
                    {'model_name': 'local', 'llamacpp_backend': 'rocm'},
                )
                self.assertTrue(calls[1][0].endswith('/chat/completions'))
        self.assertEqual(
            exercise('auto', loaded_rocm, reset=True)[0][1], {'model_name': 'local'}
        )
        self.assertEqual(
            len(exercise('auto', {'model_name': 'local', 'pinned': True}, reset=True)),
            1,
        )
        self.assertEqual(len(exercise('auto')), 1)
        self.assertEqual(len(exercise('rocm', recipe='flm')), 1)
        with self.assertRaisesRegex(ValueError, 'not installed'):
            exercise('rocm', installed=False)
        with self.assertRaisesRegex(ValueError, 'in use or pinned'):
            exercise('rocm', loaded_vulkan | {'pinned': True})

    def test_backend_status_keeps_updatable_backends_and_explains_setup_failures(self):
        info = {
            'recipes': {
                'llamacpp': {
                    'backends': {
                        'vulkan': {'state': 'installed'},
                        'rocm': {'state': 'update_available'},
                        'cuda': {'state': 'unsupported'},
                        'cpu': {'state': 'installable'},
                        'metal': {
                            'state': 'update_required',
                            'message': 'Backend update is required before use.',
                            'action': 'lemonade backends install llamacpp:metal',
                        },
                        'halobox': {
                            'state': 'action_required',
                            'message': 'Container runtime unavailable.',
                            'action': 'Install Podman.',
                        },
                    }
                }
            }
        }

        def get(url):
            if url.endswith('/system-info'):
                return info
            if url.endswith('/health'):
                return dict(models_generation=1)
            if url.endswith('/internal/aliases'):
                return dict(aliases=[])
            if url.endswith('/downloads'):
                return []
            raise AssertionError(url)

        with (
            patch.object(backend, 'service', return_value=('user', {})),
            patch.object(backend, 'server_url', return_value='http://localhost'),
            patch.object(backend, 'get_json', side_effect=get),
        ):
            result = backend.status(1, {}, need_backends=True)
        self.assertEqual(result['backends'], ['metal', 'rocm', 'vulkan'])
        self.assertNotIn('metal', result['backendIssues'])
        self.assertEqual(
            result['backendIssues']['halobox'],
            'halobox: Container runtime unavailable. Install Podman.',
        )

    def test_incomplete_stream_and_server_errors_remain_failures(self):
        with self.assertRaisesRegex(ValueError, 'disconnected'):
            self.chat(b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n')
        with self.assertRaisesRegex(ValueError, 'out of memory'):
            self.chat(b'data: {"error":{"message":"out of memory"}}\n\n')

    def test_send_rejects_models_missing_from_the_catalogue_before_native_load(self):
        with (
            patch.object(backend, 'service', return_value=('user', {})),
            patch.object(backend, 'server_url', return_value='http://localhost:13305'),
            patch.object(backend, 'get_json', return_value=dict(data=[])),
            patch.object(backend, 'request') as request,
        ):
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                backend.chat(dict(model='missing'))
        request.assert_not_called()

    def test_catalogue_keeps_download_sizes_and_omits_cloud_models(self):
        rows = [
            model(),
            model('missing', size=2.5) | dict(downloaded=False),
            model('cloud') | dict(recipe='cloud'),
        ]
        catalogue = backend.chat_models(dict(data=rows), catalogue=True)
        self.assertEqual([row['id'] for row in catalogue], ['local', 'missing'])
        self.assertEqual(catalogue[1]['size'], 2.5)
        self.assertFalse(catalogue[1]['downloaded'])

    def test_unchanged_catalogue_polls_health_aliases_and_downloads(self):
        calls = []

        def get(url):
            calls.append(url)
            if url.endswith('/health'):
                return dict(
                    models_generation=4,
                    all_models_loaded=[
                        dict(model_name='local', is_busy=True, pinned=False)
                    ],
                )
            if url.endswith('/internal/aliases'):
                return dict(aliases=[])
            if url.endswith('/downloads'):
                return [dict(type='model', model_name='local', status='paused')]
            raise AssertionError(url)

        with (
            patch.object(
                backend, 'service', return_value=('user', dict(ActiveState='active'))
            ),
            patch.object(backend, 'server_url', return_value='http://localhost:13305'),
            patch.object(backend, 'get_json', side_effect=get),
        ):
            result = backend.status(4, {})
        self.assertNotIn('models', result)
        self.assertTrue(result['loaded'][0]['busy'])
        self.assertEqual(result['downloads'][0]['status'], 'paused')
        self.assertEqual(len(calls), 3)

    def test_alias_retarget_refreshes_catalogue_without_model_generation_change(self):
        def get(url):
            if url.endswith('/health'):
                return dict(models_generation=4)
            if url.endswith('/internal/aliases'):
                return dict(aliases=[dict(alias='daily', target='code')])
            if '/models?' in url:
                return dict(data=[model('code'), model('daily')])
            if url.endswith('/downloads'):
                return []
            raise AssertionError(url)

        with (
            patch.object(backend, 'service', return_value=('user', {})),
            patch.object(backend, 'server_url', return_value='http://localhost:13305'),
            patch.object(backend, 'get_json', side_effect=get),
        ):
            result = backend.status(4, dict(daily='local'))
        self.assertEqual(result['aliases'], dict(daily='code'))
        self.assertEqual(result['models'][0]['id'], 'daily')
        self.assertEqual(result['models'][0]['target'], 'code')

    def test_connect_reuses_a_running_server(self):
        with (
            patch.object(
                backend, 'status', return_value=dict(online=True, installed=True)
            ),
            patch.object(backend, 'run') as run,
        ):
            self.assertTrue(backend.control('connect')['online'])
        run.assert_not_called()

    def test_download_creates_a_server_owned_job_and_pause_uses_its_id(self):
        with (
            patch.object(backend, 'service', return_value=('user', {})),
            patch.object(backend, 'server_url', return_value='http://localhost:13305'),
            patch.object(
                backend,
                'get_json',
                return_value=dict(data=[model() | dict(downloaded=False)]),
            ),
            patch.object(
                backend, 'request', side_effect=lambda *a, **kw: io.BytesIO(b'{}')
            ) as request,
            patch.object(backend, 'status', return_value=dict(online=True)),
        ):
            backend.control('download', dict(model='local'))
            backend.control('pause', dict(model='local'))
        self.assertEqual(
            request.call_args_list[0].args,
            (
                'http://localhost:13305/v1/pull',
                dict(model_name='local', stream=True, subscribe=False),
            ),
        )
        self.assertEqual(
            request.call_args_list[1].args,
            (
                'http://localhost:13305/v1/downloads/control',
                dict(id='model:local', action='pause'),
            ),
        )

    def test_unload_is_scoped_and_refuses_busy_or_pinned_models(self):
        for flags in ({}, dict(is_busy=True), dict(pinned=True)):
            with (
                self.subTest(flags=flags),
                patch.object(backend, 'service', return_value=('user', {})),
                patch.object(
                    backend, 'server_url', return_value='http://localhost:13305'
                ),
                patch.object(
                    backend,
                    'get_json',
                    side_effect=[
                        dict(data=[model()]),
                        dict(aliases=[]),
                        dict(all_models_loaded=[dict(model_name='local', **flags)]),
                    ],
                ),
                patch.object(
                    backend, 'request', return_value=io.BytesIO(b'{}')
                ) as request,
                patch.object(backend, 'status', return_value=dict(online=True)),
            ):
                if flags:
                    with self.assertRaisesRegex(ValueError, 'in use or pinned'):
                        backend.control('unload', dict(model='local'))
                    request.assert_not_called()
                else:
                    backend.control('unload', dict(model='local'))
                    request.assert_called_once_with(
                        'http://localhost:13305/v1/unload',
                        dict(model_name='local'),
                        timeout=30,
                    )

    def test_alias_controls_use_the_concrete_download_and_loaded_model(self):
        for operation, downloaded in [
            ('download', False),
            ('pause', False),
            ('unload', True),
            ('delete', True),
        ]:

            def get(url):
                if url.endswith('/internal/aliases'):
                    return dict(aliases=[dict(alias='daily', target='builtin.local')])
                if '/models?' in url:
                    return dict(
                        data=[
                            model() | dict(downloaded=downloaded),
                            model('daily') | dict(downloaded=downloaded),
                        ]
                    )
                if url.endswith('/health'):
                    return dict(all_models_loaded=[dict(model_name='local')])
                if url.endswith('/downloads'):
                    return []
                raise AssertionError(url)

            with (
                self.subTest(operation=operation),
                patch.object(backend, 'service', return_value=('user', {})),
                patch.object(
                    backend, 'server_url', return_value='http://localhost:13305'
                ),
                patch.object(backend, 'get_json', side_effect=get),
                patch.object(
                    backend, 'request', return_value=io.BytesIO(b'{}')
                ) as request,
                patch.object(backend, 'status', return_value=dict(online=True)),
            ):
                backend.control(operation, dict(model='daily'))
            sent = request.call_args.args[1]
            self.assertEqual(
                sent.get('model_name', sent.get('id')),
                'model:local' if operation == 'pause' else 'local',
            )

    def test_delete_rechecks_model_use_and_downloads_before_native_removal(self):
        cases = [
            ({}, [], True, ''),
            (None, [], True, ''),
            (dict(is_busy=True), [], True, 'in use or pinned'),
            (dict(is_streaming=True), [], True, 'in use or pinned'),
            (dict(pinned=True), [], True, 'in use or pinned'),
            ({}, [dict(model_name='local', running=True)], True, 'downloading'),
            ({}, [], False, 'not downloaded'),
        ]
        for flags, downloads, downloaded, error in cases:

            def get(url):
                if '/models?' in url:
                    return dict(data=[model() | dict(downloaded=downloaded)])
                if url.endswith('/internal/aliases'):
                    return dict(aliases=[])
                if url.endswith('/health'):
                    return dict(
                        all_models_loaded=[]
                        if flags is None
                        else [dict(model_name='local', **flags)]
                    )
                if url.endswith('/downloads'):
                    return downloads
                raise AssertionError(url)

            with (
                self.subTest(flags=flags, downloads=downloads, downloaded=downloaded),
                patch.object(backend, 'service', return_value=('user', {})),
                patch.object(
                    backend, 'server_url', return_value='http://localhost:13305'
                ),
                patch.object(backend, 'get_json', side_effect=get),
                patch.object(
                    backend, 'request', return_value=io.BytesIO(b'{}')
                ) as request,
                patch.object(
                    backend, 'status', return_value=dict(online=True)
                ) as status,
            ):
                if error:
                    with self.assertRaisesRegex(ValueError, error):
                        backend.control('delete', dict(model='local'))
                    request.assert_not_called()
                    status.assert_not_called()
                else:
                    self.assertTrue(backend.control('delete', dict(model='local')))
                    request.assert_called_once_with(
                        'http://localhost:13305/v1/delete',
                        dict(model_name='local'),
                        timeout=60,
                    )
                    status.assert_called_once_with()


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
if value['op']=='chat':
    log=pathlib.Path(os.environ['XDG_STATE_HOME'])/'request.json'
    log.parent.mkdir(parents=True,exist_ok=True);log.write_text(json.dumps(value))
    path=log.with_name('fixture.json');state=json.loads(path.read_text())
    target=state.get('aliases',{}).get(value['model'],value['model'])
    if target=='new' and not state['new']:
        # Native auto-load fetches directly; it does not publish a /downloads job.
        if not state.get('nativeDownloading'):
            state['nativeDownloading']=True
            temporary=path.with_suffix('.chat');temporary.write_text(json.dumps(state));temporary.replace(path)
        deadline=time.monotonic()+12
        while not json.loads(path.read_text())['new']:
            if time.monotonic()>deadline:raise RuntimeError('Native download fixture timed out')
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
    with path.with_name('operations.log').open('a') as log:log.write(op+'\\n')
    if op=='status':
        with path.with_name('polls.log').open('a') as log:log.write('status\\n')
    if op in ('connect','start'):
        if state.get('connectError'):
            print(json.dumps(dict(type='error',error=state['connectError'])),flush=True);sys.exit(0)
        state['online']=not state.get('connectOffline')
    if op=='stop':state['online']=False
    if op=='unload':state['loaded']=False
    if op=='delete':
        if state.get('deleteError'):
            print(json.dumps(dict(type='error',error=state['deleteError'])),flush=True);sys.exit(0)
        target=state.get('aliases',{}).get(value['model'],value['model'])
        state['deleted']=state.get('deleted',[])+[target]
        if target=='local':state['loaded']=False
    if op=='pause':state['downloads'][0].update(status='paused',running=False)
    if op=='download':
        state['manualDownloads']=state.get('manualDownloads',0)+1
        if state['downloads']:
            state['new']=True;state['downloads']=[]
        else:
            state['downloads']=[dict(id='model:new',type='model',model_name='new',status='downloading',running=True,total_download_size=100,cumulative_bytes_downloaded=25)]
    if op!='status' or not path.exists():
        path.parent.mkdir(parents=True,exist_ok=True);temporary=path.with_suffix('.control');temporary.write_text(json.dumps(state));temporary.replace(path)
    models=[dict(id='local',label='Local model',downloaded=True,size=0.5,labels=['chat','vision','reasoning']),dict(id='code',label='Code model',downloaded=True,size=2,labels=['chat']),dict(id='new',label='New model',downloaded=state['new'],size=2.5,labels=['chat'],suggested=True)]
    for row in models:
        if row['id'] in state.get('deleted',[]):row['downloaded']=False
    for row in models:row.update(alias=False,target=row['id'])
    for alias,target in state.get('aliases',{}).items():
        base=next((row for row in models if row['id']==target),None)
        if base:models.append(dict(base,id=alias,label=alias,alias=True,target=target))
    models.sort(key=lambda row:(not row['downloaded'],not row['alias'],row['id']))
    result=dict(online=state['online'],installed=True,scope='user',state='active' if state['online'] else 'inactive',loaded=[dict(id='local',busy=False,pinned=False)] if state['loaded'] and state['online'] else [],downloads=state['downloads'] if state['online'] else [],error='')
    if state['online']:result.update(models=models,generation=2 if state['new'] else 1,aliases=state.get('aliases',{}))
    print(json.dumps(result),flush=True)
"""

AGENT_FAKE_BACKEND = """import json,sys,os,pathlib
value=json.loads(sys.stdin.readline())
if value['op']=='status':
    print(json.dumps(dict(online=True,installed=True,scope='user',state='active',loaded=[dict(id='local',busy=False,pinned=False)],downloads=[],error='',generation=1,aliases={},models=[dict(id='local',label='Tool model',downloaded=True,size=1,labels=['chat','tool-calling'],supportsTools=True,alias=False,target='local')])),flush=True)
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

    def test_backend_selector_saves_the_choice_and_sends_reset_for_auto(self):
        def setup(root):
            fixture = FAKE_BACKEND.replace(
                "for row in models:row.update(alias=False,target=row['id'])",
                "for row in models:row.update(alias=False,target=row['id'],recipe='llamacpp')",
            ).replace(
                "if state['online']:result.update(models=models,generation=2 if state['new'] else 1,aliases=state.get('aliases',{}))",
                "if state['online']:result.update(models=models,generation=2 if state['new'] else 1,aliases=state.get('aliases',{}),backends=['rocm','vulkan'])",
            )
            (root / 'drawers/assistant/backend.py').write_text(fixture)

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
 FloatingWindow {implicitWidth:420;implicitHeight:580;visible:true
  AssistantDrawer {id:drawer;anchors.fill:parent;active:true}
 }
 FileView {id:request;path:Quickshell.env("XDG_STATE_HOME")+"/request.json";blockLoading:true;printErrors:false}
 FileView {id:prefs;path:Quickshell.env("XDG_CONFIG_HOME")+"/quickshell/desktop/assistant.json";blockLoading:true;printErrors:false}
 function check(ok,message){if(!ok)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>100)throw new Error("timeout "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking||!AssistantService.backendsKnown)return;
   drawer.optionsPopup.open();
   const choice=find(drawer.optionsPopup.contentItem,"assistantBackend");
   check(choice.visible&&choice.enabled&&choice.model.length===3,"backend choices unavailable");
   choice.activated(choice.model.findIndex(row=>row.id==="rocm"));
   check(AssistantService.inferenceBackend==="rocm","choice not applied");
   AssistantService.draft="hello";check(AssistantService.send(),"send refused");
  }else if(stage===1){
   if(AssistantService.generating)return;
   request.reload();request.waitForJob();check(JSON.parse(request.text()).backend==="rocm","backend not sent");
   prefs.reload();prefs.waitForJob();check(JSON.parse(prefs.text()).backend==="rocm","choice not saved");
   AssistantService.chooseBackend("auto");AssistantService.draft="again";check(AssistantService.send(),"auto send refused");
  }else if(stage===2){
   if(AssistantService.generating)return;
   request.reload();request.waitForJob();const sent=JSON.parse(request.text());
   check(sent.backend==="auto"&&sent.reset_backend,"auto did not request default reload");
   prefs.reload();prefs.waitForJob();const saved=JSON.parse(prefs.text());
   check(saved.backend==="auto"&&saved.backend_reset,"auto reset was not persisted");
   AssistantService.backendIssues={rocm:"ROCm update required. The installed inference backend must be updated before use. lemonade backends install llamacpp:rocm"};
   AssistantService.inferenceBackend="rocm";
   check(drawer.statusText.includes("lemonade backends install llamacpp:rocm"),"backend repair action is hidden");
  }else{
   const status=find(drawer,"assistantStatus");
   check(status.visible&&status.lineCount>1&&!status.truncated,"backend repair action is clipped");
   AssistantService.chooseBackend("auto");
   check(!AssistantService.backendIssue&&!drawer.statusText.includes("update required"),"automatic retains stale backend issue");
   console.log("DISPLAY_PASS");Qt.quit();
  }
  stage++;tries=0;
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
}""",
            setup,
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

    def test_opening_drawer_is_passive_and_model_picker_starts_on_demand(self):
        def setup(root):
            (root / 'drawers/assistant/backend.py').write_text(FAKE_BACKEND)
            (root / 'state').mkdir()
            (root / 'state/fixture.json').write_text(
                json.dumps(dict(online=False, loaded=False, new=False, downloads=[]))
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
   check(!AssistantService.online&&!AssistantService.models.length,"opening drawer started the engine");
   check(find(drawer,"assistantModel").enabled,"cold model picker is disabled");
   drawer.optionsPopup.open();
   const backendChoice=find(drawer.optionsPopup.contentItem,"assistantBackend");
   const backendTip=backendChoice.data.find(item=>item.target===backendChoice);
   check(!backendChoice.enabled&&backendChoice.opacity<0.6,"unavailable backend choice is not visibly disabled");
   check(backendTip&&backendTip.text.includes("Start Lemonade"),"disabled backend choice does not explain how to enable it");
   drawer.optionsPopup.close();
   AssistantService.draft="keep this draft";drawer.active=false;
  }else if(stage===1){
   drawer.active=true;
  }else if(stage===2){
   if(AssistantService.checking)return;
   operations.reload();operations.waitForJob();
   check(operations.text().trim().split("\\n").every(op=>op==="status")&&!AssistantService.online,"reopening drawer starts the engine");
   find(drawer,"assistantModel").clicked();
  }else if(stage===3){
   if(AssistantService.checking||!AssistantService.online)return;
   check(drawer.modelPopup.visible&&drawer.modelPopup.rows.length===3,"picker did not start and fetch catalogue");
   find(drawer.modelPopup.contentItem,"assistantModelRow:code").clicked();
   check(AssistantService.selectedModel==="code"&&AssistantService.canSend,"cold picker cannot select a model");
   drawer.active=false;
  }else if(stage===4){
   operations.reload();operations.waitForJob();
   const log=operations.text().trim().split("\\n");
   check(log.filter(op=>op==="connect").length===1&&!log.includes("stop"),"drawer made unsolicited lifecycle calls");
   check(AssistantService.online&&AssistantService.draft==="keep this draft"&&!AssistantService.messages.count,"closing idle drawer stopped shared server or lost draft");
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
            ('local', 'Cannot start Lemonade'),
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
   check(AssistantService.canSend&&AssistantService.send(),"cold Send cannot start Lemonade");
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
   check(remove("code").visible&&remove("local").visible&&!remove("new").visible&&!action("code").visible&&!action("new").visible,"delete action replaces selection button incorrectly");
   check(remove("local").holdDuration===1300&&remove("local").armed,"deleting a model is not a deliberate hold");
   input.mouseClick(model("code"),2,model("code").height-2);
  }else if(stage===3){
   check(AssistantService.selectedModel==="code"&&!drawer.modelPopup.visible,"row padding cannot select model");
   drawer.modelPopup.open();
  }else if(stage===4){
   check(tip("local")?.target===model("local")&&tip("local").text.includes("500 MB"),"metadata tooltip is not attached to whole row: "+tip("local")?.text);
   input.mouseMove(model("local"),2,model("local").height-2);
  }else if(stage===5){
   if(!tip("local").requested)return;
   const idle=AssistantService.loaded;
   for(const flags of [{busy:true},{pinned:true}]){
    AssistantService.loaded=[Object.assign({id:"local",busy:false,pinned:false},flags)];
    check(!AssistantService.canDeleteModel("local")&&!remove("local").enabled,"busy or pinned model is deletable");
    AssistantService.deleteModel("local");check(!AssistantService.working,"guard sent unsafe deletion");
   }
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
   check(remove("local").visible===false&&find(drawer.modelPopup.contentItem,"assistantModelIndicator:local").visible,"deleted model still has a delete action");
  }else if(stage===9){
   input.mouseClick(find(drawer.modelPopup.contentItem,"assistantModelIndicator:local"));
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

    def test_first_send_downloads_natively_with_context_and_survives_stop_retry(self):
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
  command:["python3","-c","import pathlib,json,sys;p=pathlib.Path(sys.argv[1]);v=json.loads(p.read_text());v.update(new=True,nativeDownloading=False);t=p.with_suffix('.complete');t.write_text(json.dumps(v));t.replace(p)",Quickshell.env("XDG_STATE_HOME")+"/fixture.json"]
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
   if(!JSON.parse(fixture.text()).nativeDownloading||polls.text().trim().split("\\n").length<2||AssistantService.checking)return;
   check(AssistantService.generating&&!AssistantService.observed&&!AssistantService.modelAvailable,"download request did not survive closing drawer");
   payload.reload();payload.waitForJob();const sent=JSON.parse(payload.text());
   check(sent.model==="new"&&sent.thinking==="off"&&sent.messages.length===1,"native first-use request lost settings or context");
   check(sent.messages[0].content==="first request"&&sent.messages[0].attachments[0].text==="Frozen first-use context","request lost frozen draft or attachment");
   check(!AssistantService.selectedDownload&&find(drawer,"assistantStatus").text.includes("Downloading"),"native wait invents a managed job or has no status");
   AssistantService.cancel();
  }else if(stage===4){
   if(AssistantService.generating||AssistantService.checking)return;
   check(AssistantService.messages.get(1).state==="stopped"&&!AssistantService.error,"download wait could not be stopped");
   fixture.reload();fixture.waitForJob();
   check(JSON.parse(fixture.text()).nativeDownloading&&!AssistantService.modelAvailable,"client interfered with Lemonade's download");
   AssistantService.retry();check(AssistantService.messages.get(1).state==="streaming","undownloaded model cannot retry");
  }else if(stage===5){
   if(!AssistantService.generating)return;
   completeDownload.running=true;
  }else if(stage===6){
   if(completeDownload.running||AssistantService.generating)return;
   drawer.active=true;
  }else if(stage===7){
   if(AssistantService.checking||!AssistantService.modelAvailable)return;
   check(!AssistantService.error&&!AssistantService.downloading,"native download did not become ready");
   check(AssistantService.messages.count===2&&AssistantService.messages.get(1).state==="done"&&AssistantService.messages.get(1).body.includes("answer"),"first message did not answer exactly once");
   check(AssistantService.draft==="next draft"&&!AssistantService.attachments.length,"download lost new typing or retained submitted attachments");
   fixture.reload();fixture.waitForJob();check(!JSON.parse(fixture.text()).manualDownloads,"client issued a separate Pull transaction");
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

    def test_native_alias_picker_preferences_retargeting_and_download_state(self):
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
                        aliases={'daily': 'local', 'download-alias': 'new'},
                    )
                )
            )
            (root / 'config/quickshell/desktop/assistant.json').write_text(
                json.dumps(dict(model='daily', length='balanced'))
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
 FileView {id:preferences;path:Quickshell.env("XDG_CONFIG_HOME")+"/quickshell/desktop/assistant.json";blockLoading:true;printErrors:false}
 Process {id:writer
  command:["python3","-c","import pathlib,json,sys;p=pathlib.Path(sys.argv[1]);v=json.loads(p.read_text());v['aliases']['daily']='code';p.write_text(json.dumps(v))",Quickshell.env("XDG_STATE_HOME")+"/fixture.json"]
  onExited:AssistantService.refresh()
 }
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>90)throw new Error("timeout "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   check(AssistantService.selectedModel==="daily"&&AssistantService.responseLength==="balanced","saved native choice missing");
   check(AssistantService.selectedLoaded.id==="local"&&AssistantService.canRelease,"alias does not share concrete loaded state");
   check(!find(drawer,"assistantTask"),"task selector remains");
   drawer.modelPopup.open();
  }else if(stage===1){
   check(drawer.modelPopup.rows.length===5&&drawer.modelPopup.rows.map(row=>row.id).join(",")==="daily,code,local,download-alias,new","downloaded models and aliases are not ordered first");
   const separator=find(drawer.modelPopup.contentItem,"assistantModelSeparator");
   check(separator&&separator.visible&&separator.width>100,"alias/model separator missing");
   find(drawer.modelPopup.contentItem,"assistantModelSearch").text="local";
   check(drawer.modelPopup.rows.length===2&&drawer.modelPopup.rows[0].id==="daily","search does not include alias target");
   find(drawer.modelPopup.contentItem,"assistantModelRow:daily").clicked();
   AssistantService.draft="hello";check(AssistantService.send(),"alias send refused");
  }else if(stage===2){
   if(AssistantService.generating)return;
   payload.reload();payload.waitForJob();const sent=JSON.parse(payload.text());
   check(sent.model==="daily"&&!("task" in sent)&&!("systemPrompt" in sent),"client task behavior remains or alias was resolved before inference");
   AssistantService.draft="keep my draft";writer.running=true;
  }else if(stage===3){
   if(writer.running||AssistantService.checking||AssistantService.selectedEntry.target!=="code")return;
   check(AssistantService.catalogueGeneration===1&&AssistantService.selectedModel==="daily","alias retarget lost selection");
   check(!AssistantService.supportsVision&&!AssistantService.selectedLoaded,"retarget retained stale capabilities or loaded state");
   check(AssistantService.messages.count===2&&AssistantService.draft==="keep my draft","refresh lost conversation or draft");
   AssistantService.chooseModel("code");drawer.width=308;drawer.height=408;drawer.modelPopup.open();
   find(drawer.modelPopup.contentItem,"assistantModelSearch").text="code";
  }else if(stage===4){
   preferences.reload();preferences.waitForJob();const saved=JSON.parse(preferences.text());
   check(saved.model==="code"&&!("task" in saved)&&!("models" in saved),"task preferences remain: "+JSON.stringify({saved,selected:AssistantService.selectedModel,preferred:AssistantService.preferredModel,error:AssistantService.saveError,ready:AssistantService.preferencesReady}));
   check(drawer.modelPopup.rows.length===2&&drawer.modelPopup.rows[0].id==="daily","retargeted alias search failed");
   check(drawer.modelPopup.width<=drawer.width,"narrow alias picker overflow");
   find(drawer.modelPopup.contentItem,"assistantModelSearch").text="new";
   AssistantService.downloadModel("download-alias");
  }else if(stage===5){
   if(AssistantService.checking)return;
   check(AssistantService.selectedModel==="download-alias"&&!AssistantService.modelAvailable,"alias download selection missing");
   check(AssistantService.selectedDownload.model_name==="new"&&drawer.modelPopup.progress(AssistantService.selectedDownload)===0.25,"alias download progress does not match target");
   const action=find(drawer.modelPopup.contentItem,"assistantModelAction:download-alias");
   if(!action)return;
   check(action.iconName==="pause","alias download cannot pause");action.clicked();
  }else if(stage===6){
   if(AssistantService.checking)return;
   check(AssistantService.selectedDownload.status==="paused"&&!AssistantService.downloading,"alias pause state missing");
   check(AssistantService.draft==="keep my draft","alias controls lost draft");
   drawer.active=false;check(!drawer.modelPopup.visible,"dismissal retained alias picker");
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

    def test_open_app_connects_then_launches_independently_of_a_drawer(self):
        def setup(root):
            (root / 'drawers/assistant/backend.py').write_text(FAKE_BACKEND)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / 'launched.json'
            launcher = root / 'uwsm'
            launcher.write_text(
                '#!/usr/bin/env python3\nimport json,sys,pathlib\n'
                f'pathlib.Path({str(log)!r}).write_text(json.dumps(sys.argv[1:]))\n'
            )
            launcher.chmod(0o755)
            with patch.dict(
                os.environ, PATH=directory + os.pathsep + os.environ['PATH']
            ):
                self.run_qml(
                    """import QtQuick
import Quickshell
import "drawers/assistant"
ShellRoot {
 property int opened:0
 property int ticks:0
 Connections {target:AssistantService;function onAppOpened(){opened++;}}
 Component.onCompleted: AssistantService.openApp()
 Timer {interval:100;repeat:true;running:true;onTriggered:{
  if(opened&&++ticks>=3){
   if(!AssistantService.online||opened!==1)console.error("DISPLAY_FAIL open before connection or duplicate launch");
   else console.log("DISPLAY_PASS");Qt.quit();
  }
 }}
 Timer {interval:4000;running:true;onTriggered:{console.error("DISPLAY_FAIL app timeout",AssistantService.error);Qt.quit();}}
}""",
                    setup,
                )
            self.assertEqual(
                json.loads(log.read_text()),
                ['app', '-t', 'service', '--', 'lemonade-web-app'],
            )

    def test_catalogue_download_pause_resume_and_scoped_memory_release(self):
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
 FloatingWindow {implicitWidth:480;implicitHeight:760;visible:true;color:Theme.background
  Loader {id:header;x:16;y:0;sourceComponent:drawer.headerActions}
  AssistantDrawer {id:drawer;x:16;y:40;width:448;height:704;active:true}
 }
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 function action(){return find(drawer.modelPopup.contentItem,"assistantModelAction:new");}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(++tries>100)throw new Error("timeout "+stage+" "+AssistantService.error);
  if(stage===0){
   if(!AssistantService.online||AssistantService.checking)return;
   AssistantService.draft="keep this draft";AssistantService.chooseModel("code");
   check(AssistantService.draft==="keep this draft","switching model lost draft");
   drawer.modelPopup.open();
  }else if(stage===1){
   check(!find(drawer.modelPopup.contentItem,"assistantModelFilter")&&drawer.modelPopup.rows.map(row=>row.id).join(",")==="code,local,new","picker did not merge and order downloaded models first");
  }else if(stage===2){
   const model=find(drawer.modelPopup.contentItem,"assistantModelRow:new");if(!model)return;
   check(!action().visible&&!!find(drawer.modelPopup.contentItem,"assistantModelIndicator:new"),"undownloaded indicator is an action");
   model.clicked();
   check(AssistantService.selectedModel==="new"&&!AssistantService.downloading&&AssistantService.canSend,"selection downloaded prematurely or disabled first send");
   AssistantService.downloadModel("new");
  }else if(stage===3){
   if(AssistantService.checking)return;
   check(AssistantService.selectedModel==="new"&&AssistantService.downloading&&!AssistantService.modelAvailable,"download selection missing");
   check(drawer.modelPopup.progress(AssistantService.selectedDownload)===0.25,"wrong total download progress");
   drawer.active=false;
   check(AssistantService.downloading&&!drawer.modelPopup.visible,"closing drawer cancelled server download");
   drawer.active=true;
  }else if(stage===4){
   if(AssistantService.checking)return;
   check(AssistantService.downloading,"reconnect lost download");
   drawer.modelPopup.open();
  }else if(stage===5){
   if(!action())return;
   check(action().iconName==="pause","download cannot pause");action().clicked();
  }else if(stage===6){
   if(AssistantService.checking)return;
   check(!AssistantService.downloading&&AssistantService.selectedDownload.status==="paused","pause not reflected");
   const folder=Quickshell.env("DISPLAY_PREVIEW_DIR");
   if(folder)drawer.modelPopup.contentItem.parent.grabToImage(result=>result.saveToFile(folder+"/assistant-models.png"));
   action().clicked();
  }else if(stage===7){
   if(AssistantService.checking)return;
   check(AssistantService.modelAvailable&&!AssistantService.downloading,"resumed download did not become ready");
   check(AssistantService.draft==="keep this draft","download lost draft");
  }else if(stage===8){
   const model=find(drawer.modelPopup.contentItem,"assistantModelRow:new");if(!model)return;
   model.clicked();
   check(!drawer.modelPopup.visible&&AssistantService.selectedModel==="new","installed selection failed");
   AssistantService.chooseModel("local");
   check(AssistantService.canRelease,"loaded idle model cannot release memory");
   find(header,"assistantNew").clicked();
   check(!AssistantService.draft&&!!AssistantService.selectedLoaded,"new chat did not clear the draft while keeping the model loaded");
   AssistantService.draft="keep after unload";
   const release=find(header,"assistantRelease");
   check(release.enabled,"header memory release is unavailable");
   release.clicked();
  }else if(stage===9){
   if(AssistantService.checking)return;
   check(!AssistantService.selectedLoaded&&!AssistantService.canRelease,"release did not follow Lemonade state");
   check(AssistantService.draft==="keep after unload","memory release discarded the draft");
   drawer.width=308;drawer.height=408;drawer.modelPopup.open();
  }else if(stage===10){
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
   check(find(header.item,"assistantOpenApp").enabled&&find(header.item,"assistantOpenApp").iconName==="citrus"&&find(header.item,"assistantServer").text==="Stop Lemonade","header service control missing");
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
                                id='model:new',
                                type='model',
                                model_name='new',
                                status='error',
                                running=False,
                                error='Network unreachable',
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
   action().clicked();
  }else if(stage===2){
   if(AssistantService.checking)return;
   check(!AssistantService.error&&AssistantService.models.find(row=>row.id==="new").downloaded&&!AssistantService.downloads.length,"retry did not restart the download: "+AssistantService.error);
   check(!action().visible&&find(drawer.modelPopup.contentItem,"assistantModelDelete:new").visible,"finished download still offers retry");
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
