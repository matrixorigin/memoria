"""Run the SDK Make targets in a checkout with spaces, without a live API."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

MAKEFILE = Path(__file__).resolve().parents[2] / "Makefile"


class PythonSDKTargetsTest(unittest.TestCase):
    def check_targets(self, root, interpreter):
        for target, suites in [
            ("python-sdk-test-unit", ["tests/unit/"]),
            ("python-sdk-test", ["tests/unit/", "tests/integration/"]),
        ]:
            with self.subTest(interpreter=interpreter, target=target):
                result = subprocess.run(
                    ["make", "--no-print-directory", "-f", str(MAKEFILE), target],
                    cwd=root,
                    env={
                        "HOME": str(root),
                        "PATH": os.pathsep.join(
                            [str(root / "bin"), os.environ["PATH"]]
                        ),
                    },
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    result.stdout.splitlines(),
                    [interpreter, "-m", "pytest", *suites, "-v"],
                )

    def test_interpreter_selection_in_checkout_with_spaces(self):
        with tempfile.TemporaryDirectory(prefix="memoria sdk ") as tmp:
            root = Path(tmp)
            sdk = root / "sdk" / "python"
            sdk.mkdir(parents=True)
            (root / ".env").touch()
            bindir = root / "bin"
            bindir.mkdir()
            # Only the integration target checks for a running API.
            curl = bindir / "curl"
            curl.write_text("#!/bin/sh\nexit 0\n")
            curl.chmod(0o755)

            for name, python in [
                ("fallback", bindir / "python3"),
                ("venv", sdk / ".venv" / "bin" / "python"),
            ]:
                python.parent.mkdir(parents=True, exist_ok=True)
                python.write_text(f'#!/bin/sh\necho {name}\nprintf "%s\\n" "$@"\n')
                python.chmod(0o755)
                self.check_targets(root, name)
