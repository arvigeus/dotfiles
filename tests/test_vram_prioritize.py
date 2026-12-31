"""Exercise the desktop launcher with a private cgroup tree."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / 'modules/desktop/hyprland/files/usr/local/bin/vram-prioritize'
)


class VramPrioritizeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.launcher = self.root / SCRIPT.name
        self.launcher.write_text(
            SCRIPT.read_text()
            .replace('/sys/fs/cgroup', str(self.root))
            .replace('/proc/self/cgroup', str(self.root / 'current'))
        )
        self.launcher.chmod(0o755)
        self.capacity = self.root / 'dmem.capacity'
        self.capacity.write_text('drm/discrete/vram 8192\ndrm/integrated/vram 512\n')
        runner = self.root / 'systemd-run'
        runner.write_text("""#!/bin/bash
set -eu
printf '%s\\n' "$@" > arguments
while [[ $1 != -- ]]; do
    case $1 in --unit=*) scope=${1#--unit=} ;; esac
    shift
done
shift
mkdir -p "app.slice/$scope"
touch "app.slice/$scope/dmem.low"
echo "0::/app.slice/$scope" > current
exec "$@"
""")
        runner.chmod(0o755)

    def launch(self, *args):
        return subprocess.run(
            [self.launcher, *args],
            cwd=self.root,
            env=dict(os.environ, PATH=f'{self.root}:{os.environ["PATH"]}'),
            capture_output=True,
            text=True,
            timeout=5,
        )

    def test_protects_only_largest_region_and_preserves_argv_and_status(self):
        result = self.launch(
            '--', 'sh', '-c', 'echo "$1"; exit 23', 'game', 'a b; $HOME'
        )
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertEqual(result.stdout, 'a b; $HOME\n')
        (limit,) = self.root.glob('app.slice/*/dmem.low')
        self.assertEqual(limit.read_text(), 'drm/discrete/vram 8192\n')
        args = (self.root / 'arguments').read_text().splitlines()
        self.assertIn('--property=Requires=gaming-dmem.service', args)
        self.assertIn('--expand-environment=no', args)

    def test_no_command_or_no_vram_does_not_start_scope(self):
        self.assertEqual(self.launch().returncode, 2)
        self.assertEqual(self.launch('--help').returncode, 0)
        self.capacity.write_text('drm/example/other 1024\n')
        self.assertEqual(self.launch('true').returncode, 1)
        self.assertFalse((self.root / 'arguments').exists())
