"""Exercise the public benchmark target without building Rust or contacting an API."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


MAKEFILE = Path(__file__).resolve().parents[2] / "Makefile"


class BenchmarkTargetTest(unittest.TestCase):
    EXPECTED_DATASETS = [
        "core-v1", "core-v2", "forget-v1", "graph-entity-v1",
        "graph-entity-v2", "large-graph-v1", "large-graph-v2",
    ]

    def run_benchmark(self, fail_dataset="", *, missing_workspace=False):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").touch()
            if not missing_workspace:
                (root / "memoria").mkdir()
            bindir = root / "bin"
            bindir.mkdir()
            cargo = bindir / "cargo"
            cargo.write_text(
                "#!/bin/sh\n"
                'while [ "$#" -gt 0 ] && [ "$1" != "--dataset" ]; do shift; done\n'
                '[ "$#" -eq 2 ] || exit 90\n'
                'printf "%s\\n" "$2" >> "$CALL_LOG"\n'
                '[ "$2" != "$FAIL_DATASET" ] || exit 42\n'
            )
            cargo.chmod(0o755)
            log = root / "datasets"
            result = subprocess.run(
                ["make", "--no-print-directory", "-f", str(MAKEFILE), "bench"],
                cwd=root,
                env={
                    "HOME": str(root),
                    "PATH": os.pathsep.join([str(bindir), os.environ["PATH"]]),
                    "CALL_LOG": str(log),
                    "FAIL_DATASET": fail_dataset,
                },
                capture_output=True,
                text=True,
                timeout=15,
            )
            return result, log.read_text().splitlines() if log.exists() else []

    def test_runs_all_datasets(self):
        result, datasets = self.run_benchmark()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(datasets, self.EXPECTED_DATASETS)

    def test_reflects_failures_and_continues(self):
        datasets = self.EXPECTED_DATASETS
        for name in (datasets[0], datasets[len(datasets) // 2], datasets[-1]):
            with self.subTest(failing_dataset=name):
                result, attempted = self.run_benchmark(name)
                self.assertEqual(attempted, datasets)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(name, result.stderr)

    def test_missing_workspace_never_launches_runner(self):
        result, datasets = self.run_benchmark(missing_workspace=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(datasets, [])


if __name__ == "__main__":
    unittest.main()
