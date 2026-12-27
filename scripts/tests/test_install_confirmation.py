"""Exercise the Unix installer's confirmation prompt and PATH instructions offline."""

import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest


INSTALLER = Path(__file__).resolve().parents[1] / "install.sh"


class InstallConfirmationTest(unittest.TestCase):
    def test_fish_path_hint_keeps_the_install_directory_in_one_argument(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            # Reuse a matching CLI and fail any unexpected download locally.
            curl = root / "curl"
            curl.write_text("#!/bin/sh\nexit 1\n")
            curl.chmod(0o755)
            env = {
                **os.environ,
                "TERM": "dumb",
                "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
            }
            for name, quoted in (
                ("custom bin", "custom bin"),
                (r"Sam's tools\bin", r"Sam\'s tools\\bin"),
            ):
                target = root / name
                target.mkdir()
                existing = target / "memoria"
                existing.write_text('#!/bin/sh\necho "memoria 1.2.3"\n')
                existing.chmod(0o755)
                for shell in ("/usr/bin/fish", "/bin/sh"):
                    with self.subTest(shell=shell, name=name):
                        output = subprocess.check_output(
                            ["sh", str(INSTALLER), "-y", "--no-telemetry",
                             "-v", "v1.2.3", "-d", str(target)],
                            text=True, timeout=10, env={**env, "SHELL": shell},
                        )
                        self.assertIn(f"fish_add_path '{root}/{quoted}'", output)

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

    def test_upgrade_keeps_existing_standalone_install_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "custom bin"
            target.mkdir()
            existing = target / "memoria"
            existing.write_text('#!/bin/sh\necho "memoria 1.0.0"\n')
            existing.chmod(0o755)

            # Use only a synthetic release and a curl stub; never download or
            # alter a real installation during the regression test.
            release = root / "release"
            release.mkdir()
            binary = release / "memoria"
            binary.write_text(
                '#!/bin/sh\ncase "$1" in\n'
                '  --version) echo "memoria 2.0.0" ;;\n'
                '  init) printf "%s\\n" "$0" > "$INIT_LOG" ;;\n'
                '  *) exit 1 ;;\nesac\n'
            )
            binary.chmod(0o755)
            archive = root / "release.tar.gz"
            with tarfile.open(archive, "w:gz") as tar:
                tar.add(binary, arcname="memoria")
            curl = target / "curl"
            curl.write_text(
                '#!/bin/sh\nset -eu\n'
                'while [ "$1" != -o ]; do shift; done\n'
                'case "$3" in\n'
                '  */SHA256SUMS.txt)\n'
                '    (cd "$(dirname "$2")" && { if command -v sha256sum >/dev/null; '
                'then sha256sum memoria-*.tar.gz; else shasum -a 256 memoria-*.tar.gz; fi; }) > "$2" ;;\n'
                '  */memoria-*.tar.gz) cp "$FIXTURE_ARCHIVE" "$2" ;;\n'
                '  *) exit 1 ;;\nesac\n'
            )
            curl.chmod(0o755)
            init_log = root / "init.log"
            env = {
                **os.environ,
                "PATH": f"{target}{os.pathsep}{os.environ['PATH']}",
                "TERM": "dumb",
                "MEMORIA_NO_TELEMETRY": "1",
                "MEMORIA_GHPROXY": "",
                "FIXTURE_ARCHIVE": str(archive),
                "INIT_LOG": str(init_log),
            }
            command = ["sh", str(INSTALLER), "-v", "v2.0.0", "--tool", "codex"]

            # First inspect the plan without a controlling terminal. This
            # stops the buggy baseline before any filesystem installation.
            preview = subprocess.run(
                command, start_new_session=True, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=10, env=env,
            )
            self.assertNotEqual(preview.returncode, 0)
            self.assertIn("--yes", preview.stderr)
            self.assertIn(f"Directory: {target}", " ".join(preview.stdout.split()), preview.stdout)
            self.assertEqual(subprocess.check_output([str(existing), "--version"], text=True).strip(),
                             "memoria 1.0.0")

            result = subprocess.run(
                command + ["--yes"], start_new_session=True, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=15, env=env,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(subprocess.check_output(["memoria", "--version"], env=env, text=True).strip(),
                             "memoria 2.0.0")
            self.assertEqual(init_log.read_text().strip(), str(existing))


if __name__ == "__main__":
    unittest.main()
