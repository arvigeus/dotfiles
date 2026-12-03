"""Keep small and noisy timing changes out of desktop regression alerts."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

import desktop_benchmark as benchmark
import session_benchmark


def record(samples, *, source='fixture', power='balanced'):
    return dict(
        method=benchmark.METHOD,
        conditions={'power': power},
        source=source,
        drawers={'capture': samples},
    )


class DesktopBenchmarkTests(unittest.TestCase):
    def test_live_cpu_and_memory_use_thresholds_in_their_own_units(self):
        baseline = record([])
        baseline.pop('drawers')
        baseline['workloads'] = {'idle-cpu': [0.3] * 6, 'idle-memory': [180] * 6}
        candidate = dict(
            baseline, workloads={'idle-cpu': [0.9] * 6, 'idle-memory': [186] * 6}
        )
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(benchmark.compare(baseline, candidate), 2)
        self.assertIn('+0.6 pp, regression', output.getvalue())
        self.assertIn('+6 MiB, within tolerance', output.getvalue())

    def test_report_keeps_raw_samples_and_the_machine_readable_verdict(self):
        baseline = record([100] * 5)
        candidate = record([140] * 5)
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(StringIO()):
            output = Path(directory) / 'report.json'
            self.assertEqual(benchmark.compare(baseline, candidate, output=output), 2)
            report = json.loads(output.read_text())
        self.assertEqual(report['before'], baseline)
        self.assertEqual(report['after'], candidate)
        self.assertEqual(report['comparison']['status'], 'regression')
        workload = report['comparison']['workloads']['capture']
        self.assertEqual((workload['change_ms'], workload['threshold_ms']), (40, 20))

    def test_clear_slowdown_is_flagged_and_an_ordinary_change_is_quiet(self):
        baseline = record([97, 99, 100, 101, 102])
        for samples, expected in (
            ([109, 110, 112, 113, 114], 0),
            ([148, 149, 150, 151, 152], 2),
        ):
            with self.subTest(samples=samples), redirect_stdout(StringIO()):
                self.assertEqual(benchmark.compare(baseline, record(samples)), expected)

    def test_large_slowdown_with_overlapping_measurements_is_inconclusive(self):
        baseline = record([80, 97, 100, 122, 140])
        candidate = record([83, 108, 141, 181, 260])
        with redirect_stdout(StringIO()):
            self.assertEqual(benchmark.compare(baseline, candidate), 3)

    def test_comparison_rejects_different_conditions_and_an_update_with_source_drift(
        self,
    ):
        baseline = record([100] * 5)
        with self.assertRaisesRegex(ValueError, 'power conditions'):
            benchmark.compare(baseline, record([100] * 5, power='powersave'))
        with self.assertRaisesRegex(ValueError, 'source changed'):
            benchmark.compare(
                baseline, record([100] * 5, source='other'), same_source=True
            )

    def test_live_window_counts_service_cpu_and_averages_anonymous_memory(self):
        first = (10, 50, 1000, 150 * 1024**2)
        second = (20, 60, 51000, 170 * 1024**2)
        self.assertEqual(session_benchmark.interval(first, second, 10), (0.5, 160))
        for invalid in ((20, 65, 51000, second[3]), (20, 60, 500, second[3])):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(
                    ValueError, 'reset or the system suspended'
                ):
                    session_benchmark.interval(first, invalid, 10)
