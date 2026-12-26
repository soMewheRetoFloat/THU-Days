import hashlib
from pathlib import Path
import shutil
import tempfile
import unittest

import httpx

from release_cli import patch_version
from release_update import (ASSETS, VERSION, Release, UpdateError, check_url, ensure_unchanged,
                            file_id, verify, version_numbers)


class ReleaseTests(unittest.TestCase):
    def test_patch_version(self):
        self.assertEqual(patch_version("1.0.0"), "1.0.1")
        self.assertEqual(patch_version("2.10.99"), "2.10.100")
        for value in ("v1.0.1", "1.02.1", "1.0.1-rc1", "1.0.99999999"):
            with self.subTest(value=value), self.assertRaises(UpdateError):
                patch_version(value)

    def test_stable_versions(self):
        self.assertEqual(version_numbers(VERSION), tuple(int(x) for x in VERSION.split(".")))
        self.assertGreater(version_numbers("1.10.0"), version_numbers("1.9.9"))
        for value in ["1", "01.1.1", "1.0.0-beta", "1.0.1/..", "１.０.１", "v1.0.0"]:
            with self.subTest(value=value), self.assertRaises(UpdateError):
                version_numbers(value)

    def test_https_download_hosts(self):
        for host in ["github.com", "release-assets.githubusercontent.com"]:
            check_url(httpx.URL("https://" + host))
        for url in ["http://github.com", "https://github.com.localhost", "https://user@github.com",
                    "https://github.com:4433/", "https://github.com@localhost", "file:///"]:
            with self.subTest(url=url), self.assertRaises(UpdateError):
                check_url(httpx.URL(url))

    def test_verify_file_and_detect_changes(self):
        source = Path(__file__).with_name("LICENSE")
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        record = Release(VERSION, source.stat().st_size, digest)
        verify(source, record)
        check_url(httpx.URL(record.url))
        self.assertIn(record.url.split("/")[-1], ASSETS.values())
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder) / source.name
            shutil.copyfile(source, copy)
            identity = file_id(copy)
            ensure_unchanged(copy, identity)
            with copy.open("r+b") as content:
                content.write(b"\x00")
            with self.assertRaisesRegex(UpdateError, "SHA-256"):
                verify(copy, record)
            copy.write_bytes(b"")
            with self.assertRaises(UpdateError):
                ensure_unchanged(copy, identity)
            with self.assertRaises(UpdateError):
                verify(copy, record)
