"""Explicit space registries. Only the owning space can supply native implementations."""

from functools import lru_cache
import importlib.util
import json
import re
from pathlib import Path

from integrations import private


class ProviderError(ValueError):
    pass


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('Duplicate field')
    return fields


def _object(path, *, sensitive=True, optional=False):
    try:
        text, info = private.read(path, follow_symlinks=True)
    except FileNotFoundError:
        if optional and not path.is_symlink():
            return None
        raise ProviderError(f'Missing {path.name}.') from None
    except private.UnreadableFile as error:
        raise ProviderError(str(error)) from None
    if sensitive and not private.owner_only(info):
        raise ProviderError(f'{path.name} must be owned by you with mode 0600.')
    try:
        data = json.loads(text, object_pairs_hook=_unique_fields)
    except ValueError:
        raise ProviderError(
            f'Cannot read {path.name}. Check its JSON syntax.'
        ) from None
    if not isinstance(data, dict):
        raise ProviderError(f'{path.name} must contain a JSON object.')
    return data


def native(name, *capabilities, implementation=None):
    return dict(
        name=name, capabilities=list(capabilities), implementation=implementation
    )


def _environment(values, credentials):
    if not isinstance(values, dict):
        raise ProviderError('Provider env must be an object.')
    result = {}
    for key, value in values.items():
        if not re.fullmatch(r'[a-zA-Z_][a-zA-Z_0-9]*', key):
            raise ProviderError('Invalid provider environment name.')
        if (
            isinstance(value, dict)
            and set(value) == {'credential'}
            and isinstance(value['credential'], str)
        ):
            value = credentials().get(value['credential'])
        if not isinstance(value, str) or '\0' in value:
            raise ProviderError(f'Missing or invalid provider credential for {key}.')
        result[key] = value
    return result


@lru_cache(maxsize=32)
def _python_handler(path):
    """Load only an explicitly trusted package, on its first request."""
    if not private.owner_only(path.stat()):
        raise ProviderError('Native provider.py must be private.')
    spec = importlib.util.spec_from_file_location('space_provider', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.handle


def invoke(runner, provider, request):
    if 'python' not in provider:
        return runner.call(provider, request)
    try:
        handle = _python_handler(provider['python'])
        result = handle(
            request,
            settings=provider['settings'],
            env=provider['env'],
            timeout=provider.get('timeout', runner.timeout),
        )
        if isinstance(result, dict):
            return result
    except Exception:
        # Native exceptions may contain an authenticated URL or credential.
        raise ProviderError('Native provider request failed.') from None
    raise ProviderError('Invalid native provider response.')


def _package(root, key, runtime):
    manifest = _object(root / 'manifest.json', sensitive=runtime == 'python')
    if (
        manifest.get('id') != key
        or type(manifest.get('api_version')) is not int
        or manifest['api_version'] != 1
    ):
        raise ProviderError(f'{key} requires a matching manifest ID and api_version 1.')
    if runtime != manifest.get('runtime', 'command'):
        raise ProviderError(f'Provider runtime mismatch for {key}.')
    if runtime == 'python' and 'command' not in manifest:
        return manifest, {'python': root / 'provider.py'}
    argv = manifest.get('command')
    if (
        runtime != 'command'
        or not isinstance(argv, list)
        or not argv
        or not all(isinstance(x, str) and x and '\0' not in x for x in argv)
    ):
        raise ProviderError(f'{key} requires a nonempty command argument array.')
    return manifest, {'command': [x.replace('{plugin_dir}', str(root)) for x in argv]}


def registry(
    directory, builtins, *, packages=(), adapters=None, space=None, shared_spaces=()
):
    """Return validated descriptors in preference order. Never import discovered files."""
    directory = Path(directory)
    config = _object(directory / 'providers.json', optional=True)
    if config is None:
        config = {'providers': [{'id': key} for key in builtins]}
    rows = config.get('providers')
    if set(config) != {'providers'} or not isinstance(rows, list):
        raise ProviderError('providers.json requires a providers array.')
    secrets = None

    def credentials():
        nonlocal secrets
        if secrets is None:
            secrets = _object(
                directory.parent.parent / 'providers' / 'credentials.json'
            )
        return secrets

    if shared_spaces and space not in shared_spaces:
        raise ProviderError('Invalid registry space.')
    result = {}
    names = set()
    for row in rows:
        if not isinstance(row, dict) or row.keys() - {
            'id',
            'capabilities',
            'env',
            'settings',
            'runtime',
            'adapter',
            'name',
            'space',
        }:
            raise ProviderError('Invalid provider entry.')
        if 'space' in row:
            if row['space'] not in shared_spaces:
                raise ProviderError('Invalid provider space.')
            if row['space'] != space:
                continue
        key = row.get('id')
        if (
            not isinstance(key, str)
            or not re.fullmatch('[a-z][a-z0-9_-]{0,63}', key)
            or key in result
        ):
            raise ProviderError('Providers need unique lowercase IDs.')
        manifest = builtins.get(key)
        extra = {}
        if 'adapter' in row or 'name' in row:
            adapter = row.get('adapter')
            if (
                manifest
                or not isinstance(adapter, str)
                or adapter not in (adapters or {})
            ):
                raise ProviderError(f'Invalid adapter for {key}.')
            manifest = native(row.get('name'), *adapters[adapter])
            extra['adapter'] = adapter
        if manifest is None:
            if not packages:
                raise ProviderError(f'Unknown provider {key}.')
            manifest, extra = _package(
                directory / 'providers' / key, key, row.get('runtime', 'command')
            )
        elif 'runtime' in row:
            raise ProviderError('Runtime selection requires a package.')
        if key in builtins and manifest.get('implementation') is not None:
            extra['implementation'] = manifest['implementation']
        name = manifest.get('name')
        if (
            not isinstance(name, str)
            or not name.strip()
            or not name.isprintable()
            or name.strip() in names
        ):
            raise ProviderError('Provider names must be unique single-line text.')
        names.add(name.strip())
        offered = manifest.get('capabilities')
        enabled = row.get('capabilities', offered)
        for caps in (offered, enabled):
            if (
                not isinstance(caps, list)
                or not caps
                or not all(isinstance(x, str) and x for x in caps)
                or len(set(caps)) != len(caps)
            ):
                raise ProviderError(f'Invalid capabilities for {key}.')
        if set(enabled) - set(offered) or (
            key not in builtins
            and 'adapter' not in extra
            and set(offered) - set(packages)
        ):
            raise ProviderError(f'Unsupported capabilities for {key}.')
        settings = row.get('settings', {})
        if not isinstance(settings, dict):
            raise ProviderError(f'Invalid settings for {key}.')
        result[key] = dict(
            id=key,
            name=name.strip(),
            capabilities=enabled,
            settings=settings,
            env=_environment(row.get('env', {}), credentials),
            **extra,
        )
    return result


def require(entries, capability):
    matches = [
        entry for entry in entries.values() if capability in entry['capabilities']
    ]
    if len(matches) != 1 or 'implementation' not in matches[0]:
        raise ProviderError(
            f'Enable exactly one {capability} provider in providers.json.'
        )
    return matches[0]['implementation']


def external_link(template, **values):
    """Resolve ordered alternatives, rejecting missing or unknown fields."""
    from urllib.parse import quote, urlsplit
    from integrations.command import safe_url

    def replace(match):
        keys = match[1].split('|')
        if not all(key in values for key in keys):
            raise ValueError
        return quote(str(next(values[k] for k in keys if values[k])), safe='')

    try:
        if not isinstance(template, str) or '{' in urlsplit(template).netloc:
            return ''
        url = re.sub(r'\{([^{}]+)\}', replace, template)
        if url.startswith('https://') and not re.search('[{}]', url):
            return safe_url(url)
    except (ValueError, StopIteration):
        pass
    return ''
