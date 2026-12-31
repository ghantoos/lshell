#!/usr/bin/env bash
# Usage: scripts/release/tag.sh      (run by .github/workflows/release-tag.yml)
# The tests have passed for this commit of main. If it has a new final version, push its
# tag and start the two workflows that publish it. Other commits change nothing.
set -euo pipefail

cd "$(dirname "$0")/../.."
source scripts/release/lib.sh

version="$(file_version)"
date="$(changelog_date "$version")"
if [[ ! "$version" =~ ^[0-9]+(\.[0-9]+)+$ || -z "$date" || "$date" == "UNRELEASED" ]]; then
    echo "$version is not a version to release."
    exit 0
fi

commit="$(git rev-parse HEAD)"
tagged="$(git rev-parse --quiet --verify "refs/tags/$version^{commit}" || true)"
if [[ -z "$tagged" ]]; then
    git tag -a "$version" -m "lshell $version"
    git push --quiet origin "refs/tags/$version"
elif [[ "$tagged" != "$commit" ]] || gh release view "$version" >/dev/null 2>&1; then
    echo "$version is already released."
    exit 0
fi

# GitHub does not start workflows for a tag that a workflow has pushed.
gh workflow run pypi-publish.yml --ref "$version"
gh workflow run release.yml --ref "$version"
echo "Tag $version is pushed. The two workflows publish it on PyPI and create its GitHub release."
