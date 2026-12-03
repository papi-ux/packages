"""Exercise the installer's release boundary and rpm-ostree request planning without privileges."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SOURCE = (Path(__file__).resolve().parents[1] / "site/install.sh").read_text()
TAG = "v1.5.1-beta.10"
RPM = "1.5.1~beta.10-1"
HOST_SHA, KMS_SHA = "a" * 64, "b" * 64
PAIR = [f"{name}-{RPM}.x86_64" for name in ("polaris", "polaris-kms")]
BOOT, STAGE = "c" * 64, "d" * 64


def shell_function(name):
    start = SOURCE.index(f"{name}() {{")
    return SOURCE[start:SOURCE.index("\n}", start) + 2] + "\n"


class ReleaseOffer(unittest.TestCase):
    def check(self, manager, offer, *, release="45", arch="x86_64"):
        code = ("set -eu\ndie() { echo \"$*\" >&2; exit 1; }\n" +
                shell_function("valid_commit") + shell_function("read_host_beta_offer") +
                'read_host_beta_offer\nprintf "%s %s %s" "$beta_url" "$beta_version" "$beta_suffix"')
        return subprocess.run(["sh", "-c", code], capture_output=True, text=True,
                              env=dict(os.environ, host_reason="", manager=manager, VERSION_ID=release,
                                       arch=arch, host_beta_offer=offer))

    def test_native_versions_and_canonical_release_only(self):
        for manager, tail, suffix, version in (
                ("dnf", "-|-", "fedora45-x86_64.rpm", RPM),
                ("rpm-ostree", "-|-", "fedora45-x86_64.rpm", RPM),
                ("pacman", f"{HOST_SHA}|{KMS_SHA}", "arch-x86_64.pkg.tar.zst", "1.5.1beta.10-1")):
            with self.subTest(manager=manager):
                result = self.check(manager, f"{TAG}|{HOST_SHA}|{KMS_SHA}|{tail}")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, f"https://github.com/papi-ux/polaris/releases/download/{TAG} {version} {suffix}")

    def test_bad_identities_and_unsupported_routes_stop(self):
        offer = f"{TAG}|{HOST_SHA}|{KMS_SHA}|-|-"
        for candidate in ("", offer + "|", offer + "\n" + offer, offer.replace(TAG, TAG + "/../v1.5.0"),
                          offer.replace(TAG, "v1.5.1-rc.10"), offer.replace(HOST_SHA, HOST_SHA.upper()),
                          offer.replace(KMS_SHA, "f" * 63)):
            with self.subTest(candidate=candidate):
                self.assertNotEqual(self.check("dnf", candidate).returncode, 0)
        for manager in ("pacman", "apt"):
            self.assertNotEqual(self.check(manager, offer).returncode, 0)
        self.assertNotEqual(self.check("dnf", offer, release="43").returncode, 0)
        self.assertNotEqual(self.check("dnf", offer, arch="aarch64").returncode, 0)

    def test_equal_version_rebuilds_are_ambiguous_on_both_managers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = root / "local/polaris-1.5.1beta.10-1"
            package.mkdir(parents=True)
            (root / "polaris.mtree").write_bytes(b"signed file manifest")
            code = ('set -eu\ndie() { echo "$*" >&2; exit 1; }\npacman_conf() { echo "$key_root"; }\n' +
                    shell_function("verify_installed_beta_contents").replace("pacman-conf DBPath", "pacman_conf DBPath") +
                    'verify_installed_beta_contents')
            for matches in (True, False):
                (package / "mtree").write_bytes(b"signed file manifest" if matches else b"other file manifest")
                for manager, version, row in (
                        ("pacman", "1.5.1beta.10-1", "polaris 1.5.1beta.10-1"),
                        ("dnf", RPM, f"polaris 0:{RPM} x86_64 {HOST_SHA if matches else KMS_SHA}")):
                    with self.subTest(manager=manager, matches=matches):
                        result = subprocess.run(["sh", "-c", code], capture_output=True, text=True,
                                                env=dict(os.environ, key_root=temporary, manager=manager,
                                                         beta_version=version, beta_host_header=HOST_SHA,
                                                         beta_inventory=row))
                        self.assertEqual(result.returncode, 0 if matches else 1, result.stderr)


PROGRAM = shell_function("read_ostree_target").split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]


class StableReview(unittest.TestCase):
    def test_local_beta_switch_uses_only_a_canonical_stable_marker(self):
        setup = """
set -eu
host_channel=stable local_beta_recovery=1.5.0~beta.3-1 ostree_action=now
boot_rpm=polaris-1.5.0~beta.3-1.x86_64 pending_rpm=- boot_kms=- pending_kms=-
layer_base=base boot_checksum=boot pending_checksum=- layer_kms=0 BASE_URL=https://invalid.example
curl() { printf '%s' "$marker"; return "$curl_status"; }
note() { :; }
rpm_newer() { printf '%s' "$newer"; }
read_ostree_target() { :; }
check_fedora_key() { :; }
configure_fedora_repo() { :; }
layer_ostree_package() { echo "$@"; }
complete_ostree_package() { echo kept; }
"""
        program = setup + shell_function("served_version") + shell_function("install_ostree_selection") + "install_ostree_selection"
        cases = [
            ("v1.5.0", "polaris >= 1.5.0-1"), ("v1.5.0.1\n", "polaris >= 1.5.0.1-1"),
            ("v2.13.10.20", "polaris >= 2.13.10.20-1"),
        ]
        invalid = ("v1.5.0.01", "V1.5.0.1", "v1.5.0.1.0", "v1.5.0.1-beta.1", "v1.5.0.1-rc.1",
                   "v1.5.0.١", "v1.5.0.1 ", " v1.5.0.1", "v1.5.0.1\nignored", "v1.5.0.1\n\n")
        cases.extend((bad, "kept") for bad in invalid)
        for marker, expected in cases:
            with self.subTest(marker=marker):
                result = subprocess.run(["sh", "-c", program], capture_output=True, text=True, check=True,
                                        env=dict(os.environ, marker=marker, curl_status="0", newer="0"))
                self.assertEqual(result.stdout.strip(), expected)
        for curl_status, newer in (("18", "0"), ("0", "1")):
            result = subprocess.run(["sh", "-c", program], capture_output=True, text=True, check=True,
                                    env=dict(os.environ, marker="v1.5.0.1", curl_status=curl_status, newer=newer))
            self.assertEqual(result.stdout.strip(), "kept")

    def test_atomic_review_describes_the_selected_stable_recovery(self):
        setup = """
set -eu
has_host() { return 0; }
has_client() { return 1; }
host_options_selected() { return 1; }
say() { echo "$*"; }
review_note() { echo "$*"; }
host_channel=stable operation=install manager=rpm-ostree sep=- run_setup=0
ostree_action=now host_options_reason=''
"""
        program = setup + shell_function("short_review") + "short_review\n"
        for current, target, expected in (
            ("1.5.1~beta.2-1", "1.5.1-1", "Switch the local Beta to Stable 1.5.1-1"),
            ("1.5.1~beta.2-1", "", "Keep Polaris Beta 1.5.1~beta.2-1"),
            ("external", "", "Its origin could not be verified"),
        ):
            with self.subTest(current=current, target=target):
                result = subprocess.run(["sh", "-c", program], text=True, capture_output=True,
                                        env={**os.environ, "local_beta_recovery": current, "return_stable_version": target})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(expected, result.stdout)


class Deployment(unittest.TestCase):
    def setUp(self):
        self.boot = dict(booted=True, staged=False, unlocked="none", checksum=BOOT, osname="bazzite", serial=0)
        self.boot.update({"requested-packages": ["unrelated-tool"], "requested-local-packages": [],
                          "requested-base-removals": ["unrelated-driver"]})
        self.status = {"transaction": None, "deployments": [self.boot]}
        self.live, self.pending = [], []
        self.hashes = dict(zip(PAIR, (HOST_SHA, KMS_SHA)))

    def query(self, command, *, text):
        if command == ("rpm-ostree", "status", "--json"):
            return json.dumps(self.status)
        if command == ("rpm-ostree", "db", "list", STAGE):
            return "\n".join(["ostree commit: " + STAGE, *self.pending])
        rows = self.live
        if command[:2] == ("rpm", "--root"):
            self.assertEqual(command[2], f"/sysroot/ostree/deploy/bazzite/deploy/{STAGE}.0")
            command, rows = (command[0], *command[3:]), self.pending
        self.assertEqual(command[:3], ("rpm", "-qa", "--qf"))
        if "%{SHA256HEADER}" in command[3]:
            return "\n".join(f"{nevra}|{self.hashes[nevra]}" for nevra in rows)
        return "\n".join(rows)

    def plan(self, kms="0"):
        stdout = io.StringIO()
        with patch.object(sys, "argv", ["installer", kms, "beta", RPM, ""]), \
                patch("subprocess.check_output", side_effect=self.query), \
                patch.object(Path, "is_file", return_value=False), contextlib.redirect_stdout(stdout):
            exec(compile(PROGRAM, "site/install.sh:read_ostree_target", "exec"), {})
        return stdout.getvalue().split()

    def stage(self):
        target = dict(self.boot, booted=False, staged=True, checksum=STAGE)
        target["base-checksum"] = BOOT
        self.status["deployments"].insert(0, target)
        return target

    def test_exact_local_pair_binds_unrelated_requests_and_base(self):
        before = self.plan(kms="1")
        self.assertEqual(before[8], "layer")
        target = self.stage()
        target["requested-local-packages"] = self.pending = PAIR
        after = self.plan(kms="1")
        self.assertEqual(after[8], "after-reboot")
        self.assertEqual(before[10], after[9])
        self.assertEqual(after[17:19], [HOST_SHA, KMS_SHA])
        target["requested-base-removals"] = ["different-driver"]
        self.assertNotEqual(before[10], self.plan(kms="1")[9])

    def test_existing_local_or_repo_helper_follows_without_enrolling_account(self):
        self.boot["requested-local-packages"] = self.live = PAIR
        plan = self.plan()
        self.assertEqual(plan[8], "now")
        self.assertEqual(plan[11:15], ["external", "1", "polaris", "polaris-kms"])
        self.boot["requested-local-packages"] = []
        self.boot["requested-packages"] += ["polaris >= 1.5.0-1", "polaris-kms"]
        plan = self.plan()
        self.assertEqual(plan[8], "layer")
        self.assertEqual(plan[13:15], ["polaris@>=@1.5.0-1", "polaris-kms"])

        self.boot["requested-packages"] = ["polaris >= 1.5.0.1-1", "polaris-kms >= 1.5.0.1-1"]
        self.assertEqual(self.plan()[13:15], ["polaris@>=@1.5.0.1-1", "polaris-kms@>=@1.5.0.1-1"])

    def test_ambiguous_or_image_owned_packages_remain_in_place(self):
        self.live = PAIR[:1]
        with self.assertRaisesRegex(SystemExit, "base image"):
            self.plan()
        self.boot["requested-local-packages"] = self.live
        self.boot["requested-packages"] += ["polaris"]
        with self.assertRaisesRegex(SystemExit, "ambiguous"):
            self.plan()
        self.boot["requested-packages"] = []
        self.boot["requested-base-removals"] = ["polaris"]
        with self.assertRaisesRegex(SystemExit, "override"):
            self.plan()

    def test_live_applied_commit_is_usable_but_an_unattributed_unlock_is_not(self):
        self.live = PAIR
        target = self.stage()
        target["requested-local-packages"] = self.pending = PAIR
        self.boot.update({"unlocked": "transient", "live-replaced": STAGE})
        self.assertEqual(self.plan()[8], "now")
        del self.boot["live-replaced"]
        with self.assertRaisesRegex(SystemExit, "unlocked"):
            self.plan()

    def test_refuse_pending_removal_and_active_transaction(self):
        self.boot["requested-local-packages"] = self.live = PAIR
        target = self.stage()
        target["requested-local-packages"] = self.pending = PAIR[:1]
        with self.assertRaisesRegex(SystemExit, "removes a Polaris"):
            self.plan()
        self.status["transaction"] = ["busy"]
        with self.assertRaisesRegex(SystemExit, "another rpm-ostree"):
            self.plan()


if __name__ == "__main__":
    unittest.main()
