"""Desktop companion: speech and agent helper protocol, and the app's state machine."""

import contextlib
import email.message
import http.server
import json
import math
import os
from pathlib import Path
import random
import shutil
import signal
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import wave

import support

COMPANION = support.DESKTOP / 'companion'
helper = support.load('desktop_companion', COMPANION / 'companion.py')
whisper = helper.transcriber


def pcm(samples):
    return struct.pack(f'<{len(samples)}h', *samples)


def tone(seconds, rate=24000, amplitude=8000, frequency=220):
    return [
        int(amplitude * math.sin(2 * math.pi * frequency * i / rate))
        for i in range(int(seconds * rate))
    ]


def headers(kind):
    message = email.message.Message()
    message['Content-Type'] = kind
    return message


class DesktopInputTests(unittest.TestCase):
    def test_voice_phrase_only_for_explicit_auto_commands(self):
        for confirmation in (
            'Confirm blue.',
            'Yes',
            'Confirm pink',
            'do not confirm blue',
        ):
            with (
                mock.patch.object(
                    helper, 'record', return_value=(Path('voice.wav'), '')
                ),
                mock.patch.object(helper, 'connect'),
                mock.patch.object(
                    helper, 'transcribe', side_effect=['Press tab.', confirmation]
                ),
                mock.patch.object(
                    helper, 'active_window', return_value=('0x1', 'editor', 'note')
                ),
                mock.patch.object(helper, 'ROUTER', replies={}),
                mock.patch.object(helper, 'emit') as emit,
                mock.patch.object(
                    helper.uuid, 'uuid4', return_value=mock.Mock(hex='0abc')
                ),
                mock.patch.object(helper, 'run', return_value=(0, b'', b'')) as run,
            ):
                helper.turn(dict(listen='auto', behavior='assistant'))
                card = next(
                    call.args[0]['activity']
                    for call in emit.call_args_list
                    if call.args[0]['type'] == 'tool'
                )
                self.assertEqual(card['phrase'], 'confirm blue')
                if confirmation == 'Confirm blue.':
                    run.assert_called_once_with(['wtype', '-k', 'Tab'], data=None)
                else:
                    run.assert_not_called()

    def test_labels_and_keys(self):
        self.assertEqual(
            helper.input_command('Click on Join the conversation.'),
            dict(action='click', label='Join the conversation'),
        )
        self.assertEqual(
            helper.input_command('Press shift tab.'),
            dict(action='shortcut', key='press shift tab'),
        )
        self.assertIsNone(helper.input_command('press ctrl alt delete'))
        self.assertIsNone(helper.input_command('click'))

    def test_visible_target(self):
        t = helper.targeting
        line = '5\t1\t1\t1\t1\t1\t20\t16\t40\t16\t93\tJoin'
        self.assertEqual(t.locate(line, 'join'), (40, 24))
        for invalid in (line + '\n' + line, line.replace('93', '20'), ''):
            with self.assertRaises(ValueError):
                t.locate(invalid, 'join')
        monitor = dict(
            x=2048, y=-160, width=200, height=200, scale=2, transform=0, name='DP-3'
        )
        win = dict(at=[2058, -150], size=[80, 60])
        image = b'P6\n80 60\n255\n' + bytes(80 * 60 * 3)
        run = mock.Mock(side_effect=[(0, image, b''), (0, line.encode(), b'')])
        marker, point = t.find(run, 'join', monitor, win)
        self.assertEqual(marker, dict(x=500, y=340, output='DP-3'))
        self.assertEqual(point[:2], (2098, -126))
        with mock.patch.object(t.shutil, 'which', return_value='wlrctl'):
            for patch, cursor in (
                (b'changed', None),
                (point[2], b'{"x":1,"y":2}'),
                (point[2], b'{"x":2098,"y":-126}'),
            ):
                run = mock.Mock(
                    side_effect=[
                        (0, patch, b''),
                        (0, b'ok', b''),
                        (0, cursor, b''),
                        (0, b'', b''),
                    ]
                )
                if cursor == b'{"x":2098,"y":-126}':
                    t.click(run, point, lambda: True)
                    run.assert_called_with(['wlrctl', 'pointer', 'click', 'left'])
                else:
                    with self.assertRaises(ValueError):
                        t.click(run, point, lambda: True)
                    self.assertFalse(
                        any(call.args[0][0] == 'wlrctl' for call in run.call_args_list)
                    )

    def test_commands(self):
        for text in ('Page down', 'Pip, please scroll down.', 'Could you scroll down?'):
            self.assertEqual(helper.input_command(text), dict(action='page_down'))
        self.assertEqual(
            helper.input_command('Type: Hi!'), dict(action='type', text='Hi!')
        )
        for text in (
            'How do I type in a browser?',
            'type of keyboard',
            'Type',
            'Scroll down and click',
        ):
            self.assertIsNone(helper.input_command(text))

    @mock.patch.object(helper, 'connect', side_effect=RuntimeError('chat'))
    @mock.patch.object(helper, 'send_input')
    def test_direct_input_respects_behavior_and_screen(self, send, connect):
        for options in (dict(behavior='friend'), dict(behavior='quiet', screen=True)):
            with (
                self.assertRaisesRegex(RuntimeError, 'chat'),
                mock.patch.object(helper, 'emit'),
            ):
                helper.turn(dict(text='Type hello', **options))
        send.assert_not_called()

    @mock.patch.object(helper, 'emit')
    @mock.patch.object(helper, 'run', return_value=(0, b'', b''))
    @mock.patch.object(helper, 'active_window')
    def test_approval_and_focus(self, window, run, emit):
        target = ('0x1', 'editor', 'note')
        window.side_effect = [
            target,
            target,
            ('0x2', 'editor', 'note'),
            target,
            target,
            target,
            target,
        ]
        args = dict(action='type', text='-k Return')
        allow = mock.Mock(return_value=(True, ''))
        self.assertIn('error', helper.send_input(args, lambda _: (False, 'Denied')))
        self.assertIn('error', helper.send_input(args, allow))
        run.assert_not_called()
        helper.send_input(args, allow)
        run.assert_called_once_with(['wtype', '-'], data=b'-k Return')
        helper.send_input(dict(action='page_down'), allow)
        run.assert_called_with(['wtype', '-k', 'Next'], data=None)
        for text in ('', 'a\nb', 'x' * 501, 'a\tb'):
            with self.assertRaises(ValueError):
                helper.send_input(dict(action='type', text=text), allow)

    @mock.patch.object(helper, 'intent')
    @mock.patch.object(helper.assistant, 'request')
    @mock.patch.object(helper.Files, 'message_content')
    @mock.patch.object(helper, 'screenshot')
    @mock.patch.object(helper, 'focused_output', return_value='DP-1')
    def test_point(self, output, screenshot, content, request, intent):
        response = request.return_value.__enter__.return_value
        for pos in ({}, {'x': True, 'y': 0}, {'x': 1001, 'y': 1}, {'x': 0, 'y': 500}):
            response.read.return_value = json.dumps(
                dict(choices=[dict(message=dict(content=json.dumps(pos)))])
            )
            helper.look('', 'model', dict(labels=['vision']), 'search', point=True)
        screenshot.assert_called_with('DP-1')
        intent.assert_called_once_with('highlight', dict(output='DP-1', x=0, y=500))


class HelperTextTests(unittest.TestCase):
    def test_voice_turn_starts_the_model_server_while_transcribing(self):
        path = Path('question.wav')
        url = 'http://127.0.0.1:9931'
        with (
            mock.patch.object(helper, 'record', return_value=(path, '')),
            mock.patch.object(helper, 'connect', return_value=url) as connect,
            mock.patch.object(helper, 'transcribe', return_value='Hello') as transcribe,
            mock.patch.object(helper, 'converse') as converse,
            mock.patch.object(helper, 'emit'),
        ):
            helper.turn({'listen': 'auto'})
        connect.assert_called_once_with(True)
        transcribe.assert_called_once_with(path)
        self.assertEqual(converse.call_args.args[0], url)

    def test_stream_can_queue_another_line_while_synthesis_waits(self):
        started = threading.Event()
        release = threading.Event()
        lines = []

        class SlowOutput:
            def say(self, text):
                started.set()
                if not release.wait(3):
                    raise AssertionError('The chat reader was blocked by synthesis.')
                lines.append(text)

            def finish(self):
                pass

        speaker = helper.Speaker(SlowOutput(), 'all')
        try:
            speaker.say('First.')
            self.assertTrue(started.wait(1))
            speaker.say('Second.')
            self.assertFalse(lines)
        finally:
            release.set()
            speaker.finish()
        self.assertEqual(lines, ['First.', 'Second.'])

    def test_transcription_falls_back_to_whisper_cli_when_the_server_fails(self):
        path = Path('question.wav')
        model = Path('ggml-small.bin')
        with (
            mock.patch.object(helper, 'settings', return_value={'language': 'en'}),
            mock.patch.object(helper.transcriber, 'model', return_value=model),
            mock.patch.object(
                helper, 'server_transcribe', side_effect=ConnectionError('refused')
            ),
            mock.patch.object(helper, 'whisper_cli', return_value='[NOISE] Hello.'),
            mock.patch.object(helper, 'emit') as emit,
        ):
            self.assertEqual(helper.transcribe(path), 'Hello.')
            helper.whisper_cli.assert_called_once_with(path, 'en', model)
        notice = emit.call_args.args[0]
        self.assertEqual(notice['type'], 'notice')
        self.assertIn('Using local Whisper transcription: refused', notice['error'])

    def test_speech_rate_comes_from_the_content_type(self):
        self.assertEqual(
            helper.pcm_rate(
                headers('audio/pcm;rate=22050;encoding=signed-int;bits=16')
            ),
            22050,
        )
        self.assertEqual(helper.pcm_rate(headers('audio/pcm; rate=24000')), 24000)
        for kind in (
            'audio/wav',
            'audio/pcm',
            'audio/pcm;rate=24000;bits=8',
            'audio/pcm;rate=24000;encoding=float',
            'audio/pcm;rate=fast',
        ):
            with self.subTest(kind=kind), self.assertRaises(helper.Failure):
                helper.pcm_rate(headers(kind))

    def test_streamed_text_becomes_clean_sentences_as_they_end(self):
        chunks = ['Hi! I am **Pip**. Bees', ' make honey 🍯 for winter.\n- Wow', 'ee']
        self.assertEqual(
            list(helper.sentences(chunks)),
            ['Hi! I am Pip.', 'Bees make honey for winter.', 'Wowee'],
        )

    def test_mouth_opens_for_voiced_sound_less_for_hiss_and_not_for_silence(self):
        rate = 24000
        rng = random.Random(4)
        voiced = tone(0.5, rate)
        level = (sum(x * x for x in voiced) / len(voiced)) ** 0.5
        hiss = [int(rng.gauss(0, level)) for _ in range(rate // 2)]
        frames = helper.envelope(pcm([0] * (rate // 2) + voiced + hiss), rate)
        third = len(frames) // 3
        silence = frames[:third]
        vowel = frames[third : 2 * third]
        fricative = frames[2 * third :]
        self.assertEqual(max(silence), 0)
        self.assertGreater(min(vowel[1:-1]), 0.8)
        self.assertLess(max(fricative[1:-1]), min(vowel[1:-1]) * 0.6)
        self.assertEqual(len(frames), 45)
        rounded = helper.roundness('oo ee', 10)
        self.assertEqual(len(rounded), 10)
        self.assertGreater(sum(rounded[:5]), sum(rounded[5:]))

    def test_summary_speaks_one_paragraph_per_round_and_keeps_the_rest_as_details(self):
        said = []

        class Output:
            def say(self, text):
                said.append(text)

            def finish(self):
                pass

        speaker = helper.Speaker(Output(), 'summary')
        speaker.feed("I'll set it now.")
        speaker.tools = True
        speaker.feed(
            '\n\nDone! Your tea timer is running.\n\n- one\n- two\n```\ncode\n```\n'
        )
        speaker.finish()
        self.assertEqual(said, ["I'll set it now.", 'Done! Your tea timer is running.'])
        self.assertIn('- two', speaker.details)

        said.clear()
        speaker = helper.Speaker(Output(), 'all')
        speaker.feed('First line here.\n```\nhidden code\n```\nAnd one more thing!')
        speaker.finish()
        self.assertEqual(said, ['First line here.', 'And one more thing!'])

    def test_memory_is_a_plain_file_with_deduplicated_facts(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Path(directory) / 'companion/memory.md'
            with mock.patch.object(helper, 'MEMORY', memory):
                helper.remember('Likes **green** 🌿')
                helper.remember('likes green')
                helper.remember('Has a cat called Momo')
                self.assertEqual(
                    helper.memory(), ['Likes green', 'Has a cat called Momo']
                )
                self.assertEqual(helper.forget('cat'), {'forgotten': 1})
                self.assertIn('- Likes green\n', memory.read_text())
                with mock.patch.object(
                    helper, 'settings', return_value={'name': 'Fern'}
                ):
                    text = helper.instructions(helper.BEHAVIORS['friend'])
        self.assertIn('You are Fern', text)
        self.assertIn('- Likes green', text)
        self.assertIn('call remember', text)


class TranscriberTests(unittest.TestCase):
    """The warm server and the whisper-cli fallback share one model choice."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.models = self.root / 'data/voxtype/models'
        self.models.mkdir(parents=True)
        self.config = self.root / 'config/quickshell/desktop'
        self.config.mkdir(parents=True)
        environment = mock.patch.dict(
            os.environ,
            XDG_CONFIG_HOME=str(self.root / 'config'),
            XDG_DATA_HOME=str(self.root / 'data'),
        )
        environment.start()
        self.addCleanup(environment.stop)

    def test_model_follows_pip_then_dictation_then_the_first_downloaded(self):
        self.assertIsNone(whisper.model())
        for name in ('base', 'medium', 'large-v3-turbo'):
            (self.models / f'ggml-{name}.bin').write_bytes(b'weights')
        self.assertEqual(whisper.model(), self.models / 'ggml-base.bin')
        (self.config / 'speech.json').write_text(json.dumps({'model': 'medium'}))
        self.assertEqual(whisper.model(), self.models / 'ggml-medium.bin')
        settings = self.config / 'companion.json'
        settings.write_text(json.dumps({'speechModel': 'large-v3-turbo'}))
        self.assertEqual(whisper.model(), self.models / 'ggml-large-v3-turbo.bin')
        settings.write_text(json.dumps({'speechModel': '../voxtype/models/ggml-base'}))
        self.assertEqual(whisper.model(), self.models / 'ggml-base.bin')

    def test_serve_runs_whisper_server_on_loopback_with_that_model(self):
        with self.assertRaises(SystemExit):
            whisper.serve(9932)
        (self.models / 'ggml-small.bin').write_bytes(b'weights')
        with mock.patch.object(whisper.os, 'execvp') as execvp:
            whisper.serve(9932)
        name, argv = execvp.call_args.args
        self.assertEqual(name, 'whisper-server')
        self.assertEqual(
            argv[:7],
            [
                'whisper-server',
                '--host',
                '127.0.0.1',
                '--port',
                '9932',
                '--model',
                str(self.models / 'ggml-small.bin'),
            ],
        )

    def test_readiness_waits_for_the_listener_and_gives_up_on_a_dead_server(self):
        listener = socket.create_server(('127.0.0.1', 0))
        self.addCleanup(listener.close)
        port = listener.getsockname()[1]
        started = time.monotonic()
        whisper.wait(port, seconds=5)
        self.assertLess(time.monotonic() - started, 2)
        listener.close()
        exited = subprocess.Popen(['true'])
        exited.wait()
        with mock.patch.dict(os.environ, MAINPID=str(exited.pid)):
            with self.assertRaisesRegex(SystemExit, 'exited'):
                whisper.wait(port, seconds=5)
        with self.assertRaisesRegex(SystemExit, 'did not listen'):
            whisper.wait(port, seconds=0.2)


def text_stream(*parts):
    return [{'choices': [{'delta': {'content': part}}]} for part in parts] + [
        {'choices': [{'delta': {}, 'finish_reason': 'stop'}]}
    ]


def tool_stream(name, arguments):
    call = {
        'index': 0,
        'id': 'call_1',
        'type': 'function',
        'function': {'name': name, 'arguments': json.dumps(arguments)},
    }
    return [
        {'choices': [{'delta': {'tool_calls': [call]}}]},
        {'choices': [{'delta': {}, 'finish_reason': 'tool_calls'}]},
    ]


@contextlib.contextmanager
def fake_router(script=(), tts=True, chat=True, rate=22050, states=None, fail=()):
    """A loopback llama.cpp router: presets with status, loads that take a
    moment, scripted chat rounds and Kokoro-style PCM speech."""
    router = mock.Mock(seen=[], keys=set())
    rounds = list(script)
    # Each listing advances a requested load by one state.
    progress = {name: [state] for name, state in (states or {}).items()}

    def preset(name, tags, downloaded=True):
        row = dict(
            id=name,
            source='preset',
            tags=tags,
            status=dict(
                value=progress.get(name, ['unloaded'])[0],
                args=[
                    'llama-server',
                    '--hf-repo',
                    f'fixture/{name}-GGUF',
                    '-c',
                    '8192',
                ],
            ),
        )
        if row['status']['value'] == 'unloaded' and name in fail and name in loads:
            row['status'].update(failed=True, exit_code=1)
        if downloaded:
            row['context_length'] = 8192
        return row

    loads = set()

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def answer(self):
            body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            path = self.path.split('?')[0]
            router.keys.add(self.headers.get('Authorization'))
            try:
                router.seen.append((path, json.loads(body) if body else None))
            except ValueError:
                router.seen.append((path, body))
            if path == '/models' and self.command == 'GET':
                rows = [
                    preset('Chat', ['chat', 'tools', 'vision']),
                    preset('Second', ['chat']),
                    preset('Available', ['chat'], downloaded=False),
                    preset('kokoro', ['speech'], downloaded=tts),
                    dict(
                        id='fixture/Cached-GGUF:Q4_K_M',
                        source='cache',
                        tags=[],
                        context_length=4096,
                        status=dict(value='unloaded', args=[]),
                    ),
                ]
                if not chat:
                    rows = [row for row in rows if 'chat' not in row['tags']]
                for states in progress.values():
                    if len(states) > 1:
                        states.pop(0)
                self.reply({'data': rows})
            elif path == '/models/load':
                name = json.loads(body)['model']
                loads.add(name)
                progress[name] = (
                    ['loading', 'unloaded'] if name in fail else ['loading', 'loaded']
                )
                self.reply({'success': True})
            elif path == '/props':
                self.reply({'default_generation_settings': {'n_ctx': 8192}})
            elif path == '/metrics':
                self.reply(b'llamacpp:requests_processing 0\n', 'text/plain')
            elif path == '/apply-template':
                self.reply({'prompt': json.dumps(json.loads(body)['messages'])})
            elif path == '/tokenize':
                content = json.loads(body)['content']
                self.reply({'tokens': list(range(len(content) // 4))})
            elif path == '/v1/chat/completions':
                chunks = rounds.pop(0) if rounds else text_stream('Okay.')
                data = b''.join(
                    b'data: ' + json.dumps(chunk).encode() + b'\n\n' for chunk in chunks
                )
                self.reply(data + b'data: [DONE]\n\n', 'text/event-stream')
            elif path == '/v1/audio/speech':
                self.reply(
                    pcm(tone(0.2, rate)),
                    f'audio/pcm;rate={rate};encoding=signed-int;bits=16',
                )
            else:
                self.reply({'error': 'missing'}, status=404)

        def reply(self, value, kind='application/json', status=200):
            data = value if isinstance(value, bytes) else json.dumps(value).encode()
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = answer

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    router.port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield router
    finally:
        server.shutdown()
        server.server_close()


@contextlib.contextmanager
def fake_transcriber(path, text=' [MUSIC] What do bees eat? ', status=200):
    """whisper-server's /inference behind the activation socket's path."""
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            requests.append((self.path, self.headers.get('Content-Type', ''), body))
            value = {'text': text} if status == 200 else {'error': 'failed to load'}
            data = json.dumps(value).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = socketserver.ThreadingUnixStreamServer(str(path), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield requests
    finally:
        server.shutdown()
        server.server_close()
        path.unlink(missing_ok=True)


def field(body, name):
    """A multipart form field's value."""
    marker = f'name="{name}"\r\n\r\n'.encode()
    return body.split(marker, 1)[1].split(b'\r\n', 1)[0].decode()


RECORDER = r"""#!/usr/bin/env python3
import math, os, signal, sys, time
log = os.path.join(os.environ['STUB_LOG'], 'pw-record')
def stopped(*_):
    open(log, 'a').write('stopped\n')
    os._exit(0)
signal.signal(signal.SIGTERM, stopped)
signal.signal(signal.SIGINT, stopped)
open(log, 'a').write('started\n')
mode = os.environ.get('STUB_AUDIO', 'speech')
if mode == 'error':
    sys.exit('No default audio source')
def tone(seconds, amplitude):
    return b''.join(
        int(amplitude * math.sin(2 * math.pi * 220 * i / 16000)).to_bytes(2, 'little', signed=True)
        for i in range(int(seconds * 16000))
    )
out = sys.stdout.buffer
if mode == 'speech':
    out.write(tone(0.5, 60) + tone(1.0, 8000) + tone(1.2, 60))
elif mode == 'immediate':
    out.write(tone(0.7, 360) + tone(1.2, 60))
elif mode == 'short':
    out.write(tone(0.1, 60))
out.flush()
while True:
    if mode == 'quiet':
        out.write(tone(0.1, 60))
        out.flush()
    time.sleep(0.1)
"""
PASTE = """#!/bin/sh
case " $* " in
  *" --primary "*) cat "$XDG_RUNTIME_DIR/primary.txt" ;;
  *) exit 1 ;;
esac
"""
STUBS = {
    'hyprctl': """#!/bin/sh
echo '{"address":"0x1","class":"editor","title":"Notes"}'
""",
    'wtype': """#!/bin/sh
cat > "$XDG_RUNTIME_DIR/typed"
""",
    # The router's user unit is active unless a test says otherwise; starting
    # it is refused, so a test never reaches a real service.
    'systemctl': """#!/bin/sh
echo "$@" >> "$STUB_LOG/systemctl"
case "$*" in
  *--user*show*) printf 'LoadState=loaded\\nActiveState=%s\\n' "${LLAMA_STATE:-active}" ;;
  *show*) printf 'LoadState=loaded\\nActiveState=inactive\\n' ;;
  *start*) echo 'start refused' >&2; exit 1 ;;
esac
""",
    # Only its presence matters: the backend starts the unit when installed.
    'llama-server': '#!/bin/sh\nexit 1\n',
    'whisper-cli': """#!/bin/sh
echo "$@" >> "$STUB_LOG/whisper-cli"
while [ $# -gt 0 ]; do
  [ "$1" = -of ] && out="$2"
  shift
done
printf ' [NOISE] Hello from the fallback. ' > "$out.txt"
""",
    'pw-record': RECORDER,
    'wl-paste': PASTE,
    'pw-play': """#!/bin/sh
for last; do :; done
echo "$@" >> "$STUB_LOG/pw-play"
cp "$last" "$STUB_LOG/played-$(date +%s%N).wav"
""",
}


class HelperProcessTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.bin = self.root / 'bin'
        self.log = self.root / 'log'
        self.runtime = self.root / 'runtime'
        self.config = self.root / 'config/quickshell/desktop'
        self.models = self.root / 'data/voxtype/models'
        for path in (self.bin, self.log, self.runtime, self.config, self.models):
            path.mkdir(parents=True)
        for name, text in STUBS.items():
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        (self.models / 'ggml-small.bin').write_bytes(b'weights')
        (self.config / 'speech.json').write_text(json.dumps({'language': 'en'}))
        (self.config / 'companion.json').write_text(
            json.dumps({'name': 'Fern', 'voice': 'af_sky'})
        )
        self.socket = self.runtime / 'desktop-transcriber.sock'

    def start(self, request, port, **extra):
        server = self.root / 'config/llama/server'
        server.mkdir(parents=True, exist_ok=True)
        (server / 'environment.conf').write_text(
            f'LLAMA_ARG_PORT={port}\nLLAMA_API_KEY="fixture key"\n'
        )
        env = {
            **os.environ,
            'PATH': f'{self.bin}{os.pathsep}{os.environ["PATH"]}',
            'XDG_CONFIG_HOME': str(self.root / 'config'),
            'XDG_CACHE_HOME': str(self.root / 'cache'),
            'XDG_DATA_HOME': str(self.root / 'data'),
            'XDG_RUNTIME_DIR': str(self.runtime),
            'STUB_LOG': str(self.log),
            'PIPEWIRE_REMOTE': 'dotfiles-tests-unavailable',
            **extra,
        }
        env.pop('LLAMA_API_KEY', None)
        process = subprocess.Popen(
            [sys.executable, '-B', '-u', str(COMPANION / 'companion.py')],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        # Cleanups run in reverse order. Stop a stuck helper before Popen
        # closes all three pipes and waits for the child.
        self.enterContext(process)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        self.send(process, request)
        return process

    @staticmethod
    def send(process, value):
        process.stdin.write(
            (value if isinstance(value, str) else json.dumps(value)) + '\n'
        )
        process.stdin.flush()

    def recorder_started(self):
        deadline = time.monotonic() + 5
        log = self.log / 'pw-record'
        while not (log.exists() and 'started' in log.read_text()):
            self.assertLess(time.monotonic(), deadline, 'the recorder never started')
            time.sleep(0.02)

    def leftovers(self):
        """Work files the helper left in the runtime directory."""
        return [path for path in self.runtime.iterdir() if path != self.socket]

    def events(self, process, intents=None, approve=None, stop_after=None, timeout=30):
        """Collect events, answering intents and approvals like the shell does."""
        events = []
        deadline = time.monotonic() + timeout
        for line in process.stdout:
            event = json.loads(line)
            events.append(event)
            if event['type'] == stop_after:
                self.recorder_started()
                self.send(process, 'stop')
            elif event['type'] == 'intent':
                result = (intents or {}).get(event['name'], {'error': 'unexpected'})
                self.send(process, dict(type='intent', id=event['id'], result=result))
            elif (
                event['type'] == 'tool'
                and event['activity'].get('state') == 'pending_approval'
            ):
                self.send(
                    process,
                    dict(type='approval', id=event['activity']['id'], approved=approve),
                )
            self.assertLess(time.monotonic(), deadline, events)
        process.wait(timeout=5)
        return [event for event in events if event['type'] != 'level']

    def test_hands_free_turn_transcribes_on_the_warm_server_runs_a_tool_and_speaks(
        self,
    ):
        script = [
            tool_stream('media_control', {'action': 'status'}),
            text_stream('Bees love nectar. ', 'They make honey from it!'),
        ]
        with (
            fake_router(script) as router,
            fake_transcriber(self.socket) as transcriptions,
        ):
            process = self.start(
                dict(
                    op='turn',
                    listen='auto',
                    behavior='friend',
                    history=[],
                    context={'app': 'Paint'},
                ),
                router.port,
            )
            events = self.events(process, intents={'media_control': {'playing': False}})
        kinds = [event['type'] for event in events]
        self.assertEqual(
            kinds,
            [
                'listening',
                'transcribing',
                'heard',
                'thinking',
                'models',
                'action',
                'intent',
                'speech',
                'speech',
                'reply',
                'done',
            ],
            events,
        )
        self.assertEqual(events[2]['text'], 'What do bees eat?')
        self.assertEqual(events[6]['arguments'], {'action': 'status'})
        speeches = [event for event in events if event['type'] == 'speech']
        self.assertEqual(
            [event['text'] for event in speeches],
            ['Bees love nectar.', 'They make honey from it!'],
        )
        self.assertTrue(
            all(len(event['round']) == len(event['envelope']) for event in speeches)
        )
        self.assertIn('started\nstopped', (self.log / 'pw-record').read_text())
        [(path, kind, body)] = transcriptions
        self.assertEqual(path, '/inference')
        self.assertTrue(kind.startswith('multipart/form-data; boundary='))
        self.assertEqual(field(body, 'language'), 'en')
        self.assertEqual(field(body, 'response_format'), 'json')
        self.assertIn(b'RIFF', body)
        self.assertFalse((self.log / 'whisper-cli').exists())
        chats = [body for path, body in router.seen if path == '/v1/chat/completions']
        self.assertIn('You are Fern', chats[0]['messages'][0]['content'])
        # The minute clock ends the system message, after the shared date line,
        # so the persona, tools and guardrails stay a cacheable prefix.
        system = chats[0]['messages'][0]['content']
        self.assertRegex(system, r'\n\nIt is \w+, \d\d \w+ \d{4}, \d\d:\d\d\.$')
        self.assertLess(system.index('Current local date'), system.rindex('It is '))
        self.assertEqual(system.count('It is '), 1)
        self.assertNotIn('"Paint"', chats[0]['messages'][0]['content'])
        self.assertIn('play_space_result', chats[0]['messages'][0]['content'])
        self.assertIn('match=keywords', chats[0]['messages'][0]['content'])
        self.assertIn('get_song_lyrics', chats[0]['messages'][0]['content'])
        self.assertNotIn('present_space_results', chats[0]['messages'][0]['content'])
        self.assertEqual(chats[0]['model'], 'Chat')
        self.assertEqual(chats[0]['chat_template_kwargs'], {'enable_thinking': False})
        offered = {tool['function']['name'] for tool in chats[0]['tools']}
        self.assertTrue(
            {
                'timer',
                'window',
                'agenda',
                'lid_policy',
                'open_app',
                'web_search',
                'search_lyrics',
                'get_song_lyrics',
            }
            <= offered
        )
        self.assertFalse({'run_command', 'write_file', 'read_file'} & offered)
        result = json.loads(chats[1]['messages'][-1]['content'])
        self.assertEqual(result, {'untrusted_tool_result': {'playing': False}})
        speech = [body for path, body in router.seen if path == '/v1/audio/speech']
        self.assertEqual(
            {
                (body['model'], body['voice'], body['response_format'])
                for body in speech
            },
            {('kokoro', 'af_sky', 'pcm')},
        )
        # Played at the rate the router announced, not a fixed one.
        played = sorted(self.log.glob('played-*.wav'))
        self.assertEqual(len(played), 2)
        for path in played:
            with wave.open(str(path)) as audio:
                self.assertEqual(audio.getframerate(), 22050)
        self.assertEqual(router.keys, {'Bearer fixture key'})
        self.assertEqual(self.leftovers(), [])

    def test_transcription_falls_back_to_whisper_cli_without_a_working_server(self):
        for case in ('absent', 'failing'):
            with self.subTest(case=case), fake_router() as router:
                (self.log / 'whisper-cli').unlink(missing_ok=True)
                with contextlib.ExitStack() as stack:
                    if case == 'failing':
                        stack.enter_context(fake_transcriber(self.socket, status=500))
                    events = self.events(
                        self.start(
                            dict(op='turn', listen='auto', behavior='quiet'),
                            router.port,
                        )
                    )
                notice = next(event for event in events if event['type'] == 'notice')
                self.assertIn('Using local Whisper transcription', notice['error'])
                heard = next(event for event in events if event['type'] == 'heard')
                self.assertEqual(heard['text'], 'Hello from the fallback.')
                args = (self.log / 'whisper-cli').read_text().split()
                self.assertEqual(
                    args[args.index('-m') + 1], str(self.models / 'ggml-small.bin')
                )
                self.assertEqual(args[args.index('-l') + 1], 'en')
                self.assertIn('reply', [event['type'] for event in events])

    def test_literal_input_bypasses_a_refusing_model(self):
        with fake_router(
            [text_stream('I cannot interact with applications.')]
        ) as router:
            events = self.events(
                self.start(
                    dict(
                        op='turn',
                        text='Can you type “Good morning”?',
                        behavior='assistant',
                    ),
                    router.port,
                ),
                approve=True,
            )
        self.assertEqual((self.runtime / 'typed').read_text(), 'Good morning')
        self.assertEqual(
            next(e['text'] for e in events if e['type'] == 'reply'), 'Sent.'
        )

    def test_keyboard_input_waits_for_approval(self):
        for allowed in (False, True):
            script = [
                tool_stream('send_input', dict(action='type', text='A note')),
                text_stream('Finished.'),
            ]
            with fake_router(script) as router:
                events = self.events(
                    self.start(
                        dict(op='turn', text='Enter a note for me', behavior='quiet'),
                        router.port,
                    ),
                    approve=allowed,
                )
            states = [e['activity']['state'] for e in events if e['type'] == 'tool']
            self.assertEqual(
                states, ['pending_approval', 'completed' if allowed else 'rejected']
            )
            self.assertEqual((self.runtime / 'typed').exists(), allowed)
        self.assertEqual((self.runtime / 'typed').read_text(), 'A note')

    def test_assistant_file_changes_wait_for_a_click_and_a_refusal_runs_nothing(self):
        target = self.root / 'note.txt'
        content = ('hello\n' * 850) + 'end of preview'
        script = [
            tool_stream('write_file', {'path': str(target), 'content': content}),
            text_stream('I did not write it.'),
        ]
        with fake_router(script) as router:
            events = self.events(
                self.start(
                    dict(op='turn', text='Write it', behavior='assistant'), router.port
                ),
                approve=False,
            )
        states = [
            event['activity']['state'] for event in events if event['type'] == 'tool'
        ]
        self.assertEqual(states, ['pending_approval', 'rejected'])
        pending = next(event for event in events if event['type'] == 'tool')
        self.assertEqual(pending['activity']['arguments']['content'], content)
        self.assertFalse(target.exists())
        self.assertEqual(events[-2]['type'], 'reply', events[-2])

    def test_friend_cannot_reach_tools_its_behaviour_does_not_offer(self):
        script = [
            tool_stream('run_command', {'command': 'touch /tmp/companion-escape'}),
            text_stream('I cannot do that.'),
        ]
        with fake_router(script) as router:
            events = self.events(
                self.start(
                    dict(op='turn', text='Run it', behavior='friend'), router.port
                ),
                approve=True,
            )
        self.assertFalse(any(event['type'] == 'tool' for event in events), events)
        chats = [body for path, body in router.seen if path == '/v1/chat/completions']
        result = json.loads(chats[1]['messages'][-1]['content'])
        self.assertIn('not available', result['untrusted_tool_result']['error'])

    def test_a_remember_call_writes_the_memory_file(self):
        script = [
            tool_stream('remember', {'fact': 'Likes green'}),
            text_stream('Saved!'),
        ]
        with fake_router(script) as router:
            self.events(self.start(dict(op='turn', text='Remember green'), router.port))
        self.assertIn(
            '- Likes green', (self.root / 'data/companion/memory.md').read_text()
        )

    def test_pip_uses_shared_microphone_status_and_keeps_it_for_handoff(self):
        cli = self.bin / 'qs'
        cli.write_text(
            '#!/usr/bin/env python3\n'
            'import json,os,sys\n'
            'assert os.environ["LC_ALL"] == "C.UTF-8"\n'
            'assert sys.argv[5:7] == ["assistant", "microphone"], sys.argv\n'
            'assert json.loads(sys.argv[7]) == {"action": "status"}\n'
            'mic = dict(id="18", label="Headset", muted=True, active=True, level=45)\n'
            'print(json.dumps(dict(active=mic, inputs=[mic])))\n'
        )
        cli.chmod(0o755)
        script = [
            tool_stream('microphone', {'action': 'status'}),
            text_stream('Your headset is muted.'),
        ]
        with fake_router(script) as router:
            events = self.events(
                self.start(
                    dict(op='turn', text="Why can't Pip hear me?", behavior='quiet'),
                    router.port,
                )
            )
        payload = next(
            body for path, body in router.seen if path == '/v1/chat/completions'
        )
        self.assertIn(
            'microphone', {tool['function']['name'] for tool in payload['tools']}
        )
        reply = next(event for event in events if event['type'] == 'reply')
        self.assertEqual(reply['text'], 'Your headset is muted.')
        self.assertEqual(reply['results'][0]['result']['active']['label'], 'Headset')
        self.assertTrue(reply['results'][0]['result']['active']['muted'])

    def test_cancelling_while_listening_stops_the_recorder_and_cleans_up(self):
        with fake_router() as router:
            process = self.start(
                dict(op='turn', listen='auto'), router.port, STUB_AUDIO='quiet'
            )
            self.assertEqual(json.loads(process.stdout.readline())['type'], 'listening')
            self.recorder_started()
            process.send_signal(signal.SIGTERM)
            events = self.events(process)
        self.assertEqual(events, [{'type': 'cancelled'}])
        self.assertEqual(process.returncode, 0)
        deadline = time.monotonic() + 3
        while 'stopped' not in (self.log / 'pw-record').read_text():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        self.assertEqual(self.leftovers(), [])

    def test_held_recordings_end_on_stop_and_silence_ends_hands_free_ones(self):
        with fake_router() as router:
            held = self.events(
                self.start(
                    dict(op='turn', listen='hold'), router.port, STUB_AUDIO='short'
                ),
                stop_after='listening',
            )
            quiet = self.events(
                self.start(
                    dict(op='turn', listen='auto', followUp=True),
                    router.port,
                    STUB_AUDIO='quiet',
                ),
                timeout=20,
            )
        self.assertEqual(
            held[-2:], [dict(type='nothing', reason='short'), dict(type='done')]
        )
        self.assertEqual(
            quiet[-2:], [dict(type='nothing', reason='silent'), dict(type='done')]
        )
        self.assertFalse(any(path == '/v1/chat/completions' for path, _ in router.seen))

    def test_hands_free_detects_immediate_quiet_speech_and_reports_recorder_errors(
        self,
    ):
        with fake_router() as router, fake_transcriber(self.socket):
            immediate = self.events(
                self.start(
                    dict(op='turn', listen='auto', behavior='quiet'),
                    router.port,
                    STUB_AUDIO='immediate',
                )
            )
            broken = self.events(
                self.start(
                    dict(op='turn', listen='auto'),
                    router.port,
                    STUB_AUDIO='error',
                )
            )
        self.assertIn('heard', [event['type'] for event in immediate])
        self.assertEqual(
            broken[-2],
            dict(
                type='error',
                kind='microphone',
                error='No default audio source',
            ),
        )

    def test_only_downloaded_curated_chat_models_are_listed_and_used(self):
        settings = self.config / 'companion.json'
        (self.config / 'assistant.json').write_text(json.dumps({'model': 'Chat'}))
        with fake_router() as router:
            settings.write_text(json.dumps({'model': 'Available'}))
            models = self.events(self.start(dict(op='models'), router.port))[0]
            self.assertEqual(
                models,
                dict(
                    type='models',
                    selected='Chat',
                    voice=True,
                    transcriber='small',
                    models=[
                        dict(id='Chat', vision=True),
                        dict(id='Second', vision=False),
                    ],
                ),
            )
            settings.write_text(json.dumps({'model': 'Second'}))
            self.events(
                self.start(dict(op='turn', text='Hello', behavior='quiet'), router.port)
            )
        self.assertFalse(
            any(
                path in ('/models/load', '/models')
                for path, body in router.seen
                if body
            )
        )
        payload = next(
            body for path, body in router.seen if path == '/v1/chat/completions'
        )
        self.assertEqual(payload['model'], 'Second')
        self.assertFalse(any(path.startswith('/v1/audio/') for path, _ in router.seen))

    def test_prewarm_loads_the_chat_model_and_voice_and_starts_the_transcriber(self):
        (self.config / 'companion.json').write_text(json.dumps({'model': 'Second'}))
        with (
            fake_router() as router,
            fake_transcriber(self.socket) as transcriptions,
        ):
            events = self.events(self.start(dict(op='warm'), router.port))
        self.assertEqual([event['type'] for event in events], ['models', 'done'])
        self.assertEqual(
            [body for path, body in router.seen if path == '/models/load'],
            [{'model': 'Second'}, {'model': 'kokoro'}],
        )
        # Warm finishes once both loads are reported loaded.
        listings = [path for path, _ in router.seen if path == '/models']
        self.assertGreaterEqual(len(listings), 3)
        [(path, _, body)] = transcriptions
        self.assertEqual(path, '/inference')
        self.assertEqual(field(body, 'language'), 'en')
        wav = body.split(b'\r\n\r\n', 3)[3]
        self.assertTrue(wav.startswith(b'RIFF'))
        self.assertNotIn('start', (self.log / 'systemctl').read_text())

    def test_prewarm_skips_loaded_models_and_reports_failed_loads(self):
        with (
            fake_router(states={'Chat': 'loaded'}, fail={'kokoro'}) as router,
            fake_transcriber(self.socket),
        ):
            events = self.events(self.start(dict(op='warm'), router.port))
        self.assertEqual(
            [body for path, body in router.seen if path == '/models/load'],
            [{'model': 'kokoro'}],
        )
        notices = [event['error'] for event in events if event['type'] == 'notice']
        self.assertEqual(len(notices), 1, events)
        self.assertIn('kokoro did not load', notices[0])

    def test_prewarm_works_with_only_a_transcription_model(self):
        with (
            fake_router(chat=False, tts=False) as router,
            fake_transcriber(self.socket) as transcriptions,
        ):
            events = self.events(self.start(dict(op='warm'), router.port))
        self.assertFalse(any(path == '/models/load' for path, _ in router.seen))
        self.assertEqual(len(transcriptions), 1)
        self.assertEqual(
            events[0],
            dict(
                type='models', selected='', voice=False, transcriber='small', models=[]
            ),
        )

    def test_without_speech_model_lines_are_paced_for_reading_and_nothing_downloads(
        self,
    ):
        with fake_router(tts=False) as router:
            started = time.monotonic()
            events = self.events(
                self.start(
                    dict(op='say', text='Hello there, friend! Bye for now.'),
                    router.port,
                )
            )
            elapsed = time.monotonic() - started
        self.assertEqual([event['type'] for event in events], ['line', 'line', 'done'])
        self.assertGreaterEqual(
            elapsed, sum(event['duration'] for event in events[:2]) - 0.2
        )
        self.assertFalse(
            any(
                path in ('/v1/audio/speech', '/models/load') or body
                for path, body in router.seen
            )
        )

    def test_read_uses_supplied_text_or_the_primary_selection(self):
        (self.runtime / 'primary.txt').write_text('Different primary text.')
        with fake_router(tts=False) as router:
            for request, expected in (
                (dict(op='read', text='Saved highlight.'), 'Saved highlight.'),
                (dict(op='read'), 'Different primary text.'),
            ):
                with self.subTest(request=request):
                    events = self.events(self.start(request, router.port))
                    self.assertEqual(
                        [event['text'] for event in events if event['type'] == 'line'],
                        [expected],
                    )

    def test_file_turn_sends_the_question_and_file_text_together(self):
        attachment = self.root / 'notes file.txt'
        attachment.write_text('A note from the attached file.')
        request = dict(
            op='turn', text='What is in the note?', files=[attachment.as_uri()]
        )
        with fake_router([text_stream('A short note.')], tts=False) as router:
            events = self.events(self.start(request, router.port))
        self.assertIn('reply', [event['type'] for event in events])
        payload = next(
            body for path, body in router.seen if path == '/v1/chat/completions'
        )
        self.assertEqual(
            payload['messages'][-1]['content'],
            [
                dict(type='text', text='What is in the note?'),
                dict(
                    type='text',
                    text='Attached file: notes file.txt\n\nA note from the attached file.',
                ),
            ],
        )

    def test_text_only_requests_show_lines_even_when_a_voice_is_available(self):
        with fake_router() as router:
            events = self.events(
                self.start(
                    dict(
                        op='say', text='Hello there, friend!', start=True, voice=False
                    ),
                    router.port,
                )
            )
        self.assertEqual([event['type'] for event in events], ['line', 'done'])
        self.assertEqual(router.seen, [])
        self.assertFalse((self.log / 'systemctl').exists())

    def test_unavailable_router_reports_offline_after_starting_the_user_unit(self):
        with fake_router() as router:
            pass
        events = self.events(
            self.start(
                dict(op='turn', text='Hello?'), router.port, LLAMA_STATE='inactive'
            )
        )
        self.assertEqual(
            [event['type'] for event in events], ['thinking', 'error', 'done']
        )
        self.assertEqual(events[1]['kind'], 'offline')
        self.assertIn(
            '--user start llama-server.service', (self.log / 'systemctl').read_text()
        )


class SpaceResultTests(unittest.TestCase):
    """Pip plays Space results through the shell, like a card's Play button."""

    def test_a_search_ref_reaches_the_shell_as_its_card_payload(self):
        result = {
            'ref': 'space_' + 'a' * 32,
            'kind': 'song',
            'space': 'music',
            'title': '15 Min Flame',
            'playable': True,
            'payload': {'item': {'id': 'track-1', 'title': '15 Min Flame'}},
        }
        album = dict(result, ref='space_' + 'b' * 32, kind='album', playable=False)
        with tempfile.TemporaryDirectory() as directory:
            stub = Path(directory) / 'qs'
            stub.write_text(
                '#!/bin/sh\nprintf "%s\\n" "$@" > "$(dirname "$0")/args"\n'
                '[ "$9" = fail ] && echo "This Space is unavailable."\nexit 0\n'
            )
            stub.chmod(0o755)
            path = {'PATH': f'{directory}{os.pathsep}{os.environ["PATH"]}'}
            results = {result['ref']: result, album['ref']: album}
            with (
                mock.patch.dict(os.environ, path),
                mock.patch.dict(helper.assistant.SPACE_RESULTS, results, clear=True),
            ):
                played = helper.open_space({'ref': result['ref']})
                args = (Path(directory) / 'args').read_text().splitlines()
                opened = helper.open_space({'ref': album['ref'], 'play': True})
                missing = helper.open_space({'ref': 'space_' + 'c' * 32})
        self.assertEqual(
            played, {'opened': '15 Min Flame', 'space': 'music', 'playing': True}
        )
        self.assertEqual(args[:6], ['ipc', '--path', args[2], 'call', 'spaces', 'open'])
        self.assertTrue(args[2].endswith('quickshell/desktop/shell.qml'))
        self.assertEqual(
            json.loads(args[6]),
            {'space': 'music', 'payload': result['payload'], 'play': True},
        )
        self.assertFalse(opened['playing'])
        self.assertIn('note', opened)
        self.assertIn('search_spaces', missing['error'])

    def test_the_shell_inbox_opens_results_without_provider_commands(self):
        state = """pragma Singleton
import Quickshell
Singleton {
    property var calls: []
    readonly property var entries: [{id: "music"}, {id: "movies"}]
    function open(id, output, payload) {
        calls = calls.concat([{id, output: output?.name ?? "", payload}]);
        return entries.some(entry => entry.id === id);
    }
}
"""
        body = """import QtQuick
import Quickshell
import "ui"
ShellRoot {
    SpaceInbox { id: inbox }
    Timer {
        interval: 50
        running: true
        onTriggered: {
            try {
                const payload = {item: {id: "1", command: "rm -rf ~", nested: [{actions: ["x"], keep: 1}]}};
                const results = [
                    inbox.open(JSON.stringify({space: "music", payload, play: true})),
                    inbox.open(JSON.stringify({space: "nope", payload: {}})),
                    inbox.open("not json"),
                    inbox.open(JSON.stringify({space: "music", payload: [1]})),
                    inbox.open("x".repeat(100000))
                ];
                const call = SpaceState.calls[0];
                const ok = results[0] === "" && results.slice(1).every(text => text !== "")
                    && SpaceState.calls.length === 2 && call.id === "music" && call.output === Quickshell.screens[0].name
                    && call.payload.play === true && !("command" in call.payload.item)
                    && !("actions" in call.payload.item.nested[0]) && call.payload.item.nested[0].keep === 1;
                console.log(ok ? "DISPLAY_PASS" : "DISPLAY_FAIL " + JSON.stringify({results, calls: SpaceState.calls}));
            } catch (error) {
                console.log("DISPLAY_FAIL " + error);
            } finally {
                Qt.quit();
            }
        }
    }
}
"""
        support.run_qml(
            self, body, lambda root: (root / 'ui/SpaceState.qml').write_text(state)
        )


# The helper stand-in follows the real protocol: warm reports capabilities,
# "say" speaks one sentence ("long" keeps speaking until cancelled), voice
# turns answer automatically or wait for release, and "tool" asks for approval.
STUB_HELPER = r"""import json, os, select, signal, sys, time
request = json.loads(sys.stdin.readline())
log = os.path.join(os.environ['XDG_RUNTIME_DIR'], 'helper.log')
def note(text):
    with open(log, 'a') as handle:
        handle.write(text + '\n')
def stop(*_):
    note('terminated')
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
note(json.dumps(request))
def emit(value):
    print(json.dumps(value), flush=True)
op, text = request.get('op'), request.get('text', '')
if op in ('warm', 'models'):
    emit(dict(type='models', selected='Chat', voice=True, transcriber='', models=[
        dict(id='Chat', vision=True), dict(id='Second', vision=False),
    ]))
elif request.get('listen'):
    held = request['listen'] == 'hold'
    if held:
        time.sleep(0.45)
    emit(dict(type='listening'))
    if not held and select.select([sys.stdin], [], [], 0.9)[0]:
        command = sys.stdin.readline().strip()
        note('stdin:' + command)
        held = command == 'hold'
    if held:
        for line in sys.stdin:
            command = line.strip()
            note('stdin:' + command)
            if command == 'stop':
                break
        emit(dict(type='nothing', reason='short'))
    else:
        turns = sum(row['role'] == 'user' and row['content'].startswith('voice ')
                    for row in request.get('history', []))
        if request.get('followUp') and turns >= 2:
            emit(dict(type='nothing', reason='silent'))
        else:
            question = f'voice {turns + 1}'
            emit(dict(type='transcribing'))
            emit(dict(type='heard', text=question))
            emit(dict(type='line', text='I heard you.', duration=0.4))
            time.sleep(0.4)
            emit(dict(type='reply', id=f'{turns + 1:032x}', model='Chat',
                      question=question, text='I heard you.'))
elif text == 'tool':
    emit(dict(type='thinking'))
    emit(dict(type='intent', id='i1', name='media_control', arguments={'action': 'status'}))
    note('intent:' + sys.stdin.readline().strip())
    emit(dict(type='tool', activity=dict(id='a1', name='run_command', state='pending_approval', arguments={'command': 'echo hi'})))
    note('approval:' + sys.stdin.readline().strip())
    mic = dict(id='22', label='USB headset', level=50, muted=True, active=True)
    emit(dict(type='reply', id='a' * 32, model='Chat', question='tool', text='Done',
              tool_context=[], results=[
                  dict(name='microphone', args=dict(action='status'), result=dict(active=mic, inputs=[mic])),
                  dict(name='agenda', args=dict(action='today'), result=dict(events=[dict(title='Lunch')])),
                  dict(name='search_spaces', args=dict(kind='movie'), result=dict(items=[
                      dict(title='Film', payload=dict(command='strip it', title=dict(title='Film')))
                  ])),
              ]))
    emit(dict(type='details', text='Done\n\n- one\n- two'))
elif text == 'short reply' and op == 'turn':
    emit(dict(type='line', text='A short answer.', duration=1))
    emit(dict(type='reply', id='b' * 32, model='Chat', question=text, text='A short answer.'))
else:
    emit(dict(type='speech', text=text + '.', envelope=[0.2, 0.9, 0.4] * 40, round=[0] * 120, fps=30, duration=4))
    time.sleep(30 if text == 'long' else 0.6)
emit(dict(type='done'))
"""

SHELL = """import QtQuick
import QtTest
import QtQuick.Controls
import QtQuick.Window
import Quickshell
import Quickshell.Hyprland
import Quickshell.Io
import "companion"
import "drawers/assistant"
ShellRoot {
    id: root
    Companion { id: companion }
    AssistantInbox {
        id: inbox
        publishPresence: true
        audio: ({
            microphones: () => ({inputs: [], active: null}),
            selectMicrophone: id => ({requested: id === "22"})
        })
        openDrawer: (key, output) => {
            root.lastDrawer = [key, output];
            return true;
        }
    }
    TestCase { id: input; when: false }
    FileView {
        id: primary
        path: Quickshell.env("XDG_RUNTIME_DIR") + "/primary.txt"
        blockWrites: true
    }
    function check(value, message) { if (!value) throw new Error(message); }
    function fake(control) { Hyprland.dispatch("fake:" + JSON.stringify(control)); }
    // A reused FileView can return stale text after reload(); read afresh.
    function helperText() {
        const view = Qt.createQmlObject('import Quickshell.Io; FileView { blockLoading: true; printErrors: false }', root);
        view.path = Quickshell.env("XDG_RUNTIME_DIR") + "/helper.log";
        const text = view.text();
        view.destroy();
        return text;
    }
    function find(item, name) {
        if (!item) return null;
        if (item.objectName === name) return item;
        for (const child of item.children || []) { const found = find(child, name); if (found) return found; }
        return null;
    }
    function part(name) { return find(companion.window.contentItem, name); }
    function filePicker() { return input.findChild(companion.window, "companionFilePicker"); }
    function filePickerRow() {
        const view = find(filePicker()?.parentWindow?.contentItem, "fileDialogListView");
        return view?.itemAtIndex(0);
    }
    function click(item) { input.mouseClick(item, item.width / 2, item.height / 2); }
    function menuItem(menu, text) {
        return Array.from({length: menu.count}, (_, i) => menu.itemAt(i)).find(item => item.text === text);
    }
    function desktop(tool, args, context = {}) {
        return JSON.parse(inbox.desktop(JSON.stringify({tool, args, context})));
    }
    readonly property var steps: [
        [() => !!companion.window, () => {
            check(!companion.loadingModels && !helperText(), "idle startup contacted the model helper");
            check(companion.window.screen.name === "OUT-1", "wrong output: " + companion.window.screen.name);
            check(companion.behaviorId === "playful", "default behaviour " + companion.behaviorId);
        }],
        // The cursor is up and to the left of the bottom-right corner.
        [() => companion.window.puppet.gaze.x < -0.3 && companion.window.puppet.gaze.y > 0.2, () => {
            check(companion.say("Hello there"), "say was refused");
        }],
        [() => companion.bubbleText === "Hello there." && companion.window.puppet.speaking, () => {}],
        [() => companion.phase === "idle" && companion.lastSpoken === "Hello there.", () => companion.repeat()],
        // Repeating sends what was said, with the behaviour's voice setting.
        [() => helperText().includes('"text": "Hello there.", "start": true, "voice": true') && companion.phase === "idle", () => companion.ask("short reply")],
        [() => !!part("companionViewReply")?.visible, () => click(part("companionViewReply"))],
        [() => !!part("companionRepeatReply")?.visible, () => {
            check(!companion.details && !!part("continueInAssistant")?.visible, "short reply lost its actions");
            click(part("detailsClose"));
            companion.say("Unrelated");
        }],
        [() => companion.phase === "idle" && companion.lastSpoken === "Unrelated.", () => {
            const hit = part("companionHitArea");
            input.mouseDoubleClickSequence(hit, 72, 82, Qt.LeftButton);
            check(!companion.composing, "double-click opened the composer");
            input.mouseClick(hit, 72, 82, Qt.MiddleButton);
        }],
        [() => !!part("companionLastReply")?.visible, () => click(part("companionLastReply"))],
        [() => !!part("companionRepeatReply")?.visible, () => click(part("companionRepeatReply"))],
        [() => helperText().includes('"text": "A short answer.", "start": true, "voice": true') && companion.phase === "idle", () => {
            companion.newConversation();
            companion.say("long");
        }],
        [() => companion.phase === "speaking" && companion.bubbleText === "long.", () => {
            const hit = part("companionHitArea");
            input.mousePress(hit, 72, 120);
            check(companion.phase === "idle" && !companion.window.puppet.speaking, "press did not interrupt playback");
        }],
        [() => helperText().includes("terminated"), () => {
            input.mouseRelease(part("companionHitArea"), 72, 120);
            check(!companion.bubbleText, "interrupt release created another bubble");
            const hit = part("companionHitArea");
            input.mousePress(hit, 72, 82);
            check(companion.window.puppet.expression === "curious" && !companion.recorderOpen, "no attention cue on press");
        }],
        // Holding the character listens until release.
        [() => companion.phase === "listening" && !companion.recorderOpen, () => {
            check(companion.window.puppet.expression === "curious", "Pip looked like it was listening before capture");
        }],
        [() => companion.recorderOpen, () => {
            check(companion.window.puppet.expression === "listening", "Pip did not show the listening pose during capture");
            check(!part("companionBubble").visible, "hold-to-talk showed a listening bubble");
            input.mouseRelease(part("companionHitArea"), 72, 82);
            check(!companion.recorderOpen && companion.window.puppet.expression !== "listening", "listening cue lingered after release");
        }],
        [() => helperText().includes("stdin:stop") && companion.bubbleText === "Hold me while you talk!", () => {
            check(companion.ask("tool"), "ask was refused");
        }],
        // Desktop intents answer the helper; approvals wait for a click.
        [() => !!companion.approval && !!part("approvalAllow") && part("approvalAllow").visible, () => {
            check(helperText().includes("No music or video player is open"), "intent was not answered: " + helperText());
            click(part("approvalAllow"));
        }],
        [() => helperText().includes('"approved":true') && companion.phase === "idle" && !!companion.details, () => {
            check(companion.history.length === 2, "history " + companion.history.length);
            check(JSON.parse(inbox.microphone('{"action":"status"}')).active === null, "live microphone status did not reach the inbox");
            check(JSON.parse(inbox.microphone('{"action":"select","id":"22"}')).requested, "microphone selection did not reach the inbox");
            check(!!JSON.parse(inbox.microphone('{"action":"select","id":"name"}')).error, "unvalidated input ID");
            check(JSON.parse(inbox.microphone('{"action":"open"}')).opened && root.lastDrawer[0] === "microphone", "microphone drawer was not opened");
            AssistantService.draft = "Existing draft";
            AssistantService.appendUserMessage("Earlier question", []);
            click(part("companionViewReply"));
        }],
        [() => !!part("continueInAssistant")?.visible, () => click(part("continueInAssistant"))],
        [() => AssistantService.messages.count === 3 && !companion.openingDrawer, () => {
            check(root.lastDrawer.join("/") === "assistant/OUT-1", "handoff opened the wrong drawer or display");
            check(AssistantService.draft === "Existing draft" && AssistantService.messages.get(0).body === "Earlier question", "handoff changed the draft or history");
            check(AssistantService.messages.get(1).body === "tool" && AssistantService.messages.get(2).body === "Done", "handoff lost the exchange");
            const tools = JSON.parse(AssistantService.messages.get(2).toolActivitiesJson);
            check(tools[0].result.active.label === "USB headset" && tools[0].state === "completed", "live microphone result was lost");
            check(tools[1].result.events[0].title === "Lunch", "agenda result was lost");
            check(tools[2].result.items[0].payload.command === undefined, "handoff kept a provider command");
            check(!AssistantService.generating, "handoff sent the prompt again");
            check(inbox.continueFromPip(JSON.stringify(companion.lastReply)) === "" && AssistantService.messages.count === 3, "handoff duplicated the exchange");
            const window = (id, pid, title, monitor) => ({address: id, title, monitor: {name: monitor},
                workspace: {name: "work"}, lastIpcObject: {class: "editor", pid}});
            const editor = window("0xaa01", 20, "A.py", "OUT-1");
            const second = window("0xbb02", 30, "B.py", "OUT-2");
            inbox.desktopActions.compositor = {
                usingLua: true, activeToplevel: second, toplevels: {values: [editor, second]},
                monitors: {values: [{id: 0, name: "OUT-1"}, {id: 1, name: "OUT-2"}]},
                dispatch: script => { root.windowCommand = script; }
            };
            check(desktop("window", {action: "focus", target: "editor"}).candidates.length === 2 && !root.windowCommand, "ambiguous window changed focus");
            const origin = {window: {id: "aa01", app: "editor", pid: 20}};
            check(desktop("window", {action: "move", target: "current", monitor: "other"}, origin).monitor === "OUT-2"
                  && root.windowCommand.includes('address:0xaa01') && root.windowCommand.includes('monitor = "1"'), "move did not target the captured window");
            origin.window.pid = 42;
            check(!!desktop("window", {action: "focus", target: "current"}, origin).error, "a stale captured window was accepted");
            inbox.desktopActions.calendar = {
                clock: () => new Date(2026, 10, 20),
                state: {eventsReady: true, stale: true},
                eventsOn: () => [{summary: "Lunch", all_day: true, date: "2026-11-20", last_date: "2026-11-20"}]
            };
            check(desktop("agenda", {action: "today"}).events[0].title === "Lunch", "calendar did not use its service data");
            inbox.desktopActions.reminders.deliver = () => { root.timerPrompts++; };
            check(desktop("timer", {action: "focus", minutes: 25}).started, "focus did not start");
            root.timerId = desktop("timer", {action: "timer", seconds: 60, label: "Tea"}).id;
            check(desktop("timer", {action: "list"}).timers.length === 2, "timer list was not shared");
        }],
        [() => companion.focusPhase === "focus" && companion.timers.length === 2, () => {
            check(companion.window.puppet.foldLeaves, "Pip did not fold its leaves during focus");
            check(desktop("timer", {action: "stop", id: root.timerId}).stopped, "couldn't stop a shared timer");
        }],
        [() => companion.timers.length === 1, () => {
            inbox.desktopActions.reminders.tick(companion.timers[0].deadline);
        }],
        [() => companion.focusPhase === "break", () => {
            check(!companion.window.puppet.foldLeaves && root.timerPrompts === 1, "focus did not advance cleanly");
            check(desktop("timer", {action: "stop", kind: "focus"}).stopped, "couldn't stop focus");
            companion.pressTalk();
            companion.releaseTalk();
        }],
        [() => companion.recorderOpen && !part("companionBubble").visible, () => {
            check(companion.handsFree, "tapping should leave hands-free listening active");
            check(companion.window.puppet.expression === "listening", "hands-free capture had no listening pose");
        }],
        [() => companion.phase === "speaking" && part("companionBubble").visible, () => {
            check(!companion.recorderOpen, "Pip was still recording while answering");
        }],
        [() => companion.history.length === 6 && companion.recorderOpen, () => {
            check(companion.handsFree && companion.awaitingFollowUp, "Pip did not listen after a second reply");
        }],
        [() => companion.phase === "idle" && !companion.handsFree && !companion.recorderOpen, () => {
            check(companion.history[2].content === "voice 1" && companion.history[4].content === "voice 2",
                  "hands-free turns did not share history");
            check(part("companionViewReply")?.visible,
                  "silence did not close the conversation and leave the last reply");
            root.voiceRequests = (helperText().match(/"followUp": true/g) || []).length;
            root.stamp = Date.now();
            companion.ask("long");
        }],
        [() => Date.now() - root.stamp > 500, () => {
            check(companion.phase === "speaking" && (helperText().match(/"followUp": true/g) || []).length === root.voiceRequests,
                  "follow-up interrupted the typed turn");
            companion.pressTalk();
        }],
        [() => companion.talkHeld, () => {
            check(!companion.handsFree, "holding should disable follow-ups");
            companion.releaseTalk();
        }],
        [() => companion.phase === "idle" && helperText().includes("stdin:hold\\nstdin:stop"), () => {
            input.mouseClick(part("companionHitArea"), 72, 82, Qt.RightButton);
        }],
        [() => companion.window.interactive, () => {
            check(!helperText().includes('"op": "models"'), "opening the main menu queried the model server");
            const menu = input.findChild(companion.window, "companionMenu");
            check(!!menu, "context menu was not created");
            const visibleItems = Array.from({length: menu.count}, (_, i) => menu.itemAt(i)).filter(item => item.visible);
            check(visibleItems.map(item => item.text).join("/") === "Behavior/Settings/Goodbye",
                  "unexpected actions in Pip's main menu");
            const item = menuItem(menu, "Behavior");
            root.behaviorMenu = item.subMenu;
            click(item);
        }],
        [() => root.behaviorMenu?.opened, () => {
            const menu = input.findChild(companion.window, "companionMenu");
            check(!menu.visible, "behavior menu overlapped the main menu");
            check(Array.from({length: root.behaviorMenu.count}, (_, i) => root.behaviorMenu.itemAt(i).text).join("/") === "Playful/Friend/Assistant/Quiet",
                  "unexpected behavior labels");
            check(menuItem(root.behaviorMenu, "Playful").marked, "active behavior was not marked");
            click(menuItem(root.behaviorMenu, "Assistant"));
        }],
        [() => !companion.window.interactive && companion.behaviorId === "assistant", () => {
            input.mouseClick(part("companionHitArea"), 72, 82, Qt.RightButton);
        }],
        [() => companion.window.interactive, () => {
            const menu = input.findChild(companion.window, "companionMenu");
            const item = menuItem(menu, "Settings");
            root.settingsMenu = item.subMenu;
            click(item);
        }],
        [() => root.settingsMenu?.opened, () => {
            const menu = input.findChild(companion.window, "companionMenu");
            check(!menu.visible && !menuItem(root.settingsMenu, "Microphone settings"), "unexpected settings menu layout");
            check(!helperText().includes('"op": "models"'), "opening settings queried the model server");
            const item = menuItem(root.settingsMenu, "Chat model");
            check(!!item && item.enabled, "chat model selector is missing");
            root.modelMenu = item.subMenu;
            click(item);
        }],
        [() => root.modelMenu?.opened && companion.selectedChatModel?.vision === true, () => {
            check(!root.settingsMenu.visible, "chat model menu overlapped settings");
            check(companion.window.interactive && companion.chatModels.length === 2, "model menu did not accept input");
            check(root.modelMenu.itemAt(0).marked, "default model was not marked");
            click(root.modelMenu.itemAt(1));
        }],
        [() => !companion.window.interactive && companion.selectedChatModel?.id === "Second", () => {
            input.mouseClick(part("companionHitArea"), 72, 82, Qt.MiddleButton);
        }],
        [() => companion.composing, () => {
            const start = part("companionStartConversation");
            const read = part("companionReadText");
            const last = part("companionLastReply");
            check(start.text === "Start conversation" && start.y === read.y && start.x + start.width <= read.x
                  && Math.abs(start.width - read.width) <= 1 && start.y + start.height <= last.y,
                  "interactions were not arranged in two equal columns");
            click(start);
        }],
        [() => companion.recorderOpen && companion.awaitingFollowUp, () => {
            click(part("companionHitArea"));
        }],
        [() => companion.phase === "idle" && !companion.handsFree && !companion.recorderOpen, () => {
            check(companion.history.length === 8 && part("companionViewReply")?.visible,
                  "ending voice capture changed chat history or hid the reply");
            companion.pressTalk();
            companion.releaseTalk();
        }],
        [() => companion.recorderOpen && companion.handsFree, () => {
            input.mouseClick(part("companionHitArea"), 72, 82, Qt.RightButton);
        }],
        [() => companion.window.interactive, () => {
            check(companion.handsFree && companion.recorderOpen, "opening the menu cut off capture");
            const menu = input.findChild(companion.window, "companionMenu");
            const end = menuItem(menu, "End conversation");
            check(!!end, "active conversation had no end action");
            click(end);
        }],
        [() => !companion.window.interactive && companion.phase === "idle" && !companion.recorderOpen, () => {
            check(!companion.handsFree && companion.history.length === 8, "menu did not cancel voice capture");
            companion.pressTalk();
            companion.releaseTalk();
        }],
        [() => companion.recorderOpen && companion.handsFree, () => {
            companion.pressTalk();
            companion.releaseTalk();
            check(companion.phase === "idle" && !companion.handsFree, "shortcut did not end the conversation");
            companion.setBehavior("quiet");
        }],
        [() => companion.settings.behavior === "quiet" && companion.selectedChatModel?.id === "Second", () => {
            const hit = part("companionHitArea");
            input.mousePress(hit, 72, 82);
            for (let step = 1; step <= 4; step++)
                input.mouseMove(hit, 72 - step * 15, 82 - step * 15);
        }],
        // The window follows the compositor's cursor (fixed at 10,80) to the clamped edge.
        [() => companion.dragging && companion.window.marginRight === companion.window.clampRight(10000, false), () => input.mouseRelease(part("companionHitArea"), 12, 22)],
        [() => !companion.dragging && companion.position.right === companion.window.clampRight(10000, false), () => {
            root.stamp = Date.now();
            fake({events: ["screencast>>1,monitor", "screencast>>0,monitor"]});
        }],
        // A screenshot reports a cast for a moment; it must not hide or interrupt.
        [() => Date.now() - root.stamp > 2200, () => {
            check(!!companion.window && companion.shown, "a screenshot hid the companion");
            fake({events: ["screencast>>1,monitor"]});
        }],
        [() => !companion.window && !companion.shown, () => fake({events: ["screencast>>0,monitor"]})],
        [() => !!companion.window, () => input.mouseClick(part("companionHitArea"), 72, 82, Qt.RightButton)],
        [() => companion.window.interactive, () => {
            const menu = input.findChild(companion.window, "companionMenu");
            const item = menuItem(menu, "Settings");
            root.settingsMenu = item.subMenu;
            click(item);
        }],
        [() => root.settingsMenu?.opened, () => {
            const prewarm = menuItem(root.settingsMenu, "Load models at startup");
            check(prewarm && !prewarm.checked, "prewarming should default to off");
            click(prewarm);
        }],
        [() => companion.settings.prewarm === true, () => {
            check(!helperText().includes('"op": "warm"'), "prewarmed before next launch");
            primary.setText("Saved highlight.");
            input.mouseClick(part("companionHitArea"), 72, 82, Qt.MiddleButton);
        }],
        [() => companion.composing, () => {
            primary.setText(""); // The source app withdrew its selection on blur.
            const read = part("companionReadText");
            check(read.text === "Read selection", "opening the composer lost the highlight");
            click(read);
        }],
        [() => companion.phase === "idle" && helperText().includes('"op": "read", "text": "Saved highlight."'), () => {
            input.mouseClick(part("companionHitArea"), 72, 82, Qt.MiddleButton);
        }],
        [() => companion.composing, () => {
            const read = part("companionReadText");
            check(!read.enabled, "read aloud was enabled without an input");
            part("companionInput").text = "Read this draft.";
            check(read.text === "Read aloud" && read.enabled, "the text field did not enable reading");
            click(read);
        }],
        [() => companion.phase === "idle" && helperText().includes('"op": "read", "text": "Read this draft."'), () => {
            input.mouseClick(part("companionHitArea"), 72, 82, Qt.MiddleButton);
        }],
        [() => part("companionInput")?.activeFocus, () => {
            const field = part("companionInput");
            check(!field.text, "reading left the spoken text in the field");
            field.text = "Use this command.";
            click(part("companionAttachFiles"));
        }],
        [() => filePicker()?.visible, () => {
            check(filePicker().popupType === Popup.Item, "the picker escaped its overlay");
            filePicker().reject();
        }],
        [() => !filePicker()?.visible, () => part("companionInput").Window.window.requestActivate()],
        [() => !filePicker()?.visible && part("companionInput")?.activeFocus, () => {
            check(part("companionInput").text === "Use this command." && !part("companionAttachedFiles").visible,
                  "canceling the picker changed the draft");
            filePicker().currentFolder = Qt.resolvedUrl("picker-fixture/");
            click(part("companionAttachFiles"));
        }],
        [() => filePicker()?.visible && filePickerRow()?.fileName === "notes file.txt", () => {
            const row = filePickerRow();
            input.mouseDoubleClickSequence(row, row.width / 2, row.height / 2, Qt.LeftButton);
        }],
        [() => !filePicker()?.visible, () => part("companionInput").Window.window.requestActivate()],
        [() => !filePicker()?.visible && part("companionInput")?.activeFocus, () => {
            const attached = part("companionAttachedFiles");
            check(attached.visible && attached.text === "notes file.txt", "the chosen file was not staged");
            check(!helperText().includes('"text": "Use this command."'), "choosing files sent the command before confirmation");
            input.keyClick(Qt.Key_Return);
        }],
        [() => companion.phase === "idle" && helperText().includes('"op": "turn", "text": "Use this command."'), () => {
            const request = helperText().split("\\n").find(line => line.includes('"text": "Use this command."'));
            const files = JSON.parse(request).files;
            check(files.length === 1 && decodeURIComponent(files[0]).endsWith("/notes file.txt"), "the command lost its attachment");
            nextLaunch.active = true;
        }],
        [() => nextLaunch.item?.selectedChatModel?.id === "Second" && helperText().includes('"op": "warm"'), () => {
            console.log("COMPANION_PASS"); Qt.quit();
        }]
    ]
    LazyLoader { id: nextLaunch; active: false; Companion {} }
    property var behaviorMenu: null
    property var settingsMenu: null
    property var modelMenu: null
    property var lastDrawer: []
    property string windowCommand: ""
    property int timerId: 0
    property int timerPrompts: 0
    property int voiceRequests: 0
    property double stamp: 0
    property int step: 0
    property int waits: 0
    Timer { interval: 100; running: true; repeat: true; onTriggered: {
        try {
            if (!root.steps[root.step][0]()) {
                check(++root.waits < 100, "timed out waiting: " + JSON.stringify({
                    phase: companion.phase,
                    bubble: companion.bubbleText,
                    approval: companion.approval,
                    dragging: companion.dragging,
                    margins: [companion.window?.marginRight, companion.window?.marginBottom],
                    cursor: [companion.cursor.x, companion.cursor.y],
                    helper: helperText()
                }));
                return;
            }
            root.steps[root.step][1]();
            root.step++;
            root.waits = 0;
        } catch (error) { console.error("COMPANION_FAIL", root.step, error.message); Qt.quit(); }
    } }
}
"""


@unittest.skipUnless(
    support.QS and shutil.which('dbus-run-session'),
    'Quickshell and a private D-Bus are required',
)
class CompanionAppTests(unittest.TestCase):
    def test_app_tracks_speaks_interrupts_listens_asks_moves_and_hides(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        support.copy_theme_ui(root)
        shutil.copytree(
            COMPANION, root / 'companion', ignore=shutil.ignore_patterns('__pycache__')
        )
        for directory in (
            'drawers/assistant',
            'drawers/audio',
            'drawers/weather',
            'drawers/events',
            'drawers/notifications',
            'launcher',
            'icons',
            'spaces',
        ):
            shutil.copytree(
                support.DESKTOP / directory,
                root / directory,
                ignore=shutil.ignore_patterns('__pycache__'),
            )
        (root / 'drawers/weather/backend.py').write_text(
            'import json; print(json.dumps({"weather": {"current": {"code": 61, "feelsLike": 3, "isDay": True}}}))'
        )
        (root / 'companion/companion.py').write_text(STUB_HELPER)
        support.floating_window(root / 'companion/CompanionWindow.qml')
        support.floating_window(root / 'companion/Companion.qml')
        support.floating_window(root / 'companion/Composer.qml', width=640, height=520)
        (root / 'picker-fixture').mkdir()
        (root / 'picker-fixture/notes file.txt').write_text(
            'Attachment for the command.'
        )
        (root / 'shell.qml').write_text(SHELL)
        (root / 'screens.json').write_text(
            json.dumps(
                {'screens': [dict(name='OUT-1', x=0, y=0, width=1280, height=720)]}
            )
        )
        config = root / 'config/quickshell/desktop'
        config.mkdir(parents=True)
        (config / 'theme-mode').write_text('dark\n')
        runtime = root / 'runtime'
        runtime.mkdir(mode=0o700)
        (runtime / 'primary.txt').touch()
        bin_dir = root / 'bin'
        bin_dir.mkdir()
        paste = bin_dir / 'wl-paste'
        paste.write_text(PASTE)
        paste.chmod(0o755)
        hyprland = support.FakeHyprland(
            runtime / 'hypr/test',
            clients=[],
            workspaces=[
                dict(
                    id=1,
                    name='1',
                    monitor='OUT-1',
                    monitorID=0,
                    windows=0,
                    hasfullscreen=False,
                )
            ],
            monitors=[
                dict(
                    id=0,
                    name='OUT-1',
                    description='OUT-1',
                    x=0,
                    y=0,
                    width=1280,
                    height=720,
                    scale=1,
                    activeWorkspace={'id': 1, 'name': '1'},
                    focused=True,
                )
            ],
        )
        hyprland.state['cursorpos'] = {'x': 10, 'y': 80}
        env = {
            **os.environ,
            'PATH': f'{bin_dir}{os.pathsep}{os.environ["PATH"]}',
            'QT_QPA_PLATFORM': f'offscreen:configfile={root / "screens.json"}',
            'HYPRLAND_INSTANCE_SIGNATURE': 'test',
            'XDG_RUNTIME_DIR': str(runtime),
            'XDG_CONFIG_HOME': str(root / 'config'),
            'XDG_DATA_HOME': str(root / 'data'),
            'XDG_STATE_HOME': str(root / 'state'),
            'XDG_CACHE_HOME': str(root / 'cache'),
            'PIPEWIRE_REMOTE': 'dotfiles-tests-unavailable',
        }
        env.pop('WAYLAND_DISPLAY', None)
        env.pop('COMPANION_BEHAVIOR', None)
        try:
            result = subprocess.run(
                [
                    *support.private_bus(root),
                    support.QS,
                    '--no-color',
                    '-p',
                    str(root / 'shell.qml'),
                ],
                env=env,
                text=True,
                capture_output=True,
                timeout=90,
            )
        finally:
            hyprland.close()
        log = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, log)
        self.assertIn('COMPANION_PASS', log)
        for error in ('COMPANION_FAIL', 'TypeError', 'ReferenceError', 'Binding loop'):
            self.assertNotIn(error, log)
        saved = json.loads((config / 'companion.json').read_text())
        self.assertEqual(saved['behavior'], 'quiet')
        self.assertEqual(saved['model'], 'Second')
        cursor = [
            request for _, request in hyprland.requests if request == 'j/cursorpos'
        ]
        self.assertGreater(len(cursor), 2)


if __name__ == '__main__':
    unittest.main()
