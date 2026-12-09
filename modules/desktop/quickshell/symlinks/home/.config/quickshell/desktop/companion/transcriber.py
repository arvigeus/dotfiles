"""Pip's warm Whisper transcriber: model choice, server launch and readiness.

The companion helper and `desktop-transcriber-server.service` share `model()`,
so the warm server and the `whisper-cli` fallback always use the same file.

- `serve PORT` execs `whisper-server` on loopback with that model.
- `wait PORT` returns once the server accepts connections (`ExecStartPost=`),
  so socket activation never forwards a request before the model is loaded.
"""

import json
import os
from pathlib import Path
import re
import socket
import sys
import time

# Dictation checkpoints in the order Pip tries them when none is chosen.
FILES = ('small', 'base', 'tiny', 'medium', 'large-v3-turbo', 'large-v3')
READY_SECONDS = 30


def preference(name, key):
    config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    try:
        value = json.loads((config / 'quickshell/desktop' / name).read_text())
    except (OSError, ValueError):
        return ''
    value = value.get(key) if isinstance(value, dict) else ''
    return value if isinstance(value, str) else ''


def model():
    """Pip's `speechModel`, else the dictation model, else the first downloaded
    checkpoint; None when no Whisper model is set up."""
    data = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    folder = data / 'voxtype/models'
    name = preference('companion.json', 'speechModel') or preference(
        'speech.json', 'model'
    )
    return next(
        (
            folder / f'ggml-{candidate}.bin'
            for candidate in (name, *FILES)
            if re.fullmatch(r'[a-z0-9.-]+', candidate)
            and (folder / f'ggml-{candidate}.bin').is_file()
        ),
        None,
    )


def socket_path():
    """The socket unit's `%t/desktop-transcriber.sock`."""
    runtime = os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}'
    return Path(runtime) / 'desktop-transcriber.sock'


def serve(port):
    path = model()
    if not path:
        sys.exit('No Whisper model is set up; download one for dictation.')
    # Flash attention and the GPU are on by default; the thread count matters
    # only without a Vulkan device and matches the whisper-cli fallback.
    os.execvp(
        'whisper-server',
        [
            'whisper-server',
            '--host',
            '127.0.0.1',
            '--port',
            str(port),
            '--model',
            str(path),
            '--threads',
            str(min(8, os.cpu_count() or 1)),
        ],
    )


def wait(port, seconds=READY_SECONDS):
    """Return once the server listens; exit early if it has died."""
    deadline = time.monotonic() + seconds
    main = int(os.environ.get('MAINPID') or 0)
    while True:
        try:
            socket.create_connection(('127.0.0.1', port), timeout=1).close()
            return
        except OSError:
            pass
        if main:
            try:
                os.kill(main, 0)
            except ProcessLookupError:
                sys.exit('whisper-server exited before it was ready.')
            except PermissionError:
                pass
        if time.monotonic() > deadline:
            sys.exit(f'whisper-server did not listen on port {port} in {seconds} s.')
        time.sleep(0.05)


def main(argv):
    if len(argv) != 3 or argv[1] not in ('serve', 'wait') or not argv[2].isdigit():
        sys.exit('usage: transcriber.py serve|wait PORT')
    (serve if argv[1] == 'serve' else wait)(int(argv[2]))


if __name__ == '__main__':
    main(sys.argv)
