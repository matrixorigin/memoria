"""Exercise the Unix installer's confirmation prompt without a controlling terminal."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


INSTALLER = Path(__file__).resolve().parents[1] / "install.sh"


class InstallConfirmationTest(unittest.TestCase):
    def test_unreadable_prompt_fails_before_installation(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "bin"
            result = subprocess.run(
                ["sh", str(INSTALLER), "-v", "v0.0.0-test", "-d", str(target)],
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
                env={**os.environ, "MEMORIA_NO_TELEMETRY": "1"},
            )
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn("--yes", result.stderr)
            self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
