#!/usr/bin/env python3
"""Readiness and idle stop for the desktop's llama.cpp router.

`wait PORT` returns once the router answers on PORT, so units ordered after it
can connect at once. `watch PORT` stops the router once no model has been
awake for a poll and it has run for at least the presets' idle sleep: unused,
it stops one sleep period after starting; used, shortly after its last model
falls asleep. Reading /models never wakes a model.
"""

import configparser
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

PRESETS = '/etc/llama/server/models.ini'
UNIT = 'llama-server.service'
# Instance states that hold memory or are about to. Sleeping and unloaded
# instances, incomplete downloads and plain cache entries hold none.
AWAKE = frozenset(('loading', 'loaded', 'downloading'))
POLL = 30
DEFAULT_IDLE = 600


def idle_seconds(path=PRESETS):
    """The presets' `sleep-idle-seconds`, which the router applies to every model."""
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(path, encoding='utf-8')
        value = parser.getint('*', 'sleep-idle-seconds', fallback=DEFAULT_IDLE)
    except (configparser.Error, ValueError):
        return DEFAULT_IDLE
    return value if value > 0 else DEFAULT_IDLE


def get(port, path, timeout=5):
    request = urllib.request.Request(f'http://127.0.0.1:{port}{path}')
    if key := os.environ.get('LLAMA_API_KEY'):
        request.add_header('Authorization', f'Bearer {key}')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(request, timeout=timeout)


def models(port):
    with get(port, '/models') as response:
        data = json.load(response)['data']
    if not isinstance(data, list):
        raise ValueError('Unexpected /models response.')
    return data


def awake(rows):
    return any(
        isinstance(row, dict)
        and isinstance(row.get('status'), dict)
        and row['status'].get('value') in AWAKE
        for row in rows
    )


def should_stop(now, started, quiet_since, idle, poll=POLL):
    """Quiet for a whole poll, and up for at least one idle period."""
    return (
        quiet_since is not None and now - quiet_since >= poll and now - started >= idle
    )


def wait(port, seconds=30):
    deadline = time.monotonic() + seconds
    while True:
        try:
            with get(port, '/health', timeout=2):
                return 0
        except urllib.error.HTTPError as exc:
            exc.close()
        except (OSError, ValueError):
            pass
        if time.monotonic() > deadline:
            print(f'llama.cpp did not answer on port {port}.', file=sys.stderr)
            return 1
        time.sleep(0.1)


def watch(port, poll=POLL, clock=time.monotonic, sleep=time.sleep):
    idle = idle_seconds()
    started = clock()
    quiet_since = None
    while True:
        sleep(poll)
        try:
            rows = models(port)
        except (OSError, ValueError, KeyError, TypeError):
            # Starting, stopping or misbehaving: never stop on a guess.
            quiet_since = None
            continue
        now = clock()
        if awake(rows):
            quiet_since = None
            continue
        if quiet_since is None:
            quiet_since = now
        if should_stop(now, started, quiet_since, idle, poll):
            # --no-block: this unit is bound to the router and stops with it.
            subprocess.run(
                ['systemctl', '--user', '--no-block', 'stop', UNIT], check=False
            )
            return 0


def main(argv):
    if len(argv) != 3 or argv[1] not in ('wait', 'watch') or not argv[2].isdigit():
        print('usage: idle.py wait|watch PORT', file=sys.stderr)
        return 2
    port = int(argv[2])
    return wait(port) if argv[1] == 'wait' else watch(port)


if __name__ == '__main__':
    sys.exit(main(sys.argv))
