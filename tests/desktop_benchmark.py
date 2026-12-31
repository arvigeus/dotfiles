"""Compare Quickshell responsiveness and live desktop service resource use."""

import argparse
from contextlib import suppress
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import signal
from statistics import median, quantiles
import subprocess
import tarfile
import tempfile
import time

import session_benchmark
import support

DESKTOP = support.DESKTOP.relative_to(support.REPO)
PALETTE = support.PALETTE.relative_to(support.REPO)
UNIT = Path('modules/desktop/quickshell/files/etc/systemd/user/desktop-shell.service')
DRAWERS = {
    'capture': 'captureScreenshot',
    'spaces': 'space:movies',
    'assistant': 'assistantComposer',
}
DEFAULT_WORKLOADS = ('capture', 'spaces')
OFFSCREEN_WORKLOADS = (*DRAWERS, 'startup', 'launcher-search', 'spaces-library')
# Label, unit, minimum absolute increase, minimum relative increase.
METRICS = {
    **{name: ('first open', 'ms', 20, 0.15) for name in DRAWERS},
    'startup': ('shell ready', 'ms', 30, 0.15),
    'launcher-search': ('results ready', 'ms', 20, 0.15),
    'spaces-library': ('open, filter, clear and select', 'ms', 50, 0.15),
    'idle-cpu': ('one core', '%', 0.5, 0.25),
    'idle-memory': ('anonymous memory', 'MiB', 32, 0.15),
}
QT_ENV = ('QT_FFMPEG_DECODING_HW_DEVICE_TYPES', 'QT_FFMPEG_ENCODING_HW_DEVICE_TYPES')
PACKAGES = (
    'quickshell',
    'quickshell-git',
    'qt6-base',
    'qt6-declarative',
    'qt6-multimedia',
    'qt6-multimedia-ffmpeg',
    'ffmpeg',
)
METHOD = 1
FIND_CONTROL = """
        function findControl(item, name) {
            if (item.objectName === name)
                return item;
            for (const child of (item.children || [])) {
                const found = findControl(child, name);
                if (found)
                    return found;
            }
            return null;
        }
"""
DRAWER_DRIVER = """
    QtObject {
        id: probe
        property double requestedAt: 0
        FIND_CONTROL
        function checkReady() {
            if (!requestedAt)
                return;
            const page = drawers.currentPage;
            const control = page?.active && page.screen === Quickshell.screens[0]
                ? findControl(page, CONTROL_NAME) : null;
            if (control?.visible && (control.actionEnabled ?? control.enabled) && EXTRA_READY) {
                console.log("BENCHMARK_MS " + (Date.now() - requestedAt));
                requestedAt = 0;
                Qt.quit();
            } else if (!settle.running) {
                settle.start();
            }
        }
    }
    Timer {
        interval: 300
        running: true
        onTriggered: {
            probe.requestedAt = Date.now();
            deadline.start();
            drawers.openDrawer(DRAWER_KEY, Quickshell.screens[0]);
        }
    }
    Timer {
        id: settle
        interval: 16
        repeat: true
        onTriggered: probe.checkReady()
    }
    Timer {
        id: deadline
        interval: 6000
        onTriggered: {
            console.error("Benchmark drawer did not present its expected control.");
            Qt.quit();
        }
    }
    Connections {
        target: drawers
        function onCurrentPageChanged() {
            if (drawers.currentPage)
                Qt.callLater(probe.checkReady);
        }
    }
}
"""
LIBRARY_DRIVER = """
    Timer {
        property int stage: 0
        property double started: 0
        property var field: null
        interval: 16
        running: true
        repeat: true
        FIND_CONTROL
        onTriggered: {
            const page = spaceHost.currentPage;
            if (stage === 0) {
                started = Date.now();
                SpaceState.open("movies", Quickshell.screens[0]);
                stage++;
            } else if (stage === 1 && page?.titles.length === 1000) {
                page.searchOpen = true;
                field = findControl(spaceHost.contentItem, "mediaSearch");
                field.text = "needle";
                stage++;
            } else if (stage === 2 && page.titles.length === 10) {
                field.clear();
                stage++;
            } else if (stage === 3 && page.titles.length === 1000) {
                page.searchOpen = false;
                page.catalogueFocus.forceActiveFocus();
                page.catalogueFocus.currentIndex = 130;
                stage++;
            } else if (stage === 4 && page.selected.id === "item130"
                    && page.catalogueFocus.currentItem?.title.id === page.selected.id) {
                console.log("BENCHMARK_MS " + (Date.now() - started));
                Qt.quit();
            }
        }
    }
}
"""
STARTUP_DRIVER = """
    Timer {
        interval: 16
        triggeredOnStart: true
        running: true
        repeat: true
        onTriggered: {
            if (Quickshell.screens.length === 2 && NotificationCenter.initialized
                    && Theme.started && SpaceState.host && launcher.contentItem) {
                stop();
                console.log("BENCHMARK_MS " + Date.now());
                Qt.quit();
            }
        }
    }
}
"""
LAUNCHER_DRIVER = """
    QtObject {
        id: probe
        property double requestedAt: 0
        FIND_CONTROL
    }
    Timer {
        interval: 16
        running: true
        repeat: true
        onTriggered: {
            if (!launcher.opened) {
                launcher.openOn(Quickshell.screens[0]);
                return;
            }
            const field = probe.findControl(launcher.contentItem, "applicationSearch");
            const results = probe.findControl(launcher.contentItem, "applicationResults");
            if (!probe.requestedAt && field?.activeFocus && launcher.candidates.length === 500) {
                probe.requestedAt = Date.now();
                field.text = "benchmark photo";
                field.textEdited();
            } else if (probe.requestedAt && launcher.searchQuery === "benchmark photo"
                    && launcher.selectedId === "benchmark-photo-editor"
                    && results?.currentItem?.modelData?.id === "benchmark-photo-editor"
                    && results.currentItem.rowHighlighted) {
                stop();
                console.log("BENCHMARK_MS " + (Date.now() - probe.requestedAt));
                Qt.quit();
            }
        }
    }
}
"""


def driver_for(workload):
    if workload in DRAWERS:
        ready = 'true'
        if workload == 'assistant':
            ready = 'AssistantService.checked && !AssistantService.checking && !AssistantService.error'
        return (
            DRAWER_DRIVER.replace('FIND_CONTROL', FIND_CONTROL)
            .replace('DRAWER_KEY', json.dumps(workload))
            .replace('CONTROL_NAME', json.dumps(DRAWERS[workload]))
            .replace('EXTRA_READY', ready)
        )
    if workload == 'startup':
        return STARTUP_DRIVER
    if workload == 'spaces-library':
        return LIBRARY_DRIVER.replace('FIND_CONTROL', FIND_CONTROL)
    return LAUNCHER_DRIVER.replace('FIND_CONTROL', FIND_CONTROL)


def prepare_workload(root, workload):
    if workload == 'spaces-library':
        (root / 'spaces/movies/backend.py').write_text("""import json, sys
items = [dict(id=f'item{i}', kind='movie', year='2024', overview='test' * 25,
              title=('Needle' if i % 100 == 0 else 'Title') + str(i)) for i in range(1000)]
for line in sys.stdin:
    request = json.loads(line)
    op = request['op']
    if op == 'init':
        result = dict(providers=[], episodeProviders=[], animeProviders=[], genres=[])
    elif op == 'local_titles':
        result = dict(items=items)
    elif op == 'details':
        result = request['title']
    elif op == 'artwork':
        result = dict(title=request['title'], warnings=[])
    elif op in ('local_posters', 'local_files', 'finished_downloads'):
        result = []
    else:
        result = {}
    print(json.dumps(dict(id=request['id'], result=result)), flush=True)
""")
    if workload == 'assistant':
        (root / 'drawers/assistant/backend.py').write_text(
            'import json, sys\n'
            'request = json.loads(sys.stdin.readline())\n'
            'assert request["op"] == "status"\n'
            'print(json.dumps(dict(installed=True, online=False, state="inactive")))\n'
        )
    if workload == 'launcher-search':
        apps = root / 'data/applications'
        apps.mkdir(parents=True)
        entries = {
            f'benchmark-utility-{index}': f'Benchmark Utility {index}'
            for index in range(499)
        }
        entries['benchmark-photo-editor'] = 'Benchmark Photo Editor'
        for name, title in entries.items():
            (apps / f'{name}.desktop').write_text(
                f'[Desktop Entry]\nType=Application\nName={title}\nExec=/usr/bin/true\n'
            )


def read(path):
    return path.read_text().strip() if path.exists() else ''


def conditions():
    power = Path('/sys/class/power_supply')
    machine = read(Path('/etc/machine-id'))
    if not machine:
        raise ValueError('Machine identity is unavailable')
    return {
        'machine': sha256(machine.encode()).hexdigest()[:16],
        'arch': platform.machine(),
        'ac': {
            p.parent.name: read(p)
            for p in sorted(power.glob('*/online'))
            if read(p.parent / 'type') in ('Mains', 'USB', 'USB_C', 'USB_PD')
        },
        'power_profile': read(Path('/etc/tuned/active_profile')),
    }


def source_digest(root):
    digest = sha256()
    files = [root / UNIT, root / PALETTE]
    files.extend(
        p
        for p in (root / DESKTOP).rglob('*')
        if p.is_file() and '__pycache__' not in p.parts
    )
    for path in sorted(files):
        digest.update(str(path.relative_to(root)).encode() + b'\0')
        digest.update(sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def toolchain():
    packages = ''
    if shutil.which('pacman'):
        packages = subprocess.run(
            ['pacman', '-Q', *PACKAGES],
            text=True,
            capture_output=True,
            timeout=5,
        ).stdout
    return {
        'kernel': platform.release(),
        'quickshell': subprocess.check_output(
            [support.QS, '--version'], text=True, timeout=5
        ).strip(),
        'packages': dict(line.split(maxsplit=1) for line in packages.splitlines()),
    }


def sample(source, workload):
    with tempfile.TemporaryDirectory(prefix='qs-bench-') as folder:
        root = Path(folder)
        env, command = support.production_shell(
            root,
            driver_for(workload),
            desktop=source / DESKTOP,
            palette=source / PALETTE,
        )
        prepare_workload(root, workload)
        env = {
            key: value
            for key, value in env.items()
            if not key.startswith(('QT_', 'QSG_')) or key == 'QT_QPA_PLATFORM'
        }
        home = root / 'home'
        home.mkdir()
        env.update(
            HOME=str(home),
            XDG_CONFIG_DIRS=str(root / 'empty'),
            DBUS_SYSTEM_BUS_ADDRESS=f'unix:path={root}/no-system-bus',
        )
        unit = (source / UNIT).read_text()
        for key, value in re.findall(r'^Environment=(QT_\w+)=(.*)$', unit, re.M):
            if key in QT_ENV:
                env[key] = value
        started = time.time_ns() // 1_000_000
        with subprocess.Popen(
            command,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        ) as process:
            try:
                log, _ = process.communicate(timeout=12)
            except BaseException:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                raise
        matches = re.findall(r'\bBENCHMARK_MS ([0-9]+)$', log, re.M)
        if (
            process.returncode
            or len(matches) != 1
            or re.search(
                r'Failed to load|TypeError|ReferenceError|Binding loop|Unable to assign',
                log,
            )
        ):
            raise RuntimeError(f'{workload} fixture failed\n{log[-1800:]}')
    elapsed = int(matches[0])
    if workload == 'startup':
        elapsed -= started
        if not 0 <= elapsed <= 12000:
            raise ValueError(
                'The startup timer did not agree with the process launch time'
            )
    return elapsed


def measure(sources, workloads, count):
    if not support.QS or not shutil.which('dbus-run-session'):
        raise RuntimeError('Quickshell and a private D-Bus session are required')
    environment = conditions()
    tools = toolchain()
    records = [
        dict(
            method=METHOD,
            measured_at=datetime.now(timezone.utc).isoformat(),
            conditions=environment,
            tools=tools,
            source=source_digest(source),
            workloads={key: [] for key in workloads},
        )
        for source in sources
    ]
    for round_number in range(count):
        order = list(zip(sources, records))
        selection = workloads
        if round_number % 2:
            order.reverse()
            selection = workloads[::-1]
        for workload in selection:
            for source, record in order:
                record['workloads'][workload].append(sample(source, workload))
    if environment != conditions() or tools != toolchain():
        raise ValueError('Power conditions or toolchain changed during measurement')
    if any(
        record['source'] != source_digest(source)
        for record, source in zip(records, sources)
    ):
        raise ValueError('Desktop source changed during measurement')
    return records


def compare(before, after, *, same_source=False, output=None):
    # Accept reports saved by the original two-drawer benchmark.
    baseline_workloads = before.get('workloads', before.get('drawers', {}))
    candidate_workloads = after.get('workloads', after.get('drawers', {}))
    if (
        before['method'] != METHOD
        or after['method'] != METHOD
        or before['conditions'] != after['conditions']
        or baseline_workloads.keys() != candidate_workloads.keys()
    ):
        raise ValueError('Benchmark method, host, power conditions or workloads differ')
    if not baseline_workloads:
        raise ValueError('No benchmark workloads to compare')
    if same_source:
        if not before['source'] or not after['source']:
            raise ValueError(
                'Live service measurements do not identify the source checkout'
            )
        if before['source'] != after['source']:
            raise ValueError('Desktop source changed across the update')
    status = 0
    workloads = {}
    for name, old in baseline_workloads.items():
        new = candidate_workloads[name]
        if (
            name not in METRICS
            or len(old) != len(new)
            or not 5 <= len(old) <= 30
            or any(
                type(value) not in (int, float) or not math.isfinite(value) or value < 0
                for value in [*old, *new]
            )
        ):
            raise ValueError(f'Invalid or unmatched measurements for {name}')
        baseline, candidate = median(old), median(new)
        high = quantiles(old, method='inclusive')[2]
        low = quantiles(new, method='inclusive')[0]
        change = candidate - baseline
        label, unit, minimum, ratio = METRICS[name]
        threshold = max(minimum, baseline * ratio)
        verdict = 'within tolerance'
        if change >= threshold:
            verdict = 'regression' if low > high else 'inconclusive'
            outcome = 2 if low > high else 3
            if status != 2:
                status = outcome
        values = {
            'baseline_median': baseline,
            'candidate_median': candidate,
            'change': change,
            'threshold': threshold,
            'baseline_upper_quartile': high,
            'candidate_lower_quartile': low,
        }
        workloads[name] = {'status': verdict, 'unit': unit, **values}
        if unit == 'ms':
            workloads[name].update(
                {f'{key}_ms': value for key, value in values.items()}
            )
        detail = (
            'inconclusive (overlapping samples)'
            if verdict == 'inconclusive'
            else verdict
        )
        change_unit = 'pp' if unit == '%' else unit
        print(
            f'{name} {label}: {baseline:.3g} → {candidate:.3g} {unit} '
            f'({change:+.3g} {change_unit}, {detail})'
        )
    if output:
        verdict = {0: 'within tolerance', 2: 'regression', 3: 'inconclusive'}[status]
        write_report(
            output,
            {
                'before': before,
                'after': after,
                'comparison': {'status': verdict, 'workloads': workloads},
            },
        )
    return status


def resolve_baseline(revision, target):
    commit = subprocess.check_output(
        [
            'git',
            '-C',
            str(support.REPO),
            'rev-parse',
            '--verify',
            '--end-of-options',
            f'{revision}^{{commit}}',
        ],
        text=True,
        timeout=5,
    ).strip()
    blob = subprocess.check_output(
        [
            'git',
            '-C',
            str(support.REPO),
            'archive',
            commit,
            '--',
            str(DESKTOP),
            str(PALETTE),
            str(UNIT),
        ],
        timeout=15,
    )
    with tarfile.open(fileobj=BytesIO(blob)) as archive:
        archive.extractall(target, filter='data')


def write_report(path, result):
    path.write_text(json.dumps(result, indent=2) + '\n')


def parser():
    run = argparse.ArgumentParser(description=__doc__)
    commands = run.add_subparsers(dest='command', required=True)
    commands.add_parser('list', help='list the built-in workloads as JSON')
    record = commands.add_parser('measure', help='save raw samples from this checkout')
    record.add_argument('output', type=Path)
    idle = commands.add_parser(
        'idle', help='measure a live user service during a quiet interval'
    )
    idle.add_argument('output', type=Path)
    idle.add_argument('--unit', default='desktop-shell.service')
    idle.add_argument('--seconds', type=int, default=60)
    idle.add_argument(
        '--samples', type=int, default=6, choices=range(5, 31), metavar='5–30'
    )
    check = commands.add_parser(
        'check', help='compare the working tree with a Git revision'
    )
    check.add_argument('--against', default='HEAD')
    check.add_argument('--output', type=Path)
    for command in (record, check):
        selection = command.add_mutually_exclusive_group()
        selection.add_argument(
            '--all', action='store_true', help='run all offscreen workloads'
        )
        selection.add_argument(
            '--workload', action='append', choices=OFFSCREEN_WORKLOADS
        )
        selection.add_argument(
            '--drawer', action='append', choices=DRAWERS, dest='workload'
        )
        command.add_argument(
            '--samples', type=int, default=6, choices=range(5, 31), metavar='5–30'
        )
    saved = commands.add_parser('compare', help='compare two saved measurements')
    saved.add_argument('before', type=Path)
    saved.add_argument('after', type=Path)
    saved.add_argument('--output', type=Path)
    saved.add_argument(
        '--same-source', action='store_true', help='require identical desktop source'
    )
    return run


def main():
    args = parser().parse_args()
    try:
        if args.command == 'list':
            print(
                json.dumps(
                    {
                        'method': METHOD,
                        'metric': 'offscreen latency in milliseconds',
                        'workloads': {
                            **{
                                name: {'ready_control': control}
                                for name, control in DRAWERS.items()
                            },
                            'startup': {
                                'ready_when': 'shell UI, theme and notifications are ready'
                            },
                            'launcher-search': {
                                'ready_when': 'the expected application row is selected'
                            },
                            'spaces-library': {
                                'ready_when': 'the requested movie is selected after filtering and clearing a local library'
                            },
                        },
                        'live_workloads': {
                            name: {'command': 'idle', 'unit': METRICS[name][1]}
                            for name in ('idle-cpu', 'idle-memory')
                        },
                        'default_workloads': DEFAULT_WORKLOADS,
                    },
                    indent=2,
                )
            )
            return 0
        if args.command == 'compare':
            return compare(
                json.loads(args.before.read_text()),
                json.loads(args.after.read_text()),
                same_source=args.same_source,
                output=args.output,
            )
        if args.command == 'idle':
            if not args.samples * 5 <= args.seconds <= 600:
                raise ValueError(
                    'Use at least five seconds per idle sample, up to 600 seconds total'
                )
            result = session_benchmark.measure(
                args.unit, args.seconds, args.samples, conditions
            )
            write_report(
                args.output,
                dict(
                    method=METHOD,
                    measured_at=datetime.now(timezone.utc).isoformat(),
                    tools={'kernel': platform.release()},
                    **result,
                ),
            )
            return 0
        workloads = list(
            OFFSCREEN_WORKLOADS
            if args.all
            else dict.fromkeys(args.workload or DEFAULT_WORKLOADS)
        )
        if args.command == 'measure':
            [result] = measure([support.REPO], workloads, args.samples)
            write_report(args.output, result)
            return 0
        with tempfile.TemporaryDirectory(prefix='qs-baseline-') as folder:
            baseline = Path(folder)
            resolve_baseline(args.against, baseline)
            before, after = measure([baseline, support.REPO], workloads, args.samples)
        return compare(before, after, output=args.output)
    except (
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
        TypeError,
        AssertionError,
        subprocess.SubprocessError,
        tarfile.TarError,
    ) as error:
        print(f'Desktop performance measurement unavailable: {error}')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
