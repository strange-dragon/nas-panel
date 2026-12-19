"""Offline constraints for the synthetic Authelia smoke user."""
import json
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


HELPER = Path(__file__).resolve().parents[2] / "deploy" / "isolated" / "smoke_user.py"
DIGEST = "$argon2id$v=19$m=65536,t=3,p=4$MDEyMzQ1Njc4OWFiY2RlZg$MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY"


class SmokeUserTests(unittest.TestCase):
    def run_fixture(self, path, output):
        return subprocess.run([sys.executable, str(HELPER), str(path)],
                              input=output, text=True, capture_output=True, check=False)

    def test_only_disabled_user_and_digest_written_with_private_mode(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "users_database.yml"
            path.write_text("users: {}\n", encoding="utf-8")
            path.chmod(0o600)
            result = self.run_fixture(path, f"Random Password: synthetic-cleartext\nDigest: {DIGEST}\n")
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(json.loads(path.read_text()), {"users": {"r09-disabled": {
                "displayname": "R09 Disabled Fixture", "disabled": True, "password": DIGEST,
            }}})
            self.assertNotIn("synthetic-cleartext", path.read_text())
            manual = HELPER.parent.parent / "authelia" / "users_database.example.yml"
            active_lines = [line.strip() for line in manual.read_text().splitlines()
                            if line.strip() and not line.startswith(("#", "---"))]
            self.assertEqual(active_lines, ["users: {}"])

    def test_rejects_missing_or_ambiguous_digest_and_unprivate_destination(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "users_database.yml"
            path.write_text("users: {}\n", encoding="utf-8")
            for content, mode in ((f"Digest: {DIGEST}\n", 0o644),
                                  (f"Digest: {DIGEST}\nDigest: {DIGEST}\n", 0o600),
                                  ("Random Password: synthetic-cleartext\nDigest: malformed\n", 0o600)):
                with self.subTest(mode=mode, length=len(content)):
                    path.chmod(mode)
                    result = self.run_fixture(path, content)
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(result.stdout, "")
                    self.assertEqual(result.stderr, "Could not prepare the private disabled R09 fixture user.\n")
                    self.assertEqual(path.read_text(), "users: {}\n")
