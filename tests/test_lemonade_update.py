"""Lemonade maintenance stays local, preserves running work and waits for updates."""

from contextlib import redirect_stderr, redirect_stdout
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
SOURCE = REPO / 'modules/ai/lemonade/files/home/.local/bin/lemonade-update'
loader = importlib.machinery.SourceFileLoader('lemonade_update', str(SOURCE))
spec = importlib.util.spec_from_loader(loader.name, loader)
updater = importlib.util.module_from_spec(spec)
loader.exec_module(updater)


def catalogue(state='update_required'):
    return {
        'recipes': {
            'llamacpp': {
                'backends': {
                    'rocm': {
                        'state': state,
                        'action': 'do not execute this server text',
                    },
                    'vulkan': {'state': 'installed'},
                    'cpu': {'state': 'installable'},
                    'cuda': {'state': 'unsupported'},
                    'halobox': {'state': 'action_required'},
                }
            },
            'whispercpp': {
                'backends': {
                    'cpu': {
                        'state': 'update_available'
                        if state != 'installed'
                        else 'installed'
                    }
                }
            },
        }
    }


class LemonadeUpdateTests(unittest.TestCase):
    def exercise(
        self, check=False, pending=True, remaining=False, model_code=0, backend_code=0
    ):
        output = io.StringIO()
        env = {'LEMONADE_API_KEY': 'fixture secret'}
        responses = [catalogue() if pending else catalogue('installed')]
        if pending and not check:
            responses.append(catalogue() if remaining else catalogue('installed'))

        def run(argv, **kwargs):
            self.assertEqual(kwargs['env'], env)
            code = model_code if 'update-models' in argv else backend_code
            return subprocess.CompletedProcess(argv, code)

        with (
            patch.object(updater.os, 'geteuid', return_value=1000),
            patch.object(updater, 'settings', return_value=(14200, env)),
            patch.object(updater, 'connect') as connect,
            patch.object(updater, 'query', side_effect=responses),
            patch.object(updater.subprocess, 'run', side_effect=run) as calls,
            redirect_stdout(output),
            redirect_stderr(output),
        ):
            code = updater.update(check)
        connect.assert_called_once_with(14200, env, check)
        return code, [call.args[0] for call in calls.call_args_list], output.getvalue()

    def test_updates_only_existing_backends_then_waits_for_downloaded_models(self):
        code, commands, _ = self.exercise()
        base = ['lemonade', '--no-discovery', '--host', '127.0.0.1', '--port', '14200']
        self.assertEqual(code, 0)
        self.assertEqual(
            commands,
            [
                [*base, 'backends', 'install', 'llamacpp:rocm'],
                [*base, 'backends', 'install', 'whispercpp:cpu'],
                [*base, 'update-models', '--wait'],
            ],
        )

    def test_preview_checks_models_without_installing_backends(self):
        code, commands, output = self.exercise(check=True)
        self.assertEqual(code, 0)
        self.assertEqual(len(commands), 1)
        self.assertEqual(commands[0][-3:], ['update-models', '--wait', '--check'])
        self.assertIn('Would update backend llamacpp:rocm', output)

    def test_failures_are_reported_without_suppressing_independent_updates(self):
        for options in ({'remaining': True}, {'model_code': 1}, {'backend_code': 1}):
            with self.subTest(options=options):
                code, commands, _ = self.exercise(**options)
                self.assertEqual(code, 1)
                self.assertEqual(len(commands), 3)
                self.assertEqual(commands[-1][-2:], ['update-models', '--wait'])
        self.assertEqual(self.exercise(pending=False)[0], 0)

    def test_invalid_backend_names_do_not_become_commands(self):
        with self.assertRaisesRegex(ValueError, 'invalid backend'):
            updater.backend_updates(
                {
                    'recipes': {
                        'llamacpp': {
                            'backends': {
                                '--force': {'state': 'update_available'},
                            }
                        }
                    }
                }
            )

    def connect(
        self, status, installed='2', check=False, downloads=None, system='inactive'
    ):
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            stdout = f'lemond version {installed}' if argv[0] == 'lemond' else system
            return subprocess.CompletedProcess(argv, 0, stdout=stdout)

        with (
            patch.object(updater.subprocess, 'run', side_effect=run),
            patch.object(updater, 'health', return_value=status) as health,
            patch.object(updater, 'query', return_value=downloads or []),
            redirect_stdout(io.StringIO()),
        ):
            updater.connect(13305, {}, check)
        return calls, health

    def test_new_server_is_started_and_current_server_is_not_restarted(self):
        calls, health = self.connect({'version': '2'})
        self.assertIn(['systemctl', '--user', 'start', 'lemond.service'], calls)
        self.assertFalse(any('restart' in call for call in calls))
        self.assertEqual(health.call_count, 1)

    def test_stale_idle_server_restarts_and_waits_for_new_version(self):
        calls, health = self.connect(
            {'version': '1', 'all_models_loaded': [{'model_name': 'local'}]}
        )
        self.assertIn(['systemctl', '--user', 'restart', 'lemond.service'], calls)
        health.assert_called_with(13305, {}, '2')

    def test_busy_or_pinned_stale_server_is_never_restarted(self):
        cases = [
            ({'all_models_loaded': [{flag: True}]}, {})
            for flag in ('is_busy', 'is_streaming', 'pinned')
        ] + [
            ({}, {'downloads': [{'status': 'downloading'}]}),
            ({'model_sync': {'status': 'in_progress'}}, {}),
            ({}, {'check': True}),
        ]
        for state, options in cases:
            with self.subTest(state=state, options=options):
                with patch.object(updater.subprocess, 'run') as run:
                    # Inspect the actual mocked command log even when connect raises.
                    run.return_value = subprocess.CompletedProcess(
                        [], 0, stdout='inactive'
                    )
                    with (
                        patch.object(
                            updater, 'health', return_value={'version': 'old', **state}
                        ),
                        patch.object(
                            updater, 'query', return_value=options.get('downloads', [])
                        ),
                        self.assertRaisesRegex(RuntimeError, 'Restart it when idle'),
                    ):
                        updater.connect(13305, {}, options.get('check', False))
                    self.assertFalse(
                        any('restart' in call.args[0] for call in run.call_args_list)
                    )

    def test_system_instance_and_root_are_refused(self):
        with self.assertRaisesRegex(RuntimeError, 'system Lemonade'):
            self.connect({'version': '2'}, system='active')
        with patch.object(updater.os, 'geteuid', return_value=0):
            with self.assertRaisesRegex(RuntimeError, 'without sudo'):
                updater.update()

    def test_settings_read_port_and_credentials_without_evaluating_shell(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'lemonade'
            config.mkdir()
            (config / 'config.json').write_text(json.dumps({'port': 14200}))
            (config / 'lemond.conf').write_text(
                'LEMONADE_API_KEY="file key"\n'
                "LEMONADE_ADMIN_API_KEY='$(touch /tmp/not-executed)'\n"
                'UNRELATED=value\n'
            )
            with patch.dict(
                os.environ,
                {'XDG_CONFIG_HOME': directory, 'LEMONADE_API_KEY': 'environment key'},
                clear=True,
            ):
                port, env = updater.settings()
            self.assertEqual(port, 14200)
            self.assertEqual(env['LEMONADE_API_KEY'], 'environment key')
            self.assertEqual(
                env['LEMONADE_ADMIN_API_KEY'], '$(touch /tmp/not-executed)'
            )
            self.assertNotIn('UNRELATED', env)
            (config / 'config.json').write_text('{"port":true}')
            with patch.dict(os.environ, XDG_CONFIG_HOME=directory):
                with self.assertRaisesRegex(ValueError, 'Invalid Lemonade port'):
                    updater.settings()


if __name__ == '__main__':
    unittest.main()
