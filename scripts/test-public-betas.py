"""Exercise the shipped discovery functions with anonymous HTTP fixtures and no package tools."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


SOURCE = (Path(__file__).resolve().parents[1] / "site/install.sh").read_text()
FUNCTIONS = SOURCE[SOURCE.index("published_beta() {"):SOURCE.index("has_host() {")]
CONSTANTS = "\n".join(line for line in SOURCE.splitlines() if line.startswith(("BASE_URL=", "NOVA_FEED=", "NOVA_APP=")))
SHELL = os.environ.get("INSTALL_SH", "/bin/sh")
MARKER = "https://repo.papi-ux.com/PUBLISHED_TAG"
NOVA = "https://updates.papi-ux.com/nova"
APP = "com.papi_ux.Nova"
REF = NOVA + "/repo/refs/heads/app/" + APP + "/x86_64/"
STABLE = "v1.9.12"
BETA = "v1.10.0-beta.10"
FEDORA = "fedora45-x86_64.rpm"
ARCH = "arch-x86_64.pkg.tar.zst"
HOST = "published_host_beta"
PLAYER = "published_nova_beta"


def api(product):
    return "https://api.github.com/repos/papi-ux/" + product


def release(product, tag, **fields):
    return dict({"tag_name": tag, "draft": False, "prerelease": "-" in tag,
                 "published_at": "2026-11-27T12:34:56Z",
                 "html_url": "https://github.com/papi-ux/" + product + "/releases/tag/" + tag,
                 "assets": []}, **fields)


def asset(name, tag, digit):
    return {"name": name, "digest": "sha256:" + digit * 64, "size": 65000, "state": "uploaded",
            "browser_download_url": "https://github.com/papi-ux/polaris/releases/download/" + tag + "/" + name}


def packages(tag, suffix):
    names = ["Polaris-" + suffix, "Polaris-kms-" + suffix]
    if suffix == ARCH:
        names += [name + ".sig" for name in names]
    return [asset(name, tag, digit) for name, digit in zip(names, "abcd")]


def identity(tag=BETA, arch=False):
    signatures = ["c" * 64, "d" * 64] if arch else ["-", "-"]
    return "|".join([tag, "a" * 64, "b" * 64] + signatures)


class PublicBetas(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.outputs = {}
        self.urls = self.root / "requests"
        (self.bin / "python3").symlink_to(sys.executable)
        for name in ("sha256sum", "awk", "bsdtar", "vercmp", "pacman-conf"):
            (self.bin / name).symlink_to("/bin/false")  # Only their availability may be queried.
        self.gpg = self.bin / "gpg"
        self.gpg.write_text("#!/bin/sh\n"
                            '[ "$*" = "--no-options --homedir /dev/null --dump-options" ] || exit 1\n'
                            "echo --assert-signer\n")
        self.gpg.chmod(0o755)
        self.curl = self.bin / "curl"
        self.curl.write_text("#!" + sys.executable + "\n" + r"""
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
assert args[0] == "--disable" and args[-1].startswith("https://")
assert "--location" not in args and args[args.index("--proto") + 1] == "=https"
assert args[args.index("--write-out") + 1] == r"\n%{http_code}"
root = Path(os.environ["FIXTURE"])
url = args[-1]
with (root / "requests").open("a") as requests:
    print(url, file=requests)
response = json.loads((root / "responses.json").read_text())[url]
if response.get("wait"):
    time.sleep(response["wait"])
sys.stdout.write(response["body"] + "\n" + str(response.get("status", 200)))
sys.exit(response.get("exit", 0))
""")
        self.curl.chmod(0o755)
        self.put(MARKER, STABLE + "\n")
        self.host_assets = packages(BETA, FEDORA)
        self.releases("polaris", [release("polaris", STABLE), release("polaris", BETA, assets=self.host_assets)])
        self.releases("nova", [release("nova", BETA), release("nova", STABLE)])
        self.feed("beta", BETA, "e")
        self.feed("stable", STABLE, "f")

    def put(self, url, body, **wire):
        self.outputs[url] = dict(body=body if isinstance(body, str) else json.dumps(body), **wire)

    def feed(self, channel, tag, digit, **values):
        manifest = dict({"channel": channel, "version": tag, "appId": APP, "arch": "x86_64", "commit": digit * 64},
                        **values)
        self.put(NOVA + "/" + channel + ".json", manifest)
        self.put(REF + channel, digit * 64 + "\n")

    def releases(self, product, rows, extra_tags=()):
        prefix = api(product)
        tags = set([row["tag_name"] for row in rows] + list(extra_tags))
        refs = [{"ref": "refs/tags/" + tag} for tag in sorted(tags) if tag.startswith("v")]
        self.put(prefix + "/git/matching-refs/tags/v", refs)
        for offset in range(0, len(rows) + 1, 20):
            page = "" if offset == 0 else "&page=" + str(1 + offset // 20)
            self.put(prefix + "/releases?per_page=20" + page, rows[offset:offset + 20])

    def probe(self, function, expected="", **changes):
        variables = dict(arch="x86_64", VERSION_ID="45", manager="dnf", host_reason="", nova_reason="", operation="install")
        (self.root / "responses.json").write_text(json.dumps(self.outputs))
        self.urls.write_text("")
        env = dict(variables, **changes)
        env.update(PATH=str(self.bin), HOME=str(self.home), FIXTURE=str(self.root), LC_ALL="C")
        result = subprocess.run([SHELL], text=True, input="set -eu\n" + CONSTANTS + "\n" + FUNCTIONS + function + "\n",
                                env=env, cwd=self.root, capture_output=True, timeout=7)
        calls = self.urls.read_text().splitlines()
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, expected + "\n" if expected else "", ""), calls)
        self.assertEqual(list(self.home.iterdir()), [])
        return calls

    def test_both_one_and_neither(self):
        for host, player in ((True, True), (False, True), (True, False), (False, False)):
            with self.subTest(host=host, nova=player):
                rows = [release("polaris", STABLE)]
                if host:
                    rows.append(release("polaris", BETA, assets=self.host_assets))
                self.releases("polaris", rows)
                self.feed("beta", BETA if player else STABLE, "e")
                host_reads = self.probe(HOST, identity() if host else "")
                player_reads = self.probe(PLAYER, BETA + "|" + "e" * 64 if player else "")
                self.assertTrue(all("nova" not in url for url in host_reads))
                self.assertTrue(all("polaris" not in url for url in player_reads))
                if not host:
                    self.assertEqual(host_reads, [MARKER, api("polaris") + "/git/matching-refs/tags/v"])
                if not player:
                    self.assertEqual(player_reads, [NOVA + "/beta.json"])

    def test_manager_selects_only_its_own_package_pair(self):
        for manager, fedora, suffix in (("dnf", "44", "fedora44-x86_64.rpm"), ("dnf", "45", FEDORA),
                                        ("rpm-ostree", "44", "fedora44-x86_64.rpm"), ("rpm-ostree", "45", FEDORA),
                                        ("pacman", "", ARCH)):
            with self.subTest(manager=manager, version=fedora):
                self.releases("polaris", [release("polaris", BETA, assets=packages(BETA, suffix)), release("polaris", STABLE)])
                self.probe(HOST, identity(arch=suffix == ARCH), manager=manager, VERSION_ID=fedora)
        for changes in ({"arch": "aarch64"}, {"host_reason": "unsupported distro"}, {"VERSION_ID": "43"},
                        {"VERSION_ID": "45/evil"}, {"manager": "apt"}, {"operation": "uninstall"}):
            self.assertEqual(self.probe(HOST, **changes), [])
        for changes in ({"arch": "aarch64"}, {"nova_reason": "root account"}, {"operation": "uninstall"}):
            self.assertEqual(self.probe(PLAYER, **changes), [])

    def test_numeric_version_and_latest_beta(self):
        for stable, beta in (("v1.9.9", "v1.9.10-beta.10"), ("v1.9.99", BETA), ("v9.99.99", "v10.0.0-beta.10")):
            with self.subTest(stable=stable, beta=beta):
                self.put(MARKER, stable)
                older = beta.replace("beta.10", "beta.9")
                self.releases("polaris", [release("polaris", older), release("polaris", stable),
                                          release("polaris", beta, assets=packages(beta, FEDORA))])
                self.probe(HOST, identity(beta))
        self.releases("nova", [release("nova", BETA), release("nova", "v1.10.0-beta.11"), release("nova", STABLE)])
        self.probe(PLAYER)

    def test_newer_public_rc_or_stable_closes_beta(self):
        for product, function in (("polaris", HOST), ("nova", PLAYER)):
            for superseding in ("v1.10.0-rc.2", "v1.10.0", "v2.0.0-rc.1", "v2.0.0"):
                with self.subTest(product=product, superseding=superseding):
                    self.releases(product, [release(product, BETA, assets=self.host_assets), release(product, STABLE),
                                            release(product, superseding)])
                    self.probe(function)
            self.releases(product, [release(product, BETA, assets=self.host_assets), release(product, STABLE),
                                    release(product, "v1.9.13")])
            self.probe(function)  # Stable publisher and release history disagree.

    def test_maintenance_stable_tracks_public_releases(self):
        old, stable = "v1.5.0", "v1.5.0.1"
        beta = "v1.5.1-beta.2"
        rows = [release("polaris", tag) for tag in (old, stable, "v1.5.1-beta.1")]
        rows.append(release("polaris", beta, assets=packages(beta, FEDORA)))
        self.releases("polaris", rows)
        self.put(MARKER, stable + "\n")
        self.probe(HOST, identity(beta))
        self.put(MARKER, old)
        self.probe(HOST)  # Both Stable releases are public, but the marker still names the old one.
        self.put(MARKER, stable)
        for newer in ("v1.5.0.10", "v1.5.1-rc.1", "v1.5.1"):
            with self.subTest(newer=newer):
                self.releases("polaris", rows + [release("polaris", newer)])
                self.probe(HOST)

    def test_malformed_maintenance_markers_are_refused(self):
        for tag in ("v1.5.0.01", "V1.5.0.1", "v1.5.0.1.0", "v1.5.0.1-beta.1",
                    "v1.5.0.1-rc.1", "v1.5.0.١", "v1.5.0.1 ", " v1.5.0.1"):
            with self.subTest(tag=tag):
                self.put(MARKER, tag)
                self.releases("polaris", [release("polaris", tag), release("polaris", BETA, assets=self.host_assets)])
                self.probe(HOST)

    def test_four_part_prerelease_is_never_a_beta_offer(self):
        tag = "v1.5.1.1-beta.1"
        stable = "v1.5.0.1"
        self.put(MARKER, stable)
        self.releases("polaris", [release("polaris", stable), release("polaris", tag, assets=packages(tag, FEDORA))])
        self.probe(HOST)

    def test_nova_maintenance_stable_and_next_beta(self):
        stable, beta = "v1.5.0.1", "v1.5.1-beta.2"
        self.feed("stable", stable, "f")
        self.feed("beta", beta, "e")
        self.releases("nova", [release("nova", tag) for tag in ("v1.5.0", stable, beta)])
        self.probe(PLAYER, beta + "|" + "e" * 64)

    def test_draft_tag_only_and_withdrawal(self):
        for product, function in (("polaris", HOST), ("nova", PLAYER)):
            stable = release(product, STABLE)
            for row in ({"draft": True}, {"prerelease": False}, {"published_at": None},
                        {"published_at": "2026-99-99T00:00:00Z"},
                        {"html_url": "https://example.invalid/"}):
                with self.subTest(product=product, row=row):
                    self.releases(product, [stable, release(product, BETA, assets=self.host_assets, **row)])
                    self.probe(function)
            self.releases(product, [stable], extra_tags=[BETA])
            self.probe(function)
            good = release(product, BETA, assets=self.host_assets)
            self.releases(product, [stable, good], extra_tags=["v1.10.0-rc.1"])
            self.probe(function, identity() if product == "polaris" else BETA + "|" + "e" * 64)
            self.releases(product, [stable])
            self.probe(function)

    def test_latest_beta_lacks_an_asset_or_digest(self):
        for index, change in ((0, None), (1, None), (0, {"state": "open"}), (1, {"size": 0}),
                              (1, {"digest": "sha256:" + "A" * 64}), (0, {"digest": "sha256:" + "a" * 63}),
                              (0, {"browser_download_url": "https://example.invalid/rpm"})):
            with self.subTest(index=index, change=change):
                assets = packages(BETA, FEDORA)
                if change is None:
                    assets.pop(index)
                else:
                    assets[index].update(change)
                older = "v1.10.0-beta.9"
                self.releases("polaris", [release("polaris", older, assets=packages(older, FEDORA)),
                                          release("polaris", BETA, assets=assets), release("polaris", STABLE)])
                self.probe(HOST)
        assets = packages(BETA, FEDORA)
        self.releases("polaris", [release("polaris", BETA, assets=assets + [assets[0]]), release("polaris", STABLE)])
        self.probe(HOST)

    def test_arch_requires_both_detached_signatures_and_their_digests(self):
        for index in (2, 3):
            for missing in (True, False):
                with self.subTest(index=index, missing=missing):
                    assets = packages(BETA, ARCH)
                    if missing:
                        assets.pop(index)
                    else:
                        assets[index]["digest"] = None
                    self.releases("polaris", [release("polaris", BETA, assets=assets), release("polaris", STABLE)])
                    self.probe(HOST, manager="pacman")
        self.releases("polaris", [release("polaris", BETA, assets=packages(BETA, "arch-x86_64.pkg.tar.xz")),
                                  release("polaris", STABLE)])
        self.probe(HOST, manager="pacman")

    def test_feed_identity_and_both_live_refs(self):
        for channel, tag, digit in (("beta", BETA, "e"), ("stable", STABLE, "f")):
            for change in ({"appId": "org.another.App"}, {"arch": "aarch64"}, {"channel": "wrong"},
                           {"commit": digit.upper() * 64}, {"commit": digit * 63}, {"version": "unknown"}):
                with self.subTest(channel=channel, change=change):
                    self.feed(channel, tag, digit)
                    url = NOVA + "/" + channel + ".json"
                    self.put(url, dict(json.loads(self.outputs[url]["body"]), **change))
                    self.probe(PLAYER)
            self.feed(channel, tag, digit)
            self.put(REF + channel, "9" * 64)
            self.probe(PLAYER)
            self.put(REF + channel, digit * 64 + "\v")
            self.probe(PLAYER)
            self.feed(channel, tag, digit)
        self.feed("beta", BETA, "f")
        self.probe(PLAYER)

    def test_beta_tag_syntax_and_stable_tracking(self):
        for tag in ("", "v1.9.12-beta.99", STABLE, "v1.9.1-beta.9", "v1.10.0-rc.1", "v1.10.0-beta",
                    "v1.10.0-beta.01", "v01.10.0-beta.1", BETA + "\n", BETA + "/path", BETA + "+build"):
            with self.subTest(tag=tag):
                self.feed("beta", tag, "e")
                self.probe(PLAYER)
                self.releases("polaris", [release("polaris", STABLE), release("polaris", tag, assets=packages(tag, FEDORA))])
                self.probe(HOST)

    def test_late_page_publication_and_ambiguous_page(self):
        # Release order is independent of version. An RC can reside on page two.
        stable = release("polaris", STABLE)
        beta = release("polaris", BETA, assets=self.host_assets)
        publicity = [release("polaris", "nightly-" + str(i)) for i in range(18)]
        rc = release("polaris", "v1.10.0-rc.1")
        self.releases("polaris", [stable, beta] + publicity + [rc])
        url = api("polaris") + "/releases?per_page=20&page=2"
        self.assertIn(url, self.probe(HOST))
        self.put(url, [], status=503)
        self.probe(HOST)
        self.releases("polaris", [stable, beta] + publicity + [stable], extra_tags=[rc["tag_name"]])
        self.probe(HOST)  # Publication changed or page repeated.

    def test_communication_and_body_bounds(self):
        for url, fn in ((MARKER, HOST), (api("polaris") + "/git/matching-refs/tags/v", HOST),
                        (api("polaris") + "/releases?per_page=20", HOST), (NOVA + "/beta.json", PLAYER),
                        (NOVA + "/stable.json", PLAYER), (REF + "beta", PLAYER), (REF + "stable", PLAYER)):
            original = self.outputs[url]
            for response in (dict(original, status=302), dict(original, status=404), dict(original, exit=28), {"body": ""}):
                with self.subTest(url=url, response={k: v for k, v in response.items() if k != "body"}):
                    self.outputs[url] = response
                    self.probe(fn)
            self.outputs[url] = original
        beta_url = NOVA + "/beta.json"
        original = self.outputs[beta_url]["body"]
        for body in (original + " " * 8193, original.replace("{", '{"arch":"other",', 1), original[:-1], "[]"):
            self.put(beta_url, body)
            self.probe(PLAYER)

    def test_optional_tools_and_deadline(self):
        self.put(MARKER, STABLE, wait=12)
        start = time.monotonic()
        self.probe(HOST)
        self.assertLess(time.monotonic() - start, 6)
        self.curl.unlink()
        self.probe(PLAYER)
        (self.bin / "python3").unlink()
        self.probe(HOST)
        self.probe(PLAYER)

    def test_host_verifiers_before_network_and_an_independent_player(self):
        for manager, tools in (("dnf", ("sha256sum", "awk")), ("rpm-ostree", ("sha256sum", "awk")),
                               ("pacman", ("sha256sum", "awk", "gpg", "bsdtar", "vercmp", "pacman-conf"))):
            for name in tools:
                with self.subTest(manager=manager, absent=name):
                    tool = self.bin / name
                    saved = tool.rename(self.root / name)
                    self.assertEqual(self.probe(HOST, manager=manager), [])
                    self.probe(PLAYER, BETA + "|" + "e" * 64)
                    saved.rename(tool)
        for output, status in (("--assert-signer-extra", 0), ("--assert-signer", 1)):
            self.gpg.write_text("#!/bin/sh\necho " + output + "\nexit " + str(status) + "\n")
            self.assertEqual(self.probe(HOST, manager="pacman"), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
