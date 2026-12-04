#!/usr/bin/env bash
# Exercise the three publisher entry points without contacting a release service.
set -euo pipefail
scratch="$(mktemp -d)"
trap 'rm -rf -- "$scratch"' EXIT

# Run the actual resolve step through its first release lookup. The stand-in
# rejects every call, so an accepted explicit tag stops at that boundary.
awk '/^      - id: pick$/ { pick=1 }
     pick && /^        run: \|$/ { body=1; next }
     body && /^          / { print substr($0, 11); next }
     body && NF { exit }' .github/workflows/publish.yml > "$scratch/resolve"
gh() { echo "fixture release lookup: $*" >&2; return 1; }
export -f gh

expect_stop() {
  local message="$1"
  shift
  if "$@" > "$scratch/output" 2>&1 || ! grep -Fxq -- "$message" "$scratch/output"; then
    printf 'Expected the publisher to stop at %s\n' "$message" >&2
    cat "$scratch/output" >&2
    exit 1
  fi
}

check_tag() {
  local tag="$1" valid="$2" resolve_error build_error verify_error
  if [[ "$valid" == yes ]]; then
    resolve_error="fixture release lookup: api repos/fixture/polaris/releases/tags/$tag"
    build_error="build-package-repos: release SHA must be a full 40-character commit SHA"
    verify_error="verify-public-repository: missing --expected-fingerprint"
  else
    resolve_error="$tag is not a stable semantic-version tag"
    build_error="build-package-repos: release tag is not a stable semantic version: $tag"
    verify_error="verify-public-repository: tag is not a stable version tag: $tag"
  fi
  REQUESTED_TAG="$tag" POLARIS_REPO=fixture/polaris expect_stop "$resolve_error" bash -eu "$scratch/resolve"
  expect_stop "$build_error" bash scripts/build-package-repos.sh --only fedora --assets "$scratch" \
    --version "${tag#v}" --output "$scratch/repo" --gpg-key-id fixture --release-tag "$tag" --release-sha short
  expect_stop "$verify_error" bash scripts/verify-public-repository.sh --only fedora --tag "$tag"
}

for tag in v1.5.0 v1.5.0.0 v1.5.0.1 v2.13.10.20; do check_tag "$tag" yes; done
for tag in V1.5.0.1 v1.5 v01.5.0 v1.05.0.1 v1.5.00.1 v1.5.0.01 v1.5.0.1.0 \
  v1.5.0-beta.1 v1.5.0.1-beta.1 v1.5.0.1-rc.1 v1.5.0.١ 'v1.5.0.1 ' ' v1.5.0.1' \
  "v1.5.0.1$(printf '%0121d' 0)"; do check_tag "$tag" no; done
echo 'Publisher tag guards PASS'
