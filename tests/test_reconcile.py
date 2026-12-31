"""Reconciliation preserves edits and checkpoints only completed changes."""

import importlib.util
import io
import json
import os
import pwd
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'scripts'))
import reconcile
import reconcile_assets
import reconcile_packages
import reconcile_services


class Answers:
    def __init__(self, *answers):
        self.answers = iter(answers)
        self.messages = []

    def choose(self, message, choices, default):
        self.messages.append(message)
        return next(self.answers, default)


class FileReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / 'source'
        self.source.write_text('repository\n')
        self.target = self.root / 'live/config'
        self.state_dir = self.root / 'state'
        self.entries = [(self.source, self.target, os.getuid(), os.getgid())]

    def sync(self, answers=(), entries=None, dry_run=False):
        state = reconcile.State(self.state_dir, dry_run=dry_run)
        review = Answers(*answers)
        files = reconcile.Files(state, review)
        result = files.sync('test', self.entries if entries is None else entries)
        return result, files, review

    def test_identical_files_keep_mtime_and_clean_updates_ignore_checkout_time(self):
        self.sync()
        timestamp = self.target.stat().st_mtime_ns
        self.sync()
        self.assertEqual(self.target.stat().st_mtime_ns, timestamp)
        self.source.write_text('new repository\n')
        os.utime(self.source, ns=(1, 1))
        self.assertTrue(self.sync()[0])
        self.assertEqual(self.target.read_text(), 'new repository\n')
        backups = list((self.state_dir / 'backups').rglob('config'))
        self.assertEqual([path.read_text() for path in backups], ['repository\n'])

    def test_local_and_simultaneous_edits_require_explicit_review(self):
        self.sync()
        self.target.write_text('local\n')
        complete, _, review = self.sync()
        self.assertFalse(complete)
        self.assertEqual(len(review.messages), 1)
        self.assertEqual(self.target.read_text(), 'local\n')
        self.source.write_text('both changed\n')
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertTrue(self.sync(('d', 'r'))[0])
        self.assertIn('-local', output.getvalue())
        self.assertEqual(self.target.read_text(), 'both changed\n')
        self.assertTrue(
            any(
                path.read_text() == 'local\n'
                for path in (self.state_dir / 'backups').rglob('config')
            )
        )

    def test_unchanged_files_skip_manifest_serialization(self):
        self.sync()
        with patch.object(reconcile.State, 'save') as save:
            self.assertTrue(self.sync()[0])
            save.assert_not_called()

    def test_home_preview_matches_staging_for_modes_and_link_targets(self):
        alias = self.root / 'alias'
        alias.symlink_to(self.source)
        config = {
            'extra': {
                'files': [dict(source='alias', target='home/copied', mode='0600')],
                'symlinks': [dict(source='alias', target='home/linked')],
            }
        }
        home = self.root / 'home'

        def differences():
            return list(reconcile_assets.home_differences(config, self.root, home))

        self.assertEqual(differences(), [home / 'copied', home / 'linked'])
        self.assertFalse(home.exists())
        reconcile_assets.stage_home_assets(config, self.root, home)
        self.assertEqual(differences(), [])
        (home / 'copied').chmod(0o644)
        self.assertEqual(differences(), [home / 'copied'])
        (home / 'copied').chmod(0o600)
        (home / 'linked').unlink()
        (home / 'linked').symlink_to(self.source)
        self.assertEqual(differences(), [home / 'linked'])

    def test_disappearing_source_after_preflight_is_never_a_removal(self):
        self.sync()
        fingerprint = reconcile.fingerprint

        def disappear(path):
            record = fingerprint(path)
            if path == self.source:
                self.source.unlink(missing_ok=True)
            return record

        with patch.object(reconcile, 'fingerprint', side_effect=disappear):
            with self.assertRaisesRegex(ValueError, 'Missing source'):
                self.sync()
        self.assertEqual(self.target.read_text(), 'repository\n')
        self.assertFalse((self.state_dir / 'backups').exists())

    def test_failed_subdirectory_scan_preserves_the_entire_scope(self):
        self.sync()
        stage = self.root / 'stage'
        blocked = stage / 'unreadable'
        blocked.mkdir(parents=True)
        (stage / 'new').write_text('new')
        scandir = os.scandir

        def scan(path):
            if Path(path) == blocked:
                raise PermissionError('unreadable')
            return scandir(path)

        with patch('os.scandir', side_effect=scan):
            with self.assertRaisesRegex(PermissionError, 'unreadable'):
                reconcile.publish_tree(
                    stage,
                    self.target.parent,
                    os.getuid(),
                    os.getgid(),
                    reconcile.State(self.state_dir),
                    'test',
                )
        self.assertEqual(self.target.read_text(), 'repository\n')
        self.assertFalse((self.target.parent / 'new').exists())

    def test_first_adoption_preserves_an_unknown_existing_file(self):
        self.target.parent.mkdir()
        self.target.write_text('unknown\n')
        self.assertFalse(self.sync()[0])
        self.assertEqual(self.target.read_text(), 'unknown\n')
        self.assertFalse(self.state_dir.exists())
        self.assertTrue(self.sync(('r',))[0])

    def test_removed_files_are_deleted_only_when_clean_or_approved(self):
        self.sync()
        self.target.write_text('local\n')
        self.assertFalse(self.sync(entries=[])[0])
        self.assertIn(
            str(self.target), reconcile.State(self.state_dir).data['files']['test']
        )
        self.assertTrue(self.sync(('r',), entries=[])[0])
        self.assertFalse(self.target.exists())
        self.assertEqual(reconcile.State(self.state_dir).data['files']['test'], {})

    def test_clean_removed_file_is_backed_up_and_deleted(self):
        self.sync()
        self.assertTrue(self.sync(entries=[])[0])
        self.assertFalse(self.target.exists())
        self.assertTrue(list((self.state_dir / 'backups').rglob('config')))

    def test_symlink_replacement_never_writes_through_it(self):
        outside = self.root / 'outside'
        outside.write_text('untouched\n')
        self.target.parent.mkdir()
        self.target.symlink_to(outside)
        self.assertTrue(self.sync(('r',))[0])
        self.assertFalse(self.target.is_symlink())
        self.assertEqual(outside.read_text(), 'untouched\n')

    def test_tracked_dangling_links_can_be_removed(self):
        self.source.unlink()
        self.source.symlink_to(self.root / 'missing')
        self.sync()
        self.assertTrue(self.target.is_symlink())
        self.assertTrue(self.sync(entries=[])[0])
        self.assertFalse(self.target.is_symlink())

    def test_missing_source_or_linked_parent_fails_before_any_file_is_published(self):
        missing = (self.root / 'missing', self.root / 'later', os.getuid(), os.getgid())
        with self.assertRaisesRegex(ValueError, 'Missing source'):
            self.sync(entries=[*self.entries, missing])
        self.assertFalse(self.target.exists())
        outside = self.root / 'outside'
        outside.mkdir()
        self.target.parent.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, 'directory symlink'):
            self.sync()
        self.assertEqual(list(outside.iterdir()), [])

    def test_local_change_during_backup_is_not_overwritten(self):
        self.sync()
        self.source.write_text('updated\n')
        original = reconcile.shutil.copy2

        def changed(source, destination, **kwargs):
            result = original(source, destination, **kwargs)
            if source == self.target:
                self.target.write_text('concurrent edit\n')
            return result

        with patch.object(reconcile.shutil, 'copy2', side_effect=changed):
            with self.assertRaisesRegex(ValueError, 'changed while being backed up'):
                self.sync()
        self.assertEqual(self.target.read_text(), 'concurrent edit\n')

    def test_interrupted_state_checkpoint_is_recovered_from_matching_content(self):
        self.sync()
        self.source.write_text('updated\n')
        with patch.object(reconcile.State, 'save', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.sync()
        self.assertEqual(self.target.read_text(), 'updated\n')
        self.assertTrue(self.sync()[0])
        self.assertEqual(
            reconcile.State(self.state_dir).data['files']['test'][str(self.target)],
            reconcile.fingerprint(self.target),
        )

    def test_dry_run_and_corrupt_state_never_write_targets(self):
        self.assertTrue(self.sync(dry_run=True)[0])
        self.assertFalse(self.target.exists())
        self.assertFalse(self.state_dir.exists())
        self.state_dir.mkdir()
        (self.state_dir / 'state.json').write_text('{broken')
        with self.assertRaises(ValueError):
            self.sync()
        self.assertFalse(self.target.exists())

    def test_two_scopes_cannot_silently_manage_the_same_destination(self):
        self.sync()
        state = reconcile.State(self.state_dir)
        with self.assertRaisesRegex(ValueError, 'Multiple owners'):
            reconcile.Files(state).sync('another-owner', self.entries)


class PackageReconciliationTests(unittest.TestCase):
    def package(
        self, name, depends=(), provides=(), reason=0, required=(), optional=()
    ):
        return SimpleNamespace(
            name=name,
            version='1',
            desc=name,
            isize=1024,
            depends=depends,
            provides=provides,
            reason=reason,
            compute_requiredby=lambda: required,
            compute_optionalfor=lambda: optional,
        )

    def test_providers_and_transitive_dependencies_are_protected(self):
        packages = [
            self.package('app', ['virtual>=2']),
            self.package('provider', ['lib'], ['virtual=2']),
            self.package('lib'),
            self.package('extra'),
            self.package('orphan', reason=1),
            self.package('other-dependency', reason=1, required=['extra']),
        ]
        handle = SimpleNamespace(get_localdb=lambda: SimpleNamespace(pkgcache=packages))

        def satisfy(packages, dependency):
            return next(
                (
                    p
                    for p in packages
                    if p.name == dependency
                    or (dependency == 'virtual>=2' and 'virtual=2' in p.provides)
                ),
                None,
            )

        with patch('pyalpm.find_satisfier', side_effect=satisfy):
            missing, candidates = reconcile_packages.Inventory(handle).status(
                ['repo/app'], ['absent-aur']
            )
        self.assertEqual(missing, ['absent-aur (AUR)'])
        self.assertEqual([p.name for p in candidates], ['extra'])

    def test_extras_exclude_declarations_executables_and_other_scopes(self):
        config = dict(
            flatpak=dict(packages=[dict(app='org.Example.App')]),
            cargo_packages=['wanted'],
            uv_tools=[dict(name='My_Tool')],
        )
        cases = [
            (
                'Flatpak system',
                'org.Example.App/x86_64/stable\norg.Other.App/x86_64/beta',
                'org.Other.App/x86_64/beta',
            ),
            ('Cargo', 'wanted v1.0:\n    binary\nextra v2.1:\n    other', 'extra'),
            ('uv', 'my-tool v1.0\n- binary\nextra v2.0\n- other', 'extra'),
        ]
        for manager, output, expected in cases:
            with self.subTest(manager=manager):
                self.assertEqual(
                    [
                        p.name
                        for p in reconcile_packages.extras(manager, output, config)
                    ],
                    [expected],
                )

    def test_checklist_starts_kept_and_cancel_discards_changes(self):
        from unittest.mock import Mock

        screen = Mock()
        screen.getmaxyx.return_value = (10, 80)
        for keys, expected in [
            ('\n', set()),
            (' j q', set()),
            ('  j \n', {'b'}),
        ]:
            screen.getch.side_effect = map(ord, keys)
            self.assertEqual(reconcile_packages.checklist(screen, ['a', 'b']), expected)

    def review(self, snapshots, selected, answer='r', terminal=True):
        with (
            patch.object(sys.stdin, 'isatty', return_value=terminal),
            patch.object(sys.stdout, 'isatty', return_value=terminal),
            patch.object(reconcile_packages, 'scan', side_effect=snapshots),
            patch.object(
                reconcile_packages.curses, 'wrapper', return_value=set(selected)
            ),
            patch.object(reconcile_packages.Review, 'choose', return_value=answer),
            patch.object(
                subprocess, 'run', return_value=SimpleNamespace(returncode=0)
            ) as run,
            patch.object(os, 'geteuid', return_value=0),
        ):
            reconcile_packages.review_removals(
                ['wanted'], {}, pwd.getpwuid(os.getuid())
            )
            return [call.args[0] for call in run.call_args_list]

    def test_review_removes_only_confirmed_packages_in_the_right_scope(self):
        packages = [
            reconcile_packages.Package(manager, name)
            for manager, name in [
                ('pacman/AUR', 'a'),
                ('pacman/AUR', 'b'),
                ('pacman/AUR', 'keep'),
                ('Flatpak system', 'org.Test.App/x86_64/stable'),
                ('Flatpak user', 'org.Test.App/x86_64/beta'),
                ('Cargo', 'crate'),
                ('uv', 'tool'),
            ]
        ]
        calls = self.review([([], packages)] * 2, packages[:2] + packages[3:])
        self.assertEqual(len(calls), 5)
        self.assertEqual(calls[0][:3], ['flatpak', 'uninstall', '--system'])
        self.assertEqual(calls[0][-1], packages[3].name)
        for command in calls[1:4]:
            self.assertEqual(
                command[:4], ['runuser', '-u', pwd.getpwuid(os.getuid()).pw_name, '--']
            )
        self.assertIn('--user', calls[1])
        self.assertEqual(calls[1][-1], packages[4].name)
        self.assertEqual(calls[2][-4:], ['cargo', 'uninstall', '--', 'crate'])
        self.assertEqual(calls[3][-5:], ['uv', 'tool', 'uninstall', '--', 'tool'])
        self.assertEqual(calls[4], ['pacman', '-R', '--noconfirm', '--', 'a', 'b'])

    def test_skipped_cancelled_or_stale_reviews_remove_nothing(self):
        packages = [reconcile_packages.Package('pacman/AUR', 'extra')]
        self.assertEqual(self.review([], packages, terminal=False), [])
        self.assertEqual(self.review([([], packages)], []), [])
        self.assertEqual(self.review([([], packages)], packages, answer='k'), [])
        with self.assertRaisesRegex(ValueError, 'refusing removals'):
            self.review([(['missing'], packages)], packages)
        with self.assertRaisesRegex(ValueError, 'state changed'):
            self.review([([], packages), ([], [])], packages)


class ServiceReconciliationTests(unittest.TestCase):
    def test_only_previously_managed_user_units_are_disabled_or_unmasked(self):
        with tempfile.TemporaryDirectory() as directory:
            state = reconcile.State(Path(directory))
            state.data.update(
                user_services=['old.service'], masked_user_services=['old-mask.service']
            )
            state.save()
            calls = []
            reconcile_services.apply_user(
                {
                    'user_services': ['new.service'],
                    'masked_user_services': ['new-mask.service'],
                },
                state,
                lambda *args: calls.append(args),
            )
            self.assertIn(('systemctl', '--global', 'disable', 'old.service'), calls)
            self.assertIn(
                ('systemctl', '--global', 'unmask', 'old-mask.service'), calls
            )
            self.assertEqual(state.data['user_services'], ['new.service'])
            self.assertFalse(any('stop' in call or 'restart' in call for call in calls))


class ApplyPlanningTests(unittest.TestCase):
    def load(self):
        spec = importlib.util.spec_from_file_location(
            'reconcile_apply', REPO / 'scripts/apply-config.py'
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_concurrent_apply_is_refused_and_lock_is_reusable_after_exit(self):
        module = self.load()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'lock'
            with module.acquire_lock(path):
                with self.assertRaisesRegex(ValueError, 'already running'):
                    module.acquire_lock(path)
            with module.acquire_lock(path):
                pass

    def test_native_planning_collects_packages_and_never_executes_commands(self):
        module = self.load()
        raw = json.loads((REPO / 'user-configuration.json').read_text())
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(module, 'run', side_effect=AssertionError('command executed')),
        ):
            plan = module.native_plan(module.native_config(raw), Path(directory))
            self.assertIn('zram-generator', plan.packages)
            self.assertIn('pipewire', plan.packages)
            self.assertIn('bluetooth.service', plan.services)
            self.assertIn('iwd.service', plan.disabled_services)
            self.assertTrue(
                (Path(directory) / 'etc/systemd/zram-generator.conf').is_file()
            )
            self.assertTrue((Path(directory) / 'etc/localtime').is_symlink())

    def test_apply_wrapper_dry_run_bypasses_validation_and_forwards_options(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'apply.sh').write_text((REPO / 'apply.sh').read_text())
            (root / 'validate.sh').write_text('#!/bin/sh\nexit 97\n')
            (root / 'validate.sh').chmod(0o755)
            commands = root / 'bin'
            commands.mkdir()
            (commands / 'sudo').write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            (commands / 'sudo').chmod(0o755)
            result = subprocess.run(
                ['bash', str(root / 'apply.sh'), '--dry-run', '--no-package-review'],
                env=dict(os.environ, PATH=str(commands) + ':' + os.environ['PATH']),
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('--dry-run\n--no-package-review', result.stdout)

    def test_full_apply_freezes_configuration_and_preserves_subprocess_checkpoints(
        self,
    ):
        self.workflow()

    def test_shell_restart_is_standalone_and_unprivileged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wrapper = root / 'apply.sh'
            wrapper.write_text((REPO / 'apply.sh').read_text())
            for name in ('systemctl', 'sudo', 'validate.sh'):
                script = root / name
                script.write_text('#!/bin/sh\necho "${0##*/} $*" >> "$LOG"\n')
                script.chmod(0o755)
            log = root / 'log'

            def invoke(*args):
                return subprocess.run(
                    ['bash', str(wrapper), *args],
                    env=dict(
                        os.environ, PATH=f'{root}:' + os.environ['PATH'], LOG=str(log)
                    ),
                    capture_output=True,
                    text=True,
                )

            self.assertIn('--restart-shell', invoke('--help').stdout)
            for option in ('--dry-run', '--no-package-review'):
                self.assertNotEqual(invoke(option, '--restart-shell').returncode, 0)
            self.assertFalse(log.exists())
            result = invoke('--restart-shell')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                log.read_text(), 'systemctl --user restart desktop-shell.service\n'
            )

    def test_failed_early_hook_prevents_package_transactions_and_restores_runtime_link(
        self,
    ):
        self.workflow(fail_pre=True)

    def test_file_conflicts_reach_the_caller_as_exit_status_two(self):
        self.workflow(conflict=True)

    def workflow(self, fail_pre=False, conflict=False):
        module = self.load()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / 'repo'
            repo.mkdir()
            (repo / 'generate-config.py').write_text(
                (REPO / 'generate-config.py').read_text()
            )
            config = repo / 'user-configuration.json'
            raw = {
                'packages': ['wanted'],
                'custom_commands': ['fixture-custom-command'],
                'extra': {
                    'desktop': 'hyprland',
                    'files': [],
                    'symlinks': [],
                    'checks': [],
                    'pre': [],
                    'scripts': [],
                },
            }
            config.write_text(json.dumps(raw))
            runtime = root / 'runtime-config'
            runtime.symlink_to(config)
            calls = []
            state_root = root / 'state'
            account = pwd.getpwuid(os.getuid())

            def plan(parsed, target):
                target.mkdir(parents=True)
                return SimpleNamespace(
                    target=target,
                    packages=parsed.packages,
                    services=[],
                    disabled_services=[],
                    commands=[],
                )

            def execute(argv, **kwargs):
                calls.append(argv)
                frozen = Path(kwargs['env']['DOTFILES_CONFIG'])
                self.assertEqual(json.loads(frozen.read_text())['packages'], ['wanted'])
                if '--pre' in argv:
                    self.assertEqual(runtime.resolve(), frozen)
                    if fail_pre:
                        raise subprocess.CalledProcessError(9, argv)
                    raw['packages'] = ['edited-during-apply']
                    config.write_text(json.dumps(raw))
                if 'fixture-custom-command' in argv:
                    if conflict:
                        raise subprocess.CalledProcessError(2, argv)
                    state = reconcile.State(state_root / str(account.pw_uid))
                    state.data['files']['hook-checkpoint'] = {}
                    state.save()
                return SimpleNamespace(returncode=0)

            with (
                patch.object(module, 'STATE_ROOT', state_root),
                patch.object(module, 'APPLY_LOCK', root / 'lock'),
                patch.object(module, 'RUNTIME_CONFIG', runtime),
                patch.object(module.os, 'geteuid', return_value=0),
                patch.dict(os.environ, SUDO_USER=account.pw_name),
                patch.object(
                    module,
                    'native_config',
                    side_effect=lambda value: SimpleNamespace(
                        packages=value['packages']
                    ),
                ),
                patch.object(module, 'native_plan', side_effect=plan),
                patch.object(
                    module,
                    'repositories',
                    side_effect=lambda *_: calls.append(['repositories']),
                ),
                patch.object(
                    module, 'run', side_effect=lambda *args: calls.append(list(args))
                ),
                patch.object(module.subprocess, 'run', side_effect=execute),
                patch.object(
                    module,
                    'review_removals',
                    side_effect=lambda *_: calls.append(['review']),
                ),
                patch.object(sys, 'argv', ['apply-config.py', str(config)]),
            ):
                if fail_pre:
                    with self.assertRaises(subprocess.CalledProcessError):
                        module.main()
                elif conflict:
                    with (
                        patch('sys.stderr', new_callable=io.StringIO),
                        self.assertRaises(SystemExit) as error,
                    ):
                        module.cli()
                    self.assertEqual(error.exception.code, 2)
                else:
                    module.main()
            self.assertEqual(runtime.resolve(), config)
            transactions = [call for call in calls if call[0] == 'pacman']
            if fail_pre:
                self.assertEqual(transactions, [])
            elif conflict:
                self.assertNotIn(['review'], calls)
            else:
                self.assertEqual(
                    transactions, [['pacman', '-Syu', '--needed', '--', 'wanted']]
                )
                self.assertEqual(calls[-1], ['review'])
                self.assertIn(
                    'hook-checkpoint',
                    reconcile.State(state_root / str(account.pw_uid)).data['files'],
                )


if __name__ == '__main__':
    unittest.main()
