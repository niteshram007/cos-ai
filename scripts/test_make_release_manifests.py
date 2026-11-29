"""Tests for make_release_manifests.py. Run: python3 -m unittest scripts/test_make_release_manifests.py"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import make_release_manifests as m  # noqa: E402

BASE = "https://github.com/acme/cos/releases/download/desktop-v0.2.0"

# Names as tauri-action uploads them (spaces in the product name become dots on GitHub).
ASSETS = [
    {"name": "Chief.of.Staff_0.2.0_aarch64.dmg", "size": 48_000_000},
    {"name": "Chief.of.Staff_0.2.0_x64.dmg", "size": 49_000_000},
    {"name": "Chief.of.Staff_aarch64.app.tar.gz", "size": 40_000_000},
    {"name": "Chief.of.Staff_aarch64.app.tar.gz.sig", "size": 400},
    {"name": "Chief.of.Staff_x64.app.tar.gz", "size": 41_000_000},
    {"name": "Chief.of.Staff_x64.app.tar.gz.sig", "size": 400},
    {"name": "Chief.of.Staff_0.2.0_x64-setup.exe", "size": 30_000_000},
    {"name": "Chief.of.Staff_0.2.0_x64-setup.exe.sig", "size": 400},
    {"name": "Chief.of.Staff_0.2.0_x64_en-US.msi", "size": 31_000_000},
    {"name": "Chief.of.Staff_0.2.0_x64_en-US.msi.sig", "size": 400},
    {"name": "Chief.of.Staff_0.2.0_amd64.AppImage", "size": 90_000_000},
    {"name": "Chief.of.Staff_0.2.0_amd64.AppImage.sig", "size": 400},
    {"name": "Chief.of.Staff_0.2.0_amd64.deb", "size": 35_000_000},
    {"name": "Chief.of.Staff-0.2.0-1.x86_64.rpm", "size": 35_000_000},
    {"name": "latest.json", "size": 1000},
]


class ClassifyTests(unittest.TestCase):
    def test_arch_tokens(self) -> None:
        self.assertEqual(m.arch_of("Chief.of.Staff_0.2.0_aarch64.dmg"), "aarch64")
        self.assertEqual(m.arch_of("x_arm64-setup.exe"), "aarch64")
        self.assertEqual(m.arch_of("Chief.of.Staff_0.2.0_x64.dmg"), "x86_64")
        self.assertEqual(m.arch_of("Chief.of.Staff-0.2.0-1.x86_64.rpm"), "x86_64")
        self.assertIsNone(m.arch_of("Chief.of.Staff.app.tar.gz"))

    def test_kinds(self) -> None:
        found = m.classify(ASSETS)
        self.assertEqual(found[("app", "aarch64")]["name"], "Chief.of.Staff_aarch64.app.tar.gz")
        self.assertEqual(found[("nsis", "x86_64")]["name"], "Chief.of.Staff_0.2.0_x64-setup.exe")
        self.assertEqual(found[("rpm", "x86_64")]["name"], "Chief.of.Staff-0.2.0-1.x86_64.rpm")
        self.assertNotIn(("dmg", None), found)


class ManifestTests(unittest.TestCase):
    def run_script(self, assets: list[dict], sigs: dict[str, str]) -> tuple[dict, dict]:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "assets.json").write_text(json.dumps({"assets": assets}))
            (t / "sigs").mkdir()
            for name, content in sigs.items():
                (t / "sigs" / name).write_text(content + "\n")
            rc = m.main([
                "--version", "desktop-v0.2.0", "--assets", str(t / "assets.json"),
                "--sig-dir", str(t / "sigs"), "--base-url", BASE + "/", "--out-dir", str(t / "out"),
                "--pub-date", "2026-11-28T00:00:00Z",
            ])
            self.assertEqual(rc, 0)
            return (
                json.loads((t / "out/desktop/latest.json").read_text()),
                json.loads((t / "out/releases/latest.json").read_text()),
            )

    def test_full_release(self) -> None:
        sigs = {a["name"]: f"SIG-{a['name']}" for a in ASSETS if a["name"].endswith(".sig")}
        updater, landing = self.run_script(ASSETS, sigs)

        self.assertEqual(updater["version"], "0.2.0")
        self.assertEqual(updater["pub_date"], "2026-11-28T00:00:00Z")
        p = updater["platforms"]
        self.assertEqual(p["darwin-aarch64"]["url"], f"{BASE}/Chief.of.Staff_aarch64.app.tar.gz")
        self.assertEqual(p["darwin-aarch64"]["signature"], "SIG-Chief.of.Staff_aarch64.app.tar.gz.sig")
        self.assertEqual(p["darwin-x86_64"]["url"], f"{BASE}/Chief.of.Staff_x64.app.tar.gz")
        self.assertTrue(p["windows-x86_64"]["url"].endswith("-setup.exe"))
        self.assertTrue(p["windows-x86_64-msi"]["url"].endswith(".msi"))
        self.assertTrue(p["linux-x86_64"]["url"].endswith(".AppImage"))
        self.assertNotIn("linux-x86_64-deb", p)

        lp = landing["platforms"]
        self.assertEqual(landing["version"], "0.2.0")
        self.assertEqual(lp["macos"]["url"], f"{BASE}/Chief.of.Staff_0.2.0_aarch64.dmg")
        self.assertEqual(lp["macos"]["alternates"][0]["label"], "Intel (.dmg)")
        self.assertEqual(lp["macos"]["size"], "46 MB")
        self.assertEqual(lp["windows"]["label"], "Installer (.exe)")
        self.assertEqual([a["label"] for a in lp["linux"]["alternates"]], ["Debian/Ubuntu (.deb)", "Fedora/RHEL (.rpm)"])

    def test_unsigned_build_still_gets_landing_page(self) -> None:
        updater, landing = self.run_script(ASSETS, {})
        self.assertEqual(updater["platforms"], {})
        self.assertIsNotNone(landing["platforms"]["linux"])

    def test_missing_platform_is_null(self) -> None:
        only_linux = [a for a in ASSETS if "AppImage" in a["name"]]
        _, landing = self.run_script(only_linux, {})
        self.assertIsNone(landing["platforms"]["macos"])
        self.assertIsNone(landing["platforms"]["windows"])
        self.assertNotIn("alternates", landing["platforms"]["linux"])

    def test_urls_are_escaped(self) -> None:
        _, landing = self.run_script([{"name": "Chief of Staff_0.2.0_aarch64.dmg", "size": 1}], {})
        self.assertIn("Chief%20of%20Staff", landing["platforms"]["macos"]["url"])

    def test_rejects_bad_version_and_http(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(SystemExit):
            m.main(["--version", "latest", "--assets", "x", "--sig-dir", tmp, "--base-url", BASE, "--out-dir", tmp])
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(SystemExit):
            m.main(["--version", "1.0.0", "--assets", "x", "--sig-dir", tmp, "--base-url", "http://x", "--out-dir", tmp])


if __name__ == "__main__":
    unittest.main()
