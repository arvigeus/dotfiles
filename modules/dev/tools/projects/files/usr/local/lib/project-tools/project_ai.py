"""Connect Project Tools to the local llama.cpp router."""

import http.client
import json
import os
import re
import subprocess
import time
from pathlib import Path

UNIT = 'llama-server.service'
# Listens on the router's port and starts it on the first connection.
SOCKET = 'llama-server-proxy.socket'
HOST = '127.0.0.1'
DEFAULT_PORT = 9931
START_TIMEOUT = 20
NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
NOT_DOWNLOADED = ('downloading', 'incomplete')
NO_MODELS = (
    "No chat models are downloaded. Download one from the Assistant's model list."
)


class StartFailed(ValueError):
    """The on-demand model server did not start or answer."""


def systemctl(*args):
    return subprocess.run(
        ['systemctl', '--user', *args, UNIT],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )


def stopped_behind_socket():
    """Whether the router is stopped while its socket listens: connecting
    would start it."""
    result = subprocess.run(
        ['systemctl', '--user', 'is-active', UNIT, SOCKET],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    states = result.stdout.split()
    return (
        len(states) == 2
        and states[0] not in ('active', 'activating', 'reloading')
        and states[1] == 'active'
    )


def reachable_models(port, key):
    """The router's chat models, or None when it is not answering. A router
    stopped behind its socket is not contacted, so checking never starts it."""
    if stopped_behind_socket():
        return None
    try:
        return chat_models(port, key)
    except (OSError, http.client.HTTPException):
        return None


def environment_file():
    config = os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config'
    return Path(config) / 'llama/server/environment.conf'


def read_environment(path):
    """Read the unit's optional KEY=VALUE file, skipping malformed lines."""
    try:
        lines = path.read_text().splitlines()
    except (OSError, ValueError):
        return {}
    values = {}
    for line in lines:
        name, separator, value = line.strip().partition('=')
        name, value = name.strip(), value.strip()
        if not separator or not NAME.fullmatch(name):
            continue
        if value[:1] in ('"', "'"):
            if len(value) < 2 or value[-1] != value[0]:
                continue
            value = value[1:-1]
        values[name] = value
    return values


def connection():
    path = environment_file()
    values = read_environment(path)
    port = values.get('LLAMA_ARG_PORT', str(DEFAULT_PORT))
    if not (port.isascii() and port.isdigit() and 1 <= int(port) <= 65535):
        raise ValueError(f'Invalid LLAMA_ARG_PORT in {path}.')
    key = os.environ.get('LLAMA_API_KEY') or values.get('LLAMA_API_KEY', '')
    return int(port), key


def chat_models(port, key):
    """Return usable curated chat presets; listing never wakes or loads a model."""
    headers = {'Authorization': f'Bearer {key}'} if key else {}
    # A direct loopback connection avoids HTTP proxies and redirects.
    conn = http.client.HTTPConnection(HOST, port, timeout=2)
    try:
        conn.request('GET', '/models', headers=headers)
        with conn.getresponse() as response:
            if response.status == 503:
                raise ConnectionError('llama.cpp is not ready.')
            if response.status in (401, 403):
                raise ValueError('llama.cpp rejected the API key.')
            if response.status != 200:
                raise ValueError(f'llama.cpp returned HTTP {response.status}.')
            rows = json.load(response)['data']
        models = {
            row['id']
            for row in rows
            if row.get('source') == 'preset'
            and 'chat' in row.get('tags', ())
            and row.get('context_length') is not None
            and row['status']['value'] not in NOT_DOWNLOADED
        }
        return sorted(models, key=str.casefold)
    except (KeyError, TypeError, AttributeError, json.JSONDecodeError) as error:
        raise ValueError(
            'Invalid response from the llama.cpp models endpoint.'
        ) from error
    finally:
        conn.close()


def start_router(port, key):
    """Start the on-demand user unit and return its chat models once it answers."""
    result = systemctl('start', '--no-block')
    if result.returncode:
        raise StartFailed(result.stderr.strip() or 'Could not start llama.cpp.')
    # Type=simple reports started before the HTTP listener is ready.
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        time.sleep(0.4)
        try:
            return chat_models(port, key)
        except (OSError, http.client.HTTPException):
            continue
    raise StartFailed(
        f'llama.cpp did not respond within {START_TIMEOUT} seconds. '
        f'Check journalctl --user -u {UNIT}.'
    )


def answered(models):
    return dict(models=models, can_start=False, message='' if models else NO_MODELS)


def router_status(start=False):
    """Report the router's chat models; only start=True starts the unit."""
    try:
        port, key = connection()
        models = reachable_models(port, key)
        if models is not None:
            return answered(models)
        if not start:
            loaded = systemctl('show', '-p', 'LoadState', '--value')
            can_start = loaded.stdout.strip() == 'loaded'
            message = (
                'The llama.cpp model server is offline.'
                if can_start
                else 'The llama.cpp user service is unavailable.'
            )
            return dict(models=None, can_start=can_start, message=message)
        try:
            return answered(start_router(port, key))
        except StartFailed as error:
            return dict(models=None, can_start=True, message=str(error))
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return dict(models=None, can_start=False, message=str(error))


def open_pi(path):
    """Run interactive Pi with the router as its built-in llama.cpp provider."""
    port, key = connection()
    if reachable_models(port, key) is None:
        print('Starting the llama.cpp model server…', flush=True)
        start_router(port, key)
    env = dict(os.environ, LLAMA_BASE_URL=f'http://{HOST}:{port}')
    if key:
        env['LLAMA_API_KEY'] = key
    return subprocess.run(['pi'], cwd=path, env=env, check=False).returncode
