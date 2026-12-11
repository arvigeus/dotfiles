import importlib.machinery
import importlib.util
import socket
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / 'modules/ai/llama-cpp/files/usr/local/lib/llama-server/idle.py'


def load():
    loader = importlib.machinery.SourceFileLoader('llama_server_idle', str(SCRIPT))
    module = importlib.util.module_from_spec(
        importlib.util.spec_from_loader(loader.name, loader)
    )
    loader.exec_module(module)
    return module


idle = load()


def row(state, source='preset'):
    return dict(id=state, source=source, status=dict(value=state))


class Clock:
    """A monotonic clock that advances only when the watcher sleeps."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class IdleWatchTests(unittest.TestCase):
    def watch(self, listings, idle_seconds=600):
        """Run the watcher over successive /models answers (an exception stands
        for a failed read); return the stop calls and the time they happened."""
        clock, answers, stops = Clock(), iter(listings), []

        def models(port):
            self.assertEqual(port, 9930)
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer

        def run(args, check):
            stops.append((args, clock.now))
            return subprocess.CompletedProcess(args, 0)

        with (
            patch.object(idle, 'models', models),
            patch.object(idle, 'idle_seconds', return_value=idle_seconds),
            patch.object(idle.subprocess, 'run', run),
        ):
            result = idle.watch(9930, poll=30, clock=clock, sleep=clock.sleep)
        self.assertEqual(result, 0)
        return stops

    def test_awake_counts_only_states_that_hold_memory(self):
        for state in ('loaded', 'loading', 'downloading'):
            self.assertTrue(idle.awake([row('unloaded'), row(state)]), state)
        for rows in (
            [row('unloaded'), row('sleeping'), row('incomplete', 'cache')],
            [],
            [dict(id='odd'), 'garbage', dict(id='x', status='loaded')],
        ):
            self.assertFalse(idle.awake(rows), rows)

    def test_an_unused_router_stops_one_idle_period_after_starting(self):
        quiet = [row('unloaded'), row('sleeping')]
        stops = self.watch([quiet] * 25)
        self.assertEqual(
            stops, [(['systemctl', '--user', '--no-block', 'stop', idle.UNIT], 1600.0)]
        )

    def test_a_used_router_stops_a_poll_after_its_models_sleep(self):
        # Loaded until the 30th poll (900 s), asleep from the 31st; stopped
        # once the next poll confirms it.
        listings = [[row('loaded')]] * 30 + [[row('sleeping')]] * 5
        stops = self.watch(listings)
        self.assertEqual([at for _, at in stops], [1000.0 + 32 * 30])

    def test_activity_or_unreadable_state_restarts_the_quiet_poll(self):
        # Up for an idle period at poll 20, when a download starts; a failed
        # read at poll 22 also counts as not quiet.
        listings = (
            [[row('unloaded')]] * 19
            + [[row('downloading')], [row('unloaded')], OSError('refused')]
            + [[row('unloaded')]] * 3
        )
        stops = self.watch(listings)
        # Quiet again from poll 23; stopped once a full poll has passed.
        self.assertEqual([at for _, at in stops], [1000.0 + 24 * 30])

    def test_idle_seconds_follow_the_presets(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'models.ini'
            for text, expected in [
                ('; comment\n[*]\nsleep-idle-seconds = 120\n[a]\nhf-repo = x\n', 120),
                ('[*]\noffline = true\n', 600),
                ('[*]\nsleep-idle-seconds = soon\n', 600),
                ('[*]\nsleep-idle-seconds = 0\n', 600),
                ('not an ini', 600),
            ]:
                path.write_text(text)
                with self.subTest(text=text):
                    self.assertEqual(idle.idle_seconds(path), expected)
            self.assertEqual(idle.idle_seconds(Path(folder) / 'missing.ini'), 600)

    def test_wait_returns_once_the_router_answers(self):
        class Health(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.path == '/health' else 404)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Health)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            self.assertEqual(idle.wait(server.server_address[1], seconds=5), 0)
        finally:
            server.shutdown()
            server.server_close()
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            closed = probe.getsockname()[1]
        with patch('sys.stderr'):
            self.assertEqual(idle.wait(closed, seconds=0.3), 1)

    def test_usage(self):
        with patch('sys.stderr'):
            for argv in (
                ['idle.py'],
                ['idle.py', 'run', '1'],
                ['idle.py', 'wait', 'x'],
            ):
                self.assertEqual(idle.main(argv), 2, argv)


if __name__ == '__main__':
    unittest.main()
