import stat
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from app import profile


class ProfileStorageTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(directory) / "profiles"
        self.enterContext(patch.object(profile, "BASE", self.base))

    @staticmethod
    def document(hour):
        return {"date": "2000-1-2", "hour": hour, "gender": "男", "sihua": "feixing"}

    def test_same_account_saves_stage_independently_and_commit_complete_documents(self):
        old = profile.save(self.document(1), "first")
        profile.save(self.document(2), "other")
        replace = profile.os.replace
        barrier = threading.Barrier(2)
        stages = []

        def synchronized_replace(source, destination):
            self.assertEqual(profile.load("first"), old)
            stages.append(source)
            barrier.wait(timeout=5)
            replace(source, destination)

        with patch.object(profile.os, "replace", side_effect=synchronized_replace):
            with ThreadPoolExecutor(max_workers=2) as pool:
                jobs = [pool.submit(profile.save, self.document(hour), "first") for hour in (3, 4)]
                completed = [job.result(timeout=10) for job in jobs]
        self.assertEqual(len(set(stages)), 2)
        self.assertIn(profile.load("first"), completed)
        self.assertEqual(profile.load("other")["hour"], 2)
        self.assertEqual(stat.S_IMODE(profile._path("first").stat().st_mode), 0o600)
        self.assertFalse(list(self.base.glob(".profile-*.tmp")))

    def test_failed_replacement_retains_previous_profile_and_removes_stage(self):
        old = profile.save(self.document(1), "first")
        with patch.object(profile.os, "replace", side_effect=OSError("synthetic write failure")):
            with self.assertRaises(OSError):
                profile.save(self.document(3), "first")
        self.assertEqual(profile.load("first"), old)
        self.assertFalse(list(self.base.glob(".profile-*.tmp")))
