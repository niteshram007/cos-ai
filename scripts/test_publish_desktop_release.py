"""Tests for publish_desktop_release.py. Run: python3 -m unittest scripts/test_publish_desktop_release.py"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import publish_desktop_release as pub  # noqa: E402

URL = "https://172.16.5.123"


def write(path: Path, data: bytes | str = b"x" * 2048) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode() if isinstance(data, str) else data)
    return path


class PublishTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.out = self.tmp / "out"

    def test_linux_build_with_signature(self) -> None:
        bundle = self.tmp / "bundle"
        write(bundle / "appimage" / "Chief of Staff_0.1.0_amd64.AppImage")
        write(bundle / "appimage" / "Chief of Staff_0.1.0_amd64.AppImage.sig", "SIG")
        write(bundle / "deb" / "Chief of Staff_0.1.0_amd64.deb")
        write(bundle / "notes.txt", "ignored")

        self.assertEqual(pub.main(["--version", "v0.1.0", "--from", str(bundle), "--public-url", URL + "/", "--out", str(self.out)]), 0)

        landing = json.loads((self.out / "latest.json").read_text())
        self.assertEqual(landing["version"], "0.1.0")
        linux = landing["platforms"]["linux"]
        self.assertEqual(linux["url"], f"{URL}/releases/0.1.0/Chief%20of%20Staff_0.1.0_amd64.AppImage")
        self.assertEqual(linux["alternates"][0]["label"], "Debian/Ubuntu (.deb)")
        self.assertIsNone(landing["platforms"]["macos"])
        self.assertTrue((self.out / "0.1.0" / "Chief of Staff_0.1.0_amd64.deb").exists())
        self.assertFalse((self.out / "0.1.0" / "notes.txt").exists())

        updater = json.loads((self.out / "desktop" / "latest.json").read_text())
        self.assertEqual(updater["platforms"]["linux-x86_64"]["signature"], "SIG")

    def test_later_windows_build_keeps_previous_linux_download(self) -> None:
        previous = write(
            self.tmp / "prev.json",
            json.dumps({"version": "0.1.0", "platforms": {"linux": {"url": "u", "label": "AppImage"}, "macos": None}}),
        )
        prev_updater = write(
            self.tmp / "prev-updater.json",
            json.dumps({"version": "0.1.0", "platforms": {"linux-x86_64": {"url": "u", "signature": "S"}}}),
        )
        win = write(self.tmp / "win" / "Chief of Staff_0.2.0_x64-setup.exe")

        pub.main(["--version", "0.2.0", "--from", str(win.parent), "--public-url", URL, "--out", str(self.out),
                  "--previous", str(previous), "--previous-updater", str(prev_updater)])

        landing = json.loads((self.out / "latest.json").read_text())
        self.assertEqual(landing["platforms"]["windows"]["label"], "Installer (.exe)")
        self.assertEqual(landing["platforms"]["linux"], {"url": "u", "label": "AppImage · v0.1.0"})
        # No signature for the new version, and the old version's entries must not be reused.
        self.assertFalse((self.out / "desktop" / "latest.json").exists())

    def test_same_version_merges_updater_platforms(self) -> None:
        prev_updater = write(
            self.tmp / "prev-updater.json",
            json.dumps({"version": "0.2.0", "platforms": {"linux-x86_64": {"url": "u", "signature": "S"}}}),
        )
        d = self.tmp / "win"
        write(d / "Chief of Staff_0.2.0_x64-setup.exe")
        write(d / "Chief of Staff_0.2.0_x64-setup.exe.sig", "W")
        pub.main(["--version", "0.2.0", "--from", str(d), "--public-url", URL, "--out", str(self.out),
                  "--previous-updater", str(prev_updater)])
        updater = json.loads((self.out / "desktop" / "latest.json").read_text())
        self.assertEqual(set(updater["platforms"]) >= {"linux-x86_64", "windows-x86_64"}, True)

    def test_stale_installers_from_older_builds_are_not_published(self) -> None:
        # Production 0.5.0 shipped a 0.4.0 .deb left over in target/release/bundle/deb.
        bundle = self.tmp / "bundle"
        write(bundle / "appimage" / "Chief of Staff_0.5.0_amd64.AppImage")
        write(bundle / "deb" / "Chief of Staff_0.4.0_amd64.deb")
        write(bundle / "deb" / "Chief of Staff_0.4.0_amd64.deb.sig", "OLD")
        write(bundle / "rpm" / "Chief of Staff-0.5.0-1.x86_64.rpm")
        self.assertEqual(pub.main(["--version", "0.5.0", "--from", str(bundle), "--public-url", URL, "--out", str(self.out)]), 0)

        linux = json.loads((self.out / "latest.json").read_text())["platforms"]["linux"]
        labels = [a["label"] for a in linux.get("alternates", [])]
        self.assertNotIn("Debian/Ubuntu (.deb)", labels)
        self.assertIn("Fedora/RHEL (.rpm)", labels)
        self.assertFalse((self.out / "0.5.0" / "Chief of Staff_0.4.0_amd64.deb").exists())

    def test_version_match_is_exact(self) -> None:
        self.assertTrue(pub.built_for_other_version("Chief of Staff_0.5.10_x64-setup.exe", "0.5.1"))
        self.assertFalse(pub.built_for_other_version("Chief of Staff_0.5.1_x64-setup.exe", "0.5.1"))
        self.assertFalse(pub.built_for_other_version("Chief of Staff_0.6.0-beta.1_aarch64.dmg", "0.6.0-beta.1"))
        self.assertTrue(pub.built_for_other_version("Chief of Staff_0.6.0_aarch64.dmg", "0.6.0-beta.1"))
        self.assertFalse(pub.built_for_other_version("Chief of Staff.app.tar.gz", "0.5.1"))

    def test_macos_build_with_arch_named_update_package(self) -> None:
        mac = self.tmp / "mac"
        write(mac / "dmg" / "Chief of Staff_0.5.1_aarch64.dmg")
        write(mac / "macos" / "Chief of Staff_0.5.1_aarch64.app.tar.gz")
        write(mac / "macos" / "Chief of Staff_0.5.1_aarch64.app.tar.gz.sig", "M")
        pub.main(["--version", "0.5.1", "--from", str(mac), "--public-url", URL, "--out", str(self.out)])

        macos = json.loads((self.out / "latest.json").read_text())["platforms"]["macos"]
        self.assertEqual(macos["label"], "Apple silicon (.dmg)")
        updater = json.loads((self.out / "desktop" / "latest.json").read_text())
        self.assertEqual(updater["platforms"]["darwin-aarch64"]["signature"], "M")

    def test_nothing_to_publish(self) -> None:
        (self.tmp / "empty").mkdir()
        self.assertEqual(pub.main(["--version", "0.1.0", "--from", str(self.tmp / "empty"), "--public-url", URL, "--out", str(self.out)]), 1)

    def apk(self, name: str = "chief-of-staff-android-0.1.0.apk") -> Path:
        return write(self.tmp / "android" / name, b"PK\x03\x04" + b"x" * 4096)

    def test_desktop_and_android_together(self) -> None:
        bundle = self.tmp / "bundle"
        write(bundle / "appimage" / "Chief of Staff_0.5.1_amd64.AppImage")
        args = ["--version", "0.5.1", "--from", str(bundle), "--android", str(self.apk())]
        self.assertEqual(pub.main([*args, "--public-url", URL, "--out", str(self.out)]), 0)

        landing = json.loads((self.out / "latest.json").read_text())
        android = landing["platforms"]["android"]
        self.assertEqual(android["url"], f"{URL}/releases/android/0.1.0/chief-of-staff-android-0.1.0.apk")
        self.assertEqual(android["version"], "0.1.0")
        self.assertEqual(len(android["sha256"]), 64)
        staged = self.out / "android" / "0.1.0"
        self.assertTrue((staged / "chief-of-staff-android-0.1.0.apk").exists())
        self.assertIn(android["sha256"], (staged / "chief-of-staff-android-0.1.0.apk.sha256").read_text())
        self.assertIn("linux", landing["platforms"])

    def test_android_only_keeps_desktop_downloads_and_updater(self) -> None:
        previous = write(
            self.tmp / "prev.json",
            json.dumps({"version": "0.5.1", "notes": "N", "platforms": {"linux": {"url": "u", "label": "AppImage"}}}),
        )
        args = ["--version", "0.5.1", "--android", str(self.apk("app-release.apk")), "--android-version", "v0.2.0"]
        self.assertEqual(pub.main([*args, "--public-url", URL, "--out", str(self.out), "--previous", str(previous)]), 0)

        landing = json.loads((self.out / "latest.json").read_text())
        self.assertEqual(landing["platforms"]["linux"], {"url": "u", "label": "AppImage"})  # untouched
        self.assertEqual(landing["platforms"]["android"]["version"], "0.2.0")
        self.assertEqual(landing["notes"], "N")
        self.assertFalse((self.out / "desktop").exists())  # the updater manifest isn't replaced

    def test_later_desktop_release_keeps_android_label(self) -> None:
        previous = write(
            self.tmp / "prev.json",
            json.dumps({"version": "0.5.1", "platforms": {"android": {"url": "a", "label": "Android app (.apk) · v0.1.0"}}}),
        )
        win = write(self.tmp / "win" / "Chief of Staff_0.6.0_x64-setup.exe")
        args = ["--version", "0.6.0", "--from", str(win.parent), "--previous", str(previous)]
        self.assertEqual(pub.main([*args, "--public-url", URL, "--out", str(self.out)]), 0)
        landing = json.loads((self.out / "latest.json").read_text())
        self.assertEqual(landing["platforms"]["android"]["label"], "Android app (.apk) · v0.1.0")

    def test_android_needs_a_real_apk_and_a_version(self) -> None:
        not_zip = write(self.tmp / "chief-of-staff-android-0.1.0.apk", b"nope")
        with self.assertRaises(SystemExit):
            pub.main(["--version", "0.5.1", "--android", str(not_zip), "--public-url", URL, "--out", str(self.out)])
        with self.assertRaises(SystemExit):
            pub.main(["--version", "0.5.1", "--android", str(self.apk("app-release.apk")), "--public-url", URL, "--out", str(self.out)])
        with self.assertRaises(SystemExit):  # neither --from nor --android
            pub.main(["--version", "0.5.1", "--public-url", URL, "--out", str(self.out)])


if __name__ == "__main__":
    unittest.main()
