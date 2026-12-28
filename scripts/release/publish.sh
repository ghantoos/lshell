#!/usr/bin/env bash
# Usage: scripts/release/publish.sh TAG      (run by .github/workflows/release.yml)
# Create the GitHub release of a tag, with its section of the changelog.
set -euo pipefail

cd "$(dirname "$0")/../.."
source scripts/release/lib.sh

tag="${1:?usage: publish.sh TAG}"
if [[ ! "$tag" =~ ^[0-9]+(\.[0-9]+)+$ ]]; then
    echo "$tag is not a final version: no GitHub release."
    exit 0
fi
[[ "$(file_version)" == "$tag" ]] || die "$VERSION_FILE does not say $tag."
date="$(changelog_date "$tag")"
[[ -n "$date" && "$date" != "UNRELEASED" ]] || die "$CHANGELOG has no release date for $tag."
if gh release view "$tag" >/dev/null 2>&1; then
    echo "The GitHub release of $tag already exists."
    exit 0
fi
version_notes "$tag" | gh release create "$tag" --verify-tag --title "lshell $tag" --notes-file -
