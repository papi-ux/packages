#!/usr/bin/env bash
# Assemble dnf and pacman repositories from release assets that already exist.
#
# Polaris publishes Fedora 44/45 and Arch package pairs per tag. Previously an
# upgrade meant downloading one by hand and installing its exact filename. This
# turns those same packages into repositories, so `dnf upgrade` and `pacman -Syu`
# carry Polaris along with everything else on the host.
#
# Nothing is rebuilt. The package a repository serves is the package the release
# published and CI tested; the only difference is a signature on the repository
# copy. Rebuilding would mean shipping a second binary nobody tested, and the
# Fedora spec pulls a CUDA toolkit over the network during %build, which no
# sandboxed rebuild service will do anyway.
#
# Each ecosystem needs its own toolchain, so --only runs one at a time and the
# results are combined into a single output tree:
#
#   --only fedora   needs createrepo_c, rpm, rpmsign   (Fedora container)
#   --only arch     needs repo-add                     (Arch container)
#
# Usage:
#   scripts/build-package-repos.sh --only fedora --assets DIR --version 1.3.7 \
#       --output DIR [--base-url URL] [--gpg-key-id KEYID]
#
# Without --gpg-key-id the repositories are assembled unsigned, which is useful
# for checking the layout locally. Publishing unsigned is not supported.

set -euo pipefail

BASE_URL_DEFAULT='https://repo.papi-ux.com'
# Resolved from the script rather than the working directory, so publishing the static
# files below does not depend on where this was invoked from.
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

only=''
assets_dir=''
version=''
output_dir=''
base_url="$BASE_URL_DEFAULT"
gpg_key_id=''
release_tag=''
release_sha=''

die() {
  printf 'build-package-repos: %s\n' "$1" >&2
  exit 1
}

require() {
  command -v "$1" >/dev/null 2>&1 || die "$1 is required but not installed"
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --only) only="${2:-}"; shift 2 ;;
    --assets) assets_dir="${2:-}"; shift 2 ;;
    --version) version="${2:-}"; shift 2 ;;
    --output) output_dir="${2:-}"; shift 2 ;;
    --base-url) base_url="${2:-}"; shift 2 ;;
    --gpg-key-id) gpg_key_id="${2:-}"; shift 2 ;;
    --release-tag) release_tag="${2:-}"; shift 2 ;;
    --release-sha) release_sha="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,27p' "$0"; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
done

case "$only" in
  fedora|arch) ;;
  '') die 'missing --only (fedora or arch)' ;;
  *) die "--only must be fedora or arch, not: $only" ;;
esac
[ -n "$assets_dir" ] || die 'missing --assets'
[ -n "$version" ] || die 'missing --version'
[ -n "$output_dir" ] || die 'missing --output'
[ -d "$assets_dir" ] || die "assets directory does not exist: $assets_dir"

require gpg

if [ -n "$gpg_key_id" ]; then
  [ -n "$release_tag" ] || die 'signed repositories require --release-tag'
  [ -n "$release_sha" ] || die 'signed repositories require --release-sha'
  [[ ${#release_tag} -le 128 && "$release_tag" =~ ^v(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2,3}$ ]] ||
    die "release tag is not a stable semantic version: $release_tag"
  [[ "$release_sha" =~ ^[0-9a-fA-F]{40}$ ]] || die 'release SHA must be a full 40-character commit SHA'
  [ "${release_tag#v}" = "$version" ] ||
    die "release tag $release_tag does not match version $version"
fi

mkdir -p "$output_dir"

# The exact release assets. Naming them rather than globbing means a renamed or
# missing asset fails here, instead of publishing a repository that quietly
# offers nothing.
#
# polaris-kms is not optional. 1.4.13 moved the DRM/KMS capture capability into
# that package so an update would stop taking it away, and told people to run
# "dnf install polaris-kms" to get it. A repository that carries only the base
# package makes that instruction fail, and makes the upgrade command Polaris
# prints leave a broken dependency: polaris-kms pins "polaris = <exact version>",
# so moving one without the other is not a transaction the package manager can
# satisfy.
case "$only" in
  fedora) assets="Polaris-fedora44-x86_64.rpm Polaris-fedora45-x86_64.rpm" ;;
  arch) assets="Polaris-arch-x86_64.pkg.tar.zst" ;;
esac

# polaris-kms arrived in 1.4.13. An older release legitimately has no KMS package,
# so requiring one would make republishing an old tag impossible. The publish
# workflow applies the same rule when it decides a release is ready and when it
# checks the published tree; all three have to agree or a tag resolves ready and
# then dies on a package that never existed.
if [ "$(printf '%s\n%s\n' 1.4.13 "$version" | sort -V | head -1)" = 1.4.13 ]; then
  case "$only" in
    fedora) assets="$assets Polaris-kms-fedora44-x86_64.rpm Polaris-kms-fedora45-x86_64.rpm" ;;
    arch) assets="$assets Polaris-kms-arch-x86_64.pkg.tar.zst" ;;
  esac
fi

for name in $assets; do
  [ -f "$assets_dir/$name" ] || die "missing release asset: $assets_dir/$name"
done

printf 'Assembling %s repository for Polaris %s\n' "$only" "$version"

if [ "$only" = fedora ]; then
  require createrepo_c
  require rpm

  # Both package managers decide "is there an upgrade" from metadata inside the
  # package, never from its filename. A package whose internal version disagrees
  # with the release is one nobody ever upgrades to, and the failure is silent:
  # the repository works, it just never offers anything.
  # Repository clients compare the package metadata, not the release tag or
  # filename. Require the stable package identity exactly: accepting a commit
  # suffix here would publish 1.3.14.a1b2c3d-1 under a v1.3.14 marker.
  rm -rf "$output_dir/fedora"
  # Separate library families. DNF chooses the installed release at runtime,
  # including after an OS upgrade; never fall back to a different family.
  for fedora_release in 44 45; do
  fedora_prefix="fedora/$fedora_release"
  fedora_dir="$output_dir/$fedora_prefix/x86_64"
  mkdir -p "$fedora_dir"

  for name in $assets; do
  case "$name" in *"-fedora${fedora_release}-x86_64.rpm") ;; *) continue ;; esac
  asset="$assets_dir/$name"
  rpm_evr="$(rpm --queryformat '%{EPOCHNUM}:%{VERSION}-%{RELEASE}' -qp "$asset" 2>/dev/null)"
  [ "$rpm_evr" = "0:$version-1" ] ||
    die "$name reports epoch:version-release $rpm_evr but the release requires 0:$version-1"

  cp "$asset" "$fedora_dir/"
  rpm_in_repo="$fedora_dir/$(basename "$asset")"

  if [ -n "$gpg_key_id" ]; then
    require rpmsign
    # Signs the repository copy only. The published release asset is untouched,
    # so a package installed by hand and one installed from the repository are
    # the same build.
    rpmsign --define "_gpg_name $gpg_key_id" --addsign "$rpm_in_repo"

    # The signature lands in the RSAHEADER header, not SIGPGP -- SIGPGP reads
    # back empty on a correctly signed package, so checking it would reject
    # every good build. The key has to be RSA: rpmsign exits 0 on an Ed25519
    # key and signs nothing at all, which is why this is verified rather than
    # trusted.
    signature="$(rpm --queryformat '%{RSAHEADER:pgpsig}' -qp "$rpm_in_repo" 2>/dev/null)"
    case "$signature" in
      *'Key ID'*) ;;
      *) die 'rpmsign exited 0 but the RPM carries no signature (is the key RSA?)' ;;
    esac
    printf '  signed %s (%s)\n' "$(basename "$rpm_in_repo")" "$signature"

    require python3
    release_digest="$(sha256sum "$asset" | awk '{print $1}')"
    repository_digest="$(sha256sum "$rpm_in_repo" | awk '{print $1}')"
    provenance="$rpm_in_repo.provenance.json"
    python3 - "$provenance" "$release_tag" "$release_sha" \
      "$(basename "$asset")" "$release_digest" "$repository_digest" <<'PY'
import json
import sys

path, tag, release_sha, asset_name, release_digest, repository_digest = sys.argv[1:]
document = {
    "schema": "papi-ux-package-provenance-v1",
    "ecosystem": "fedora",
    "tag": tag,
    "release_sha": release_sha.lower(),
    "release_asset": asset_name,
    "release_asset_sha256": release_digest,
    "repository_asset_sha256": repository_digest,
}
with open(path, "w", encoding="utf-8") as handle:
    json.dump(document, handle, indent=2, sort_keys=True)
    handle.write("\n")
PY
    gpg --batch --yes --detach-sign --armor --local-user "$gpg_key_id" "$provenance"
  fi
  done

  createrepo_c --quiet "$fedora_dir"
  [ -f "$fedora_dir/repodata/repomd.xml" ] || die 'createrepo_c produced no repomd.xml'

  if [ -n "$gpg_key_id" ]; then
    gpg --batch --yes --detach-sign --armor --local-user "$gpg_key_id" \
      "$fedora_dir/repodata/repomd.xml"
  fi

  done

  # Old, pinned repo files still fetch this path. Keep a byte-identical 44 copy
  # while the shared repo file below lets upgraded hosts select 45 themselves.
  cp -a "$output_dir/fedora/44/x86_64" "$output_dir/fedora/x86_64"
  cat > "$output_dir/fedora/polaris.repo" <<EOF
[polaris]
name=Polaris
baseurl=$base_url/fedora/\$releasever/\$basearch
enabled=1
gpgcheck=1
repo_gpgcheck=1
gpgkey=$base_url/polaris.gpg
metadata_expire=6h
EOF
fi

if [ "$only" = arch ]; then
  require repo-add
  require bsdtar

  arch_dir="$output_dir/arch/x86_64"
  rm -rf "$output_dir/arch"
  mkdir -p "$arch_dir"

  arch_basenames=()
  arch_pkgver=''
  for name in $assets; do
    cp "$assets_dir/$name" "$arch_dir/"
    arch_in_repo="$arch_dir/$name"
    pkginfo="$(bsdtar -xOf "$arch_in_repo" .PKGINFO)"
    pkgname="$(sed -n 's/^pkgname = //p' <<< "$pkginfo")"
    pkgver="$(sed -n 's/^pkgver = //p' <<< "$pkginfo")"
    pkgarch="$(sed -n 's/^arch = //p' <<< "$pkginfo")"
    expected_name=polaris
    [[ "$name" != Polaris-kms-* ]] || expected_name=polaris-kms
    pkgrel="${pkgver##*-}"
    pkgrel_ok=true
    case "$pkgrel" in ''|0*|*[!0123456789]*) pkgrel_ok=false ;; esac
    [[ "$pkgname" = "$expected_name" && "$pkgver" = "$version-$pkgrel" && "$pkgrel_ok" = true && "$pkgver" != */* && "$pkgarch" = x86_64 ]] ||
      die "$name does not contain the expected $expected_name ${version}-<pkgrel>=1 x86_64 package (got $pkgname $pkgver $pkgarch)"
    if [ -z "$arch_pkgver" ]; then
      arch_pkgver="$pkgver"
    elif [ "$pkgver" != "$arch_pkgver" ]; then
      die "$name carries version $pkgver, which does not match $arch_pkgver"
    fi
    if [ "$expected_name" = polaris-kms ]; then
      grep -Fxq "depend = polaris=$arch_pkgver" <<< "$pkginfo" ||
        die "$name must pin exact dependency polaris=$arch_pkgver"
    fi

    # Preserve the fixed download URL. Pacman caches the database filename across releases.
    repo_name="$pkgname-$pkgver-$pkgarch.pkg.tar.zst"
    cp "$arch_in_repo" "$arch_dir/$repo_name"
    if [ -n "$gpg_key_id" ]; then
      gpg --batch --yes --detach-sign --no-armor --local-user "$gpg_key_id" "$arch_in_repo"
      [ -f "$arch_in_repo.sig" ] ||
        die "gpg reported success but no detached signature exists for $name"
      cp "$arch_in_repo.sig" "$arch_dir/$repo_name.sig"
    fi
    arch_basenames+=("$repo_name")
  done

  if [ -n "$gpg_key_id" ]; then
    ( cd "$arch_dir" && repo-add --quiet --sign --key "$gpg_key_id" \
        polaris.db.tar.gz "${arch_basenames[@]}" )
    [ -f "$arch_dir/polaris.db.tar.gz.sig" ] || die 'repo-add did not sign the database'
  else
    ( cd "$arch_dir" && repo-add --quiet polaris.db.tar.gz "${arch_basenames[@]}" )
  fi
  [ -f "$arch_dir/polaris.db" ] || die 'repo-add produced no polaris.db'

  # repo-add leaves polaris.db and polaris.files as symlinks to the .tar.gz.
  # pacman fetches polaris.db by name over HTTP, and a static host serves a
  # symlink as its target's name in a text file rather than following it, so
  # these are materialized as real files with fresh timestamps.
  for link in polaris.db polaris.files polaris.db.sig polaris.files.sig; do
    if [ -L "$arch_dir/$link" ]; then
      target="$(readlink "$arch_dir/$link")"
      rm "$arch_dir/$link"
      cp "$arch_dir/$target" "$arch_dir/$link"
    fi
  done
  for db_artifact in polaris.db polaris.db.tar.gz polaris.files polaris.files.tar.gz \
                     polaris.db.sig polaris.db.tar.gz.sig polaris.files.sig polaris.files.tar.gz.sig; do
    [ -f "$arch_dir/$db_artifact" ] && touch "$arch_dir/$db_artifact"
  done

  # The versions and versioned filenames pacman will compare against, read back
  # out of the database it just wrote rather than trusted from inputs. Every
  # entry is checked, not just the first: polaris-kms pins "polaris=<exact version>",
  # so one of the two carrying a different pkgrel is a dependency nothing can satisfy.
  db_versions="$(tar -xzOf "$arch_dir/polaris.db.tar.gz" --wildcards '*/desc' |
    awk '/^%VERSION%$/ { getline; print }')"
  db_entries=0
  for db_version in $db_versions; do
    db_entries=$((db_entries + 1))
    [ "$db_version" = "$arch_pkgver" ] ||
      die "pacman database reports version $db_version but the release requires $arch_pkgver"
  done
  expected_entries="$(printf '%s\n' $assets | wc -l | tr -d ' ')"
  [ "$db_entries" = "$expected_entries" ] ||
    die "pacman database holds $db_entries packages but $expected_entries were assembled"
  for repo_name in "${arch_basenames[@]}"; do
    pkg_entry="${repo_name%-x86_64.pkg.tar.zst}"
    db_filename="$(tar -xzOf "$arch_dir/polaris.db.tar.gz" "$pkg_entry/desc" |
      awk '/^%FILENAME%$/ { getline; print }')"
    [ "$db_filename" = "$repo_name" ] ||
      die "pacman database filename for $pkg_entry is ${db_filename:-missing}, expected $repo_name"
    if [[ "$pkg_entry" == polaris-kms-* ]]; then
      tar -xzOf "$arch_dir/polaris.db.tar.gz" "$pkg_entry/desc" |
        awk '/^%DEPENDS%$/ { in_dep=1; next } /^%/ { in_dep=0 } in_dep && NF { print }' |
        grep -Fxq "polaris=$arch_pkgver" ||
        die "pacman database entry $pkg_entry does not pin polaris=$arch_pkgver"
    fi
  done
  printf '  database records %s\n' "$arch_pkgver"

  # Without an explicit SigLevel pacman falls back to the checksum in the
  # database and reports "Validated By: SHA-256 Sum" -- it never looks at the
  # signature, so an attacker who can rewrite the database rewrites the
  # checksum with it. Requiring both closes that.
  cat > "$output_dir/arch/polaris.conf" <<EOF
[polaris]
SigLevel = Required DatabaseRequired
Server = $base_url/arch/\$arch
EOF
fi

if [ -n "$gpg_key_id" ]; then
  gpg --batch --yes --armor --export "$gpg_key_id" > "$output_dir/polaris.gpg"
  [ -s "$output_dir/polaris.gpg" ] || die 'exported public key is empty'
fi

# Published as-is beside the repository it configures, so the one-line install is
# curl -fsSL $base_url/install.sh | sh. It belongs here rather than in the product
# repository because it adds this repository, and because a reader who trusts this
# host for packages is already trusting it for the script that points at them.
for static_file in "$repo_root"/site/*; do
  [ -f "$static_file" ] || continue
  install -m 0755 "$static_file" "$output_dir/$(basename "$static_file")"
done
[ -s "$output_dir/install.sh" ] || die 'install.sh was not published'

# The installer points at wherever it is served from, not at production. A test
# deployment whose installer adds the real repository would be a trap, and the
# source keeps the production default so running it from a checkout still works.
installer_base_count="$(grep -c "^BASE_URL='" "$output_dir/install.sh" || true)"
[ "$installer_base_count" = 1 ] ||
  die "install.sh has $installer_base_count BASE_URL assignments, expected exactly 1"
sed -i "s|^BASE_URL='.*'$|BASE_URL='$base_url'|" "$output_dir/install.sh"
grep -q "^BASE_URL='$base_url'$" "$output_dir/install.sh" ||
  die 'could not point install.sh at this base URL'
sh -n "$output_dir/install.sh" || die 'published install.sh does not parse'
# Parsing is not running. --help exercises the argument loop and touches nothing, and it is
# where a helper used above its definition shows up: that exits 127 while sh -n stays happy.
sh "$output_dir/install.sh" --help >/dev/null ||
  die 'published install.sh cannot run --help, so something is used before it is defined'

printf 'Done. %s repository contents:\n' "$only"
find "$output_dir/$only" -type f | sort | sed 's/^/  /'
