"""The provider registry is independent of media records and QML."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

import support

sys.path.insert(0, str(support.DESKTOP))
from integrations.providers import ProviderError, native, registry, require
from integrations.command import CommandRunner


class RegistryTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.space = self.root / 'spaces/example'
        self.config = self.space / 'providers.json'
        self.credentials = self.root / 'providers/credentials.json'
        self.manifest = self.space / 'providers/external/manifest.json'
        self.builtins = {
            'public': native('Public', 'browse', 'resolve', implementation=self)
        }
        self.command = [
            sys.executable,
            '-c',
            'import json,os,sys;print(json.dumps(dict(success=True,key=os.environ["TOKEN"],settings=json.load(sys.stdin)["settings"])))',
        ]
        self.package = dict(
            id='external',
            name='External',
            api_version=1,
            capabilities=['browse', 'resolve'],
            command=self.command,
        )
        self.write(self.manifest, self.package)

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600)
        path.write_text(json.dumps(data))

    def load(self):
        return registry(self.space, self.builtins, packages=('browse', 'resolve'))

    def test_explicit_enable_and_capability_filter(self):
        self.assertIs(require(self.load(), 'browse'), self)
        self.write(self.config, dict(providers=[]))
        self.assertEqual(self.load(), {})
        self.write(
            self.config,
            dict(
                providers=[
                    dict(id='external', capabilities=['resolve']),
                    dict(id='public'),
                ]
            ),
        )
        result = self.load()
        self.assertEqual(list(result), ['external', 'public'])
        self.assertEqual(result['external']['capabilities'], ['resolve'])
        with self.assertRaises(ProviderError):
            require(result, 'resolve')

    def test_credentials_are_explicit_private_and_per_instance(self):
        self.write(self.credentials, dict(EXAMPLE='fixture', OTHER='unrelated'))
        self.write(
            self.config,
            dict(
                providers=[
                    dict(id='public', env={'TOKEN': 'other'}),
                    dict(
                        id='external',
                        env=dict(TOKEN={'credential': 'EXAMPLE'}),
                        settings={'limit': 2},
                    ),
                ]
            ),
        )
        result = self.load()
        self.assertEqual(result['public']['env'], {'TOKEN': 'other'})
        self.assertEqual(result['external']['env'], {'TOKEN': 'fixture'})
        runner = CommandRunner(label='Fixture')
        self.addCleanup(runner.close)
        response = runner.call(result['external'], dict(op='browse'))
        self.assertEqual(
            response, dict(success=True, key='fixture', settings={'limit': 2})
        )
        self.credentials.chmod(0o644)
        with self.assertRaisesRegex(ProviderError, '0600'):
            self.load()
        self.credentials.chmod(0o600)
        self.write(self.credentials, dict(OTHER='unrelated'))
        with self.assertRaises(ProviderError):
            self.load()

    def test_broken_registry_link_does_not_silently_enable_defaults(self):
        self.config.symlink_to(self.root / 'missing.json')
        with self.assertRaisesRegex(ProviderError, 'Missing providers.json'):
            self.load()

    def test_duplicate_fields_are_rejected_without_echoing_values(self):
        self.config.write_text('{"providers":[], "providers":[{"id":"private"}]}')
        with self.assertRaises(ProviderError) as error:
            self.load()
        self.assertNotIn('private', str(error.exception))
        self.write(
            self.config,
            dict(providers=[dict(id='public', env=dict(TOKEN={'credential': 'X'}))]),
        )
        self.write(self.credentials, {})
        self.credentials.write_text('{"X":"secret","X":"another"}')
        with self.assertRaises(ProviderError) as error:
            self.load()
        self.assertNotIn('secret', str(error.exception))

    def test_manifest_id_version_and_capabilities_are_checked(self):
        self.write(self.config, dict(providers=[dict(id='external')]))
        for change in [
            dict(id='other'),
            dict(api_version=True),
            dict(command='unsafe'),
            dict(capabilities=['unavailable']),
            dict(capabilities=[]),
        ]:
            self.write(self.manifest, self.package | change)
            with self.subTest(change=change), self.assertRaises(ProviderError):
                self.load()
        self.write(self.manifest, self.package)
        for change in [
            dict(capabilities=['unknown']),
            dict(capabilities=[]),
            dict(env_file='unused'),
            dict(env={'TOKEN': 123}),
            dict(id='../other'),
        ]:
            self.write(self.config, dict(providers=[dict(id='external') | change]))
            with self.subTest(change=change), self.assertRaises(ProviderError):
                self.load()

    def test_native_package_requires_explicit_trust_and_loads_only_on_invocation(self):
        from integrations.providers import invoke

        package = self.manifest.parent
        marker = package / 'loaded'
        source = package / 'provider.py'
        source.touch(mode=0o600)
        source.write_text("""from pathlib import Path
Path(__file__).with_name("loaded").touch()
def handle(request, *, settings, env, timeout):
    if request["op"]=="fail":
        raise ValueError(env["TOKEN"])
    return dict(limit=settings["limit"],timeout=timeout)
""")
        manifest = dict(self.package, runtime='python')
        del manifest['command']
        self.write(self.manifest, manifest)
        entry = dict(
            id='external', env=dict(TOKEN='private-value'), settings=dict(limit=1)
        )
        self.write(self.config, dict(providers=[entry]))
        with self.assertRaisesRegex(ProviderError, 'runtime'):
            self.load()
        self.write(self.config, dict(providers=[dict(entry, runtime='python')]))
        provider = self.load()['external']
        self.assertFalse(marker.exists())
        runner = CommandRunner(timeout=8)
        self.addCleanup(runner.close)
        self.assertEqual(
            invoke(runner, provider, dict(op='browse')), dict(limit=1, timeout=8)
        )
        self.assertTrue(marker.exists())
        with self.assertRaises(ProviderError) as caught:
            invoke(runner, provider, dict(op='fail'))
        self.assertNotIn('private-value', str(caught.exception))
