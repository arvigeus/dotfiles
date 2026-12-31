import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]


class ExecutionTests(unittest.TestCase):
    def test_atomic_helpers_preserve_destinations_when_generation_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root / 'config with spaces'
            script = """source "$1/scripts/config-helpers.sh"
producer() { printf 'partial output'; return 7; }
"$2" "$3" producer
"""
            for helper in ('file_write', 'file_append'):
                for exists in (False, True):
                    with self.subTest(helper=helper, exists=exists):
                        destination.unlink(missing_ok=True)
                        if exists:
                            destination.write_text('original\n')
                        result = subprocess.run(
                            [
                                'bash',
                                '-c',
                                script,
                                'bash',
                                str(REPO),
                                helper,
                                str(destination),
                            ],
                            capture_output=True,
                            text=True,
                        )
                        self.assertEqual(result.returncode, 7, result.stderr)
                        self.assertEqual(destination.exists(), exists)
                        if exists:
                            self.assertEqual(destination.read_text(), 'original\n')
                        self.assertEqual(list(root.glob('*.tmp.*')), [])
            subprocess.run(
                [
                    'bash',
                    '-c',
                    """source "$1/scripts/config-helpers.sh"
file_write "$2" printf '%s\\n' first
file_append "$2" <<'TEXT'
second
TEXT
""",
                    'bash',
                    str(REPO),
                    str(destination),
                ],
                check=True,
            )
            self.assertEqual(destination.read_text(), 'first\nsecond\n')

    def test_cargo_packages_install_as_the_user_outside_the_staging_home(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            commands = root / 'bin'
            commands.mkdir()
            home = root / 'real home'
            home.mkdir()
            log = root / 'calls.jsonl'
            config = root / 'config.json'
            config.write_text(
                json.dumps(
                    {
                        'extra': {
                            'aur_packages': [],
                            'cargo_packages': ['tokei', 'just'],
                            'flatpak': {'remotes': {}, 'packages': []},
                        }
                    }
                )
            )
            (commands / 'getent').write_text(
                '#!/bin/sh\nprintf \'%s\\n\' "$ACCOUNT_RECORD"\n'
            )
            (commands / 'runuser').write_text(
                '#!/usr/bin/python3\nimport json,os,sys\nwith open(os.environ["CALL_LOG"],"a") as out: out.write(json.dumps(sys.argv[1:])+"\\n")\n'
            )
            for command in commands.iterdir():
                command.chmod(0o755)
            environment = dict(
                os.environ,
                PATH=str(commands) + ':' + os.environ['PATH'],
                HOME=str(root / 'staging'),
                CARGO_HOME=str(root / 'staging/cargo'),
                RUSTUP_HOME=str(root / 'staging/rustup'),
                ACCOUNT_RECORD=f'tester:x:1000:1000::{home}:/bin/bash',
                CALL_LOG=str(log),
            )

            def install():
                return subprocess.run(
                    [
                        'bash',
                        str(REPO / 'scripts/extra-packages.sh'),
                        str(config),
                        'tester',
                    ],
                    env=environment,
                    capture_output=True,
                    text=True,
                )

            result = install()
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual(len(calls), 2)
            for call, crate in zip(calls, ['tokei', 'just']):
                self.assertEqual(call[:3], ['-u', 'tester', '--'])
                self.assertIn('HOME=' + str(home), call)
                self.assertIn('CARGO_HOME=' + str(home / '.local/share/cargo'), call)
                self.assertIn('RUSTUP_HOME=' + str(home / '.local/share/rustup'), call)
                self.assertEqual(
                    call[-5:], ['cargo', 'install', '--locked', '--', crate]
                )
                self.assertFalse(any('staging' in value for value in call))

            # A fresh rustup installation must be usable before any crate builds.
            data = json.loads(config.read_text())
            data['packages'] = ['rustup']
            config.write_text(json.dumps(data))
            log.unlink()
            result = install()
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual(len(calls), 4)
            setup = calls[0][calls[0].index('rustup') :]
            self.assertEqual(setup[:4], ['rustup', 'toolchain', 'install', 'stable'])
            self.assertEqual(setup[setup.index('--profile') + 1], 'default')
            for component in ('clippy', 'rustfmt', 'rust-src', 'rust-analyzer'):
                self.assertIn(('--component', component), list(zip(setup, setup[1:])))
            self.assertEqual(calls[1][-3:], ['rustup', 'default', 'stable'])
            for call in calls:
                self.assertEqual(call[:3], ['-u', 'tester', '--'])
                self.assertIn('HOME=' + str(home), call)
                self.assertIn('CARGO_HOME=' + str(home / '.local/share/cargo'), call)
                self.assertIn('RUSTUP_HOME=' + str(home / '.local/share/rustup'), call)
                self.assertFalse(any('staging' in value for value in call))
            self.assertEqual(
                calls[2][-5:], ['cargo', 'install', '--locked', '--', 'tokei']
            )
            self.assertEqual(
                calls[3][-5:], ['cargo', 'install', '--locked', '--', 'just']
            )

            # A failed toolchain download must stop before invoking Cargo.
            with (commands / 'runuser').open('a') as runner:
                runner.write('sys.exit(7 if "toolchain" in sys.argv else 0)\n')
            log.unlink()
            result = install()
            self.assertEqual(result.returncode, 7, result.stderr)
            calls = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual(len(calls), 1)

    def test_failed_uv_inventory_never_uninstalls_managed_tools(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / '.local/state/dotfiles/uv-tools'
            state.parent.mkdir(parents=True)
            state.write_text('keep-me\n')
            config = root / 'config.json'
            for name, command in {
                'getent': 'echo "tester:x:1000:1000::$HOME:/bin/bash"',
                'runuser': 'echo "$@" >> "$HOME/calls"',
                'install': 'exit 0',
                'id': 'echo tester',
                'chown': 'exit 0',
            }.items():
                script = root / name
                script.write_text(f'#!/bin/sh\n{command}\n')
                script.chmod(0o755)

            def apply_tools(tools):
                config.write_text(
                    json.dumps(
                        {
                            'extra': {
                                'aur_packages': [],
                                'flatpak': {'remotes': {}, 'packages': []},
                                'uv_tools': tools,
                            }
                        }
                    )
                )
                return subprocess.run(
                    [
                        'bash',
                        str(REPO / 'scripts/extra-packages.sh'),
                        str(config),
                        'tester',
                    ],
                    env=dict(
                        os.environ, HOME=str(root), PATH=f'{root}:' + os.environ['PATH']
                    ),
                    capture_output=True,
                    text=True,
                )

            for invalid in (False, [{'name': 'first', 'source': 'first'}, 42]):
                with self.subTest(tools=invalid):
                    self.assertNotEqual(apply_tools(invalid).returncode, 0)
                    self.assertFalse((root / 'calls').exists())
                    self.assertEqual(state.read_text(), 'keep-me\n')
            result = apply_tools([])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('uv tool uninstall keep-me', (root / 'calls').read_text())
            self.assertFalse(state.read_text().strip())

    def test_xdg_folders_are_published_without_staging_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            staging = root / 'staging home'
            home = root / 'installed home'
            config = staging / '.config'
            config.mkdir(parents=True)
            module = REPO / 'modules/base/xdg'
            shutil.copyfile(
                module / 'files/home/.config/user-dirs.dirs', config / 'user-dirs.dirs'
            )
            env = dict(os.environ, HOME=str(staging), XDG_CONFIG_HOME=str(config))
            for _ in range(2):
                subprocess.run(
                    ['bash', str(module / 'scripts/45_user-directories.sh')],
                    env=env,
                    check=True,
                )
            subprocess.run(
                [
                    'python3',
                    str(REPO / 'scripts/publish-home.py'),
                    str(staging),
                    str(home),
                    str(os.getuid()),
                    str(os.getgid()),
                ],
                check=True,
            )
            for name in (
                'Desktop',
                'Downloads',
                'Documents',
                'Music',
                'Pictures',
                'Videos',
                'Templates',
                'Public',
                'Projects',
            ):
                self.assertTrue((home / name).is_dir(), name)
                self.assertEqual((home / name).stat().st_uid, os.getuid())
            user_dirs = (home / '.config/user-dirs.dirs').read_text()
            self.assertIn('XDG_DOWNLOAD_DIR="$HOME/Downloads"', user_dirs)
            self.assertNotIn(str(staging), user_dirs)

    def test_configure_runs_hooks_from_checkout_and_is_repeatable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / 'home'
            home.mkdir()
            repo = root / 'repo'
            repo.mkdir()
            shutil.copytree(REPO / 'scripts', repo / 'scripts')
            shutil.copy(REPO / 'generate-config.py', repo)
            (repo / 'host').write_text('vm\n')
            host = repo / 'modules/hosts/vm'
            host.mkdir(parents=True)
            (host / 'config.json').write_text('{"hostname": "vm"}')
            module = repo / 'modules/example'
            assets = module / 'files/home/.config'
            assets.mkdir(parents=True)
            (assets / 'plain.conf').write_text('plain\n')
            links = repo / 'modules/linked/symlinks/home/.config'
            links.mkdir(parents=True)
            (links / 'linked.conf').write_text('linked\n')
            system_link = root / 'system/linked.conf'
            (module / 'config.json').write_text(
                json.dumps(
                    {
                        'packages': ['git'],
                        'extra': {
                            'symlinks': [
                                {
                                    'source': 'modules/linked/symlinks/home/.config/linked.conf',
                                    'target': str(system_link),
                                }
                            ]
                        },
                    }
                )
            )
            hook = module / 'scripts/50_example.sh'
            hook.parent.mkdir()
            hook.write_text(
                'repo_dir=${DOTFILES_REPO:?}\n'
                '[[ $PWD == "$repo_dir" && $USERNAME == "$1" && $DOTFILES_DESKTOP == hyprland ]]\n'
                'source "$repo_dir/scripts/config-helpers.sh"\n'
                'file_write "$HOME/.config/generated.conf" printf "%s\\n" "$1"\n'
            )
            for name in ('prerequisite.sh', 'pre.sh'):
                (module / name).write_text(
                    '[[ $PWD == "$DOTFILES_REPO" && $USERNAME == "$1" && $DOTFILES_DESKTOP == hyprland ]]\n'
                )
            subprocess.run(
                ['python3', str(repo / 'generate-config.py')],
                check=True,
                capture_output=True,
            )
            config = json.loads((repo / 'user-configuration.json').read_text())
            self.assertEqual(
                config['extra']['scripts'], ['modules/example/scripts/50_example.sh']
            )
            self.assertEqual(len(config['custom_commands']), 1)
            # The test runs the real executor unprivileged, without touching /run.
            configure = repo / 'scripts/configure.sh'
            configure.write_text(
                configure.read_text()
                .replace('[[ $EUID == 0 ]]', ':', 1)
                .replace(
                    '/run/system-configuration.json', str(root / 'configuration.json')
                )
            )
            commands = root / 'bin'
            commands.mkdir()
            record = f'tester:x:{os.getuid()}:{os.getgid()}::{home}:/bin/bash'
            (commands / 'getent').write_text(f"#!/bin/sh\nprintf '%s\\n' '{record}'\n")
            (commands / 'chown').write_text('#!/bin/sh\nexit 0\n')
            for command in commands.iterdir():
                command.chmod(0o755)
            env = dict(
                os.environ,
                PATH=str(commands) + ':' + os.environ['PATH'],
                SUDO_USER='tester',
                CONFIG_MODE='live',
                DOTFILES_STATE_DIR=str(root / 'state'),
            )
            # The rootless executor fixture owns its synthetic system paths.
            assets_module = repo / 'scripts/reconcile_assets.py'
            assets_module.write_text(
                'import os\n'
                + assets_module.read_text().replace(
                    'entries.append((prepared, target, 0, 0))',
                    'entries.append((prepared, target, os.getuid(), os.getgid()))',
                )
            )
            for action in ('--check', '--pre'):
                subprocess.run(
                    ['bash', str(configure), action], env=env, cwd=root, check=True
                )

            def execute(expected_status=0):
                (root / 'configuration.json').unlink(missing_ok=True)
                (root / 'configuration.json').symlink_to(
                    repo / 'user-configuration.json'
                )
                command = config['custom_commands'][0].replace(
                    '/run/system-configuration.json', str(root / 'configuration.json')
                )
                result = subprocess.run(
                    ['bash', '-c', command],
                    env=env,
                    cwd=root,
                    text=True,
                    capture_output=True,
                )
                self.assertEqual(result.returncode, expected_status, result.stderr)

            for _ in range(2):
                execute()
                self.assertEqual(
                    (home / '.config/generated.conf').read_text(), 'tester\n'
                )
                self.assertFalse((home / '.config/plain.conf').is_symlink())
                self.assertEqual((home / '.config/plain.conf').read_text(), 'plain\n')
                self.assertEqual(
                    (home / '.config/linked.conf').resolve(), links / 'linked.conf'
                )
                self.assertEqual(system_link.resolve(), links / 'linked.conf')
                self.assertEqual((assets / 'plain.conf').read_text(), 'plain\n')
            # A missing home link source must abort before publication.
            manifest = repo / 'user-configuration.json'
            broken = json.loads(manifest.read_text())
            for entry in broken['extra']['symlinks']:
                if entry['target'].startswith('home/'):
                    entry['source'] = 'missing'
            manifest.write_text(json.dumps(broken))
            execute(expected_status=1)
            self.assertEqual(
                (home / '.config/linked.conf').resolve(), links / 'linked.conf'
            )
            manifest.write_text(json.dumps(config))

            # Hook edits apply without regenerating the configuration.
            hook.write_text(
                hook.read_text().replace(
                    'printf "%s\\n" "$1"', 'printf "%s\\n" "edited $1"'
                )
            )
            execute()
            self.assertEqual(
                (home / '.config/generated.conf').read_text(), 'edited tester\n'
            )
            # Installation continues from the user's own checkout before linking assets.
            env['CONFIG_MODE'] = 'install'
            execute()
            checkout = home / 'Projects/dotfiles'
            self.assertEqual((checkout / 'host').read_text(), 'vm\n')
            self.assertEqual(
                (home / '.config/linked.conf').resolve(),
                checkout / 'modules/linked/symlinks/home/.config/linked.conf',
            )
            self.assertEqual(
                system_link.resolve(),
                checkout / 'modules/linked/symlinks/home/.config/linked.conf',
            )

    def test_validation_invokes_only_archinstall_dry_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / 'args'
            for name, body in (
                ('sudo', 'exec "$@"'),
                ('archinstall', 'printf "%s\\n" "$@" > "$ARG_LOG"'),
            ):
                command = root / name
                command.write_text('#!/bin/sh\n' + body + '\n')
                command.chmod(0o755)
            env = dict(
                os.environ, PATH=str(root) + ':' + os.environ['PATH'], ARG_LOG=str(log)
            )
            subprocess.run(['bash', str(REPO / 'validate.sh')], env=env, check=True)
            args = log.read_text().splitlines()
            self.assertIn('--dry-run', args)
            self.assertIn('--silent', args)
            self.assertIn('--offline', args)
            self.assertNotIn('--plugin', args)

    def test_bootstrap_plugin_stages_assets_without_scratchpad(self):
        spec = importlib.util.spec_from_file_location(
            'copy_checkout', REPO / 'scripts/copy-checkout.py'
        )
        plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'repo'
            (source / 'scripts').mkdir(parents=True)
            (source / 'user-configuration.json').write_text('{}')
            (source / '__pycache__').mkdir()
            (source / 'modules').mkdir()
            (source / 'modules/asset').write_text('asset')
            target = root / 'target'
            target.mkdir()
            with patch.object(
                plugin, '__file__', str(source / 'scripts/copy-checkout.py')
            ):
                plugin.Plugin().on_install(SimpleNamespace(target=target))
            staged = target / 'root/system-configuration'
            self.assertTrue((staged / 'modules/asset').is_file())
            self.assertFalse((staged / '__pycache__').exists())
            self.assertEqual(
                os.readlink(target / 'run/system-configuration.json'),
                '/root/system-configuration/user-configuration.json',
            )


class LiveParserTests(unittest.TestCase):
    def test_installation_only_configuration_is_never_passed_to_live_parser(self):
        spec = importlib.util.spec_from_file_location(
            'apply_config', REPO / 'scripts/apply-config.py'
        )
        executor = importlib.util.module_from_spec(spec)
        with patch.object(sys, 'path', [str(REPO / 'scripts'), *sys.path]):
            spec.loader.exec_module(executor)
        captured = {}

        class ArchConfig:
            @classmethod
            def from_config(cls, raw, args):
                captured.update(raw)
                return raw

        module = ModuleType('archinstall.lib.args')
        module.ArchConfig = ArchConfig
        module.Arguments = SimpleNamespace
        with patch.dict(sys.modules, {'archinstall.lib.args': module}):
            executor.native_config(
                {
                    'hostname': 'vm',
                    'packages': ['git'],
                    'disk_config': {'wipe': True},
                    'bootloader_config': {},
                    'auth_config': {},
                    'extra': {},
                    'custom_commands': [],
                }
            )
        self.assertEqual(captured, {'hostname': 'vm', 'packages': ['git']})


if __name__ == '__main__':
    unittest.main()
