"""Direct JSON commands with bounded timeouts and owned process groups."""

import json
import os
import re
import signal
import subprocess
import threading
import time
import urllib.parse

from integrations.providers import ProviderError

MAX_OUTPUT_BYTES = 8 * 1024 * 1024


def safe_url(value):
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 for c in value):
        return ''
    try:
        parsed = urllib.parse.urlsplit(value)
        if (
            parsed.scheme.lower() in ('https', 'http')
            and parsed.hostname
            and parsed.username is None
            and parsed.password is None
        ):
            _ = (
                parsed.port
            )  # Validate the optional port before handing the URL to a browser.
            return value
    except ValueError:
        pass
    return ''


def diagnostic(value, provider):
    """Keep diagnostics short, without echoing environment values or URLs."""
    value = str(value or '')
    for secret in sorted(set(provider['env'].values()), key=len, reverse=True):
        if secret:
            value = value.replace(secret, '[redacted]')
    value = re.sub(r'(?:[a-zA-Z][a-zA-Z0-9+.-]*://|www\.)\S+', '[URL omitted]', value)
    return ' '.join(value.split())[:200]


def _invalid_constant(_value):
    raise ValueError('Invalid JSON constant')


class CommandRunner:
    def __init__(self, timeout=25, label='Command'):
        self.timeout = timeout
        self.label = label
        self._lock = threading.Lock()
        self._processes = set()
        self._closed = False

    @staticmethod
    def _kill(process):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def close(self):
        with self._lock:
            self._closed = True
            for process in self._processes:
                self._kill(process)

    def call(self, provider, request, *, timeout=None, cancelled=None, on_poll=None):
        env = os.environ.copy()
        env.update(provider['env'])
        if provider.get('settings'):
            request = dict(request, settings=provider['settings'])
        if cancelled:
            cancelled()
        process = None
        try:
            with self._lock:
                if self._closed:
                    raise ProviderError(self.label + ' provider service stopped.')
                process = subprocess.Popen(
                    provider['command'],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=env,
                    start_new_session=True,
                )
                self._processes.add(process)
            try:
                limit = (
                    min(self.timeout, provider.get('timeout', self.timeout))
                    if timeout is None
                    else timeout
                )
                payload = (json.dumps(request, ensure_ascii=False) + '\n').encode()
                if cancelled is None and on_poll is None:
                    stdout, stderr = process.communicate(payload, timeout=limit)
                else:
                    deadline = time.monotonic() + limit
                    sent = False
                    while True:
                        if cancelled:
                            cancelled()
                        if on_poll:
                            on_poll()
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise subprocess.TimeoutExpired(process.args, limit)
                        try:
                            stdout, stderr = process.communicate(
                                None if sent else payload,
                                timeout=min(0.25, remaining),
                            )
                            break
                        except subprocess.TimeoutExpired:
                            sent = True
                    if cancelled:
                        cancelled()
                    if on_poll:
                        on_poll()
            except subprocess.TimeoutExpired:
                self._kill(process)
                process.communicate()
                raise ProviderError('Command timed out. Try again.') from None
            if len(stdout) > MAX_OUTPUT_BYTES:
                raise ProviderError('Command returned too much output.')
            try:
                payload = json.loads(stdout, parse_constant=_invalid_constant)
            except (ValueError, UnicodeDecodeError):
                detail = (
                    diagnostic(stderr.decode(errors='replace'), provider)
                    if process.returncode
                    else ''
                )
                if process.returncode:
                    raise ProviderError(
                        'Command failed' + (': ' + detail if detail else '.')
                    ) from None
                raise ProviderError(
                    'Command must return exactly one JSON object.'
                ) from None
            if (
                not isinstance(payload, dict)
                or type(payload.get('success')) is not bool
            ):
                raise ProviderError('Command returned an invalid response.')
            if payload['success'] is False:
                raise ProviderError(
                    diagnostic(payload.get('error'), provider)
                    or 'Provider request failed.'
                )
            if process.returncode:
                raise ProviderError('Command exited unsuccessfully.')
            return payload
        except OSError:
            raise ProviderError(
                'Cannot start provider command. Check its configuration.'
            ) from None
        finally:
            if process is not None:
                self._kill(process)
                if process.returncode is None:
                    # Cancellation can interrupt communicate while the child is live.
                    process.communicate()
                with self._lock:
                    self._processes.discard(process)


def export_stream(name, url, user_agent='', referrer=''):
    """Write a private, unique single-stream playlist in the user's Downloads."""
    import tempfile
    from pathlib import Path

    if not safe_url(url):
        raise ProviderError('No valid stream URL is available.')
    folder = Path.home() / 'Downloads'
    try:
        result = subprocess.run(
            ['xdg-user-dir', 'DOWNLOAD'], capture_output=True, text=True, timeout=2
        )
        if result.returncode == 0 and os.path.isabs(result.stdout.strip()):
            folder = Path(result.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        pass
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    label = ' '.join(str(name).split())[:100]
    prefix = re.sub(r'[^\w -]', '_', label)[:40] or 'stream'
    lines = ['#EXTM3U', '#EXTINF:-1,' + label]
    for option, value in [('http-user-agent', user_agent), ('http-referrer', referrer)]:
        if value:
            lines.append('#EXTVLCOPT:' + option + '=' + ' '.join(value.split()))
    with tempfile.NamedTemporaryFile(
        dir=folder,
        prefix=prefix + '-',
        suffix='.m3u8',
        mode='w',
        encoding='utf-8',
        delete=False,
    ) as output:
        output.write('\n'.join([*lines, url, '']))
        return dict(path=output.name)
