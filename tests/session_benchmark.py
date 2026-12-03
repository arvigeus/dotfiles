"""Read CPU and anonymous memory for a live systemd user service."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

CGROUP_ROOT = Path('/sys/fs/cgroup')


def service(unit):
    if not re.fullmatch(r'[A-Za-z0-9_:.@\\-]+\.service', unit):
        raise ValueError('Choose an exact systemd user service unit')
    status = subprocess.check_output(
        [
            'systemctl',
            '--user',
            'show',
            '--property=ActiveState,ControlGroup,InvocationID',
            '--',
            unit,
        ],
        text=True,
        timeout=5,
    )
    fields = dict(line.split('=', 1) for line in status.splitlines())
    group = Path(fields['ControlGroup'])
    if (
        fields['ActiveState'] != 'active'
        or not fields['InvocationID']
        or not group.is_absolute()
        or group == Path('/')
        or '..' in group.parts
    ):
        raise ValueError(f'{unit} has no active cgroup')
    return fields['InvocationID'], CGROUP_ROOT / group.relative_to('/')


def displays():
    if not os.environ.get('HYPRLAND_INSTANCE_SIGNATURE') or not shutil.which('hyprctl'):
        return None
    raw = subprocess.check_output(
        ['hyprctl', '-j', 'monitors', 'all'], text=True, timeout=5
    )
    fields = (
        'name',
        'width',
        'height',
        'refreshRate',
        'scale',
        'disabled',
        'dpmsStatus',
    )
    return [
        {key: monitor.get(key) for key in fields}
        for monitor in sorted(json.loads(raw), key=lambda row: row['name'])
    ]


def counters(group):
    cpu = dict(line.split() for line in (group / 'cpu.stat').read_text().splitlines())
    memory = dict(
        line.split() for line in (group / 'memory.stat').read_text().splitlines()
    )
    return int(cpu['usage_usec']), int(memory['anon'])


def interval(before, after, seconds):
    elapsed = after[0] - before[0]
    if elapsed < seconds * 0.9 or elapsed > seconds * 1.2:
        raise ValueError('An idle sampling window was interrupted')
    if after[2] < before[2] or abs((after[1] - before[1]) - elapsed) > 0.25:
        raise ValueError('The CPU counter reset or the system suspended')
    cpu_percent = (after[2] - before[2]) / (elapsed * 10000)
    memory_mib = (before[3] + after[3]) / (2 * 1024**2)
    return cpu_percent, memory_mib


def measure(unit, seconds, count, conditions):
    identity, group = service(unit)
    environment = conditions()
    screens = displays()
    step = seconds / count
    readings = []
    cpu, memory = [], []
    for index in range(count + 1):
        if readings:
            time.sleep(max(0, readings[0][0] + index * step - time.monotonic()))
        reading = (
            time.monotonic(),
            time.clock_gettime(time.CLOCK_BOOTTIME),
            *counters(group),
        )
        if service(unit) != (identity, group):
            raise ValueError(f'{unit} restarted during measurement')
        if conditions() != environment:
            raise ValueError('Power conditions changed during measurement')
        if readings:
            cpu_value, memory_value = interval(readings[-1], reading, step)
            cpu.append(cpu_value)
            memory.append(memory_value)
        readings.append(reading)
    if screens != displays():
        raise ValueError('Display configuration changed during measurement')
    return {
        'conditions': {
            **environment,
            'unit': unit,
            'seconds': seconds,
            'displays': screens,
        },
        'invocation': identity,
        'source': None,
        'workloads': {'idle-cpu': cpu, 'idle-memory': memory},
        'counters': [
            {
                'elapsed_seconds': moment - readings[0][0],
                'cpu_usec': usage,
                'anonymous_bytes': anon,
            }
            for moment, _, usage, anon in readings
        ],
    }
