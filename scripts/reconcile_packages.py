"""Review explicit installations outside the desired package set."""

import curses
from dataclasses import dataclass
from pathlib import Path
import re
import sys
import os
import subprocess

from reconcile import Review


class Inventory:
    def __init__(self, handle=None):
        import pyalpm

        if handle is None:
            from pycman.config import PacmanConfig

            handle = PacmanConfig('/etc/pacman.conf').initialize_alpm()
        self.handle = handle
        self.packages = handle.get_localdb().pkgcache
        self.by_name = {package.name: package for package in self.packages}
        self.satisfier = lambda name: pyalpm.find_satisfier(
            self.packages, name.split('/')[-1]
        )

    def status(self, declared, aur=()):
        missing = []
        roots = []
        for name in dict.fromkeys(declared):
            package = self.satisfier(name)
            if package is None:
                missing.append(name)
            else:
                roots.append(package)
        for name in aur:
            package = self.by_name.get(name) or self.satisfier(name)
            if package is None:
                missing.append(name + ' (AUR)')
            else:
                roots.append(package)
        # An old kernel may still be running after a change to the declared set.
        running = Path('/usr/lib/modules') / os.uname().release / 'pkgbase'
        if running.is_file():
            package = self.by_name.get(running.read_text().strip())
            if package is not None:
                roots.append(package)
        protected = set()
        while roots:
            package = roots.pop()
            if package.name in protected:
                continue
            protected.add(package.name)
            for dependency in package.depends:
                found = self.satisfier(dependency)
                if found is None:
                    raise ValueError(
                        f'Broken installed dependency: {package.name} requires {dependency}'
                    )
                roots.append(found)
        candidates = []
        for package in self.packages:
            if package.name in protected:
                continue
            if package.reason == 0:
                candidates.append(package)
        return missing, sorted(candidates, key=lambda package: package.name)


@dataclass(frozen=True)
class Package:
    manager: str
    name: str
    detail: str = ''

    def __str__(self):
        return f'{self.manager:<15} {self.name}  {self.detail}'.rstrip()


def managers(account):
    # Match extra-packages.sh. Never run a user's toolchain as root.
    home = account.pw_dir
    user = ['runuser', '-u', account.pw_name, '--'] if os.geteuid() == 0 else []
    user += [
        'env',
        f'HOME={home}',
        f'XDG_DATA_HOME={home}/.local/share',
        f'XDG_CONFIG_HOME={home}/.config',
        f'XDG_CACHE_HOME={home}/.local/cache',
        f'CARGO_HOME={home}/.local/share/cargo',
        f'RUSTUP_HOME={home}/.local/share/rustup',
        f'PATH={home}/.local/share/cargo/bin:/usr/bin',
        'LC_ALL=C',
    ]
    for scope, prefix in [('system', []), ('user', user)]:
        flatpak = [*prefix, 'flatpak']
        yield (
            f'Flatpak {scope}',
            (
                [*flatpak, 'list', f'--{scope}', '--app', '--columns=ref'],
                [
                    *flatpak,
                    'uninstall',
                    f'--{scope}',
                    '--app',
                    '--noninteractive',
                    '-y',
                    '--',
                ],
            ),
        )
    yield (
        'Cargo',
        ([*user, 'cargo', 'install', '--list'], [*user, 'cargo', 'uninstall', '--']),
    )
    yield (
        'uv',
        (
            [*user, 'uv', 'tool', 'list', '--color', 'never'],
            [*user, 'uv', 'tool', 'uninstall', '--'],
        ),
    )


def normalized(name):
    return re.sub(r'[-_.]+', '-', name).lower()


def extras(manager, output, config):
    if manager.startswith('Flatpak'):
        wanted = {
            item['app'].split('/')[0]
            for item in config.get('flatpak', {}).get('packages', [])
        }
        for ref in output.splitlines():
            if (
                re.fullmatch(r'[\w.-]+/[\w.-]+/[\w.-]+', ref)
                and ref.split('/')[0] not in wanted
            ):
                yield Package(manager, ref)
        return
    cargo = manager == 'Cargo'
    wanted = (
        set(config.get('cargo_packages', []))
        if cargo
        else {normalized(item['name']) for item in config.get('uv_tools', [])}
    )
    # Cargo indents executables and uv prefixes them with "- ".
    for name, version in re.findall(r'^([\w.-]+) (v\S+)', output, re.MULTILINE):
        if (name if cargo else normalized(name)) not in wanted:
            yield Package(manager, name, version.rstrip(':'))


def scan(declared, config, commands, inventory=Inventory, run=subprocess.run):
    missing, native = inventory().status(declared, config.get('aur_packages', []))
    packages = [
        Package('pacman/AUR', p.name, f'{p.version}  {p.desc or ""}') for p in native
    ]
    for manager, (query, _) in commands.items():
        try:
            result = run(query, capture_output=True, text=True, check=True)
        except (OSError, subprocess.CalledProcessError) as error:
            print(
                f'Skipping {manager} inventory: {getattr(error, "stderr", None) or error}'
            )
            continue
        packages.extend(
            sorted(extras(manager, result.stdout, config), key=lambda p: p.name)
        )
    return missing, packages


def checklist(screen, packages):
    removed = set()
    index = 0
    while True:
        height, width = screen.getmaxyx()
        rows = max(1, height - 3)
        start = index // rows * rows
        screen.erase()
        if height < 5 or width < 40:
            return set()
        screen.addnstr(
            0, 0, 'Extra packages   [x] Keep   [ ] Remove', width - 1, curses.A_BOLD
        )
        for i in range(start, min(start + rows, len(packages))):
            mark = ' ' if packages[i] in removed else 'x'
            screen.addnstr(
                i - start + 1,
                0,
                f'[{mark}] {packages[i]}',
                width - 1,
                curses.A_REVERSE if i == index else curses.A_NORMAL,
            )
        screen.addnstr(
            height - 2,
            0,
            f'{index + 1}/{len(packages)}   {len(removed)} marked for removal',
            width - 1,
        )
        screen.addnstr(
            height - 1, 0, 'Space toggle   Enter review   q cancel', width - 1
        )
        key = screen.getch()
        if key in (27, ord('q'), -1):
            return set()
        if key in (10, 13, curses.KEY_ENTER):
            return removed
        if key == ord(' '):
            removed.symmetric_difference_update([packages[index]])
        if key in (curses.KEY_DOWN, ord('j')):
            index += 1
        elif key in (curses.KEY_UP, ord('k')):
            index -= 1
        elif key == curses.KEY_NPAGE:
            index += rows
        elif key == curses.KEY_PPAGE:
            index -= rows
        index = max(0, min(index, len(packages) - 1))


def review_removals(declared, config, account):
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print('Package removals skipped: run apply interactively to review them.')
        return
    commands = dict(managers(account))
    missing, packages = scan(declared, config, commands)
    if missing:
        raise ValueError(
            'Declared packages are still missing; refusing removals: '
            + ', '.join(missing)
        )
    if not packages:
        print('No extra explicit packages found.')
        return
    try:
        selected = curses.wrapper(checklist, packages)
    except curses.error as error:
        print(f'Package review unavailable: {error}')
        return
    pending = [p for p in packages if p in selected]
    if not pending:
        return
    summary = '\n'.join('  ' + str(p) for p in pending)
    if (
        Review().choose(
            f'Remove these packages?\n{summary}',
            {'r': 'remove listed packages', 'k': 'keep all'},
            'k',
        )
        != 'r'
    ):
        return
    # Remove user tools before potentially removing their package managers.
    missing, current = scan(declared, config, commands)
    if missing or not selected.issubset(current):
        raise ValueError('Package state changed; rerun apply before removing packages.')
    for package in pending:
        if package.manager != 'pacman/AUR':
            result = subprocess.run(
                [*commands[package.manager][1], package.name], check=False
            )
            if result.returncode:
                print(f'Could not remove {package}')
    native = [p.name for p in pending if p.manager == 'pacman/AUR']
    if native:
        # One transaction allows removing mutually dependent selections together.
        result = subprocess.run(
            ['pacman', '-R', '--noconfirm', '--', *native], check=False
        )
        if result.returncode:
            print('Pacman refused the removal transaction.')
