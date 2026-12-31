#!/usr/bin/env bash
# Usage: scripts/release/release.sh [major|minor|""]
#   (nothing)  the next version: 0.11.1 -> 0.12.0
#   minor      a fix release:    0.11.1 -> 0.11.2
#   major      0.11.1 -> 1.0.0
#
# Run it on main. The next version is counted from the last tag, and the changelog must
# have its section: "### v0.11.2 (UNRELEASED)". After you have reviewed it, this dates the
# section, sets the version, commits on main and pushes. The rest happens on GitHub: once
# the tests have passed, release-tag.yml pushes the tag and starts the publication.
#
# If the tests fail, nothing is published. See "What happens when you run it?" in
# RELEASING.md.
set -euo pipefail

cd "$(dirname "$0")/../.."
source scripts/release/lib.sh

ACTIONS="https://github.com/ghantoos/lshell/actions"

confirm() {
    local answer=""
    read -r -p "$1 [y/N] " answer || true
    [[ "$answer" == "y" || "$answer" == "Y" ]]
}

[[ "$(git rev-parse --abbrev-ref HEAD)" == "main" ]] || die "Release from main."
[[ -z "$(git status --porcelain | grep -v " $CHANGELOG\$")" ]] ||
    die "Commit or stash your work first (only $CHANGELOG may be uncommitted)."
git fetch --quiet --tags origin main
[[ "$(git rev-parse HEAD)" == "$(git rev-parse origin/main)" ]] ||
    die "main is not the same as origin/main: pull or push first."

last="$(last_version)"
[[ -n "$last" ]] || die "There is no version tag in the history of main."
version="$(next_version "$last" "${1:-}")"
date="$(changelog_date "$version")"
[[ -n "$date" ]] || die "$CHANGELOG has no section for $version. Unreleased sections:
$(grep -F "(UNRELEASED)" "$CHANGELOG" || echo "(none)")"
notes="$(version_notes "$version")"
[[ -n "$notes" ]] || die "The section of $version in $CHANGELOG is empty."
[[ "$(head -n 1 "$DEB_CHANGELOG")" == "lshell ($version-"* ]] ||
    die "$DEB_CHANGELOG has no entry for $version."

if [[ "$date" == "UNRELEASED" ]]; then
    echo "lshell $last -> $version"
    printf '\nCommits since %s:\n' "$last"
    git log --no-merges --format='  %h %s' "$last..HEAD"
    printf '\nChangelog of %s:\n%s\n\n' "$version" "$notes"
    confirm "Is the changelog complete?" ||
        die "Nothing was changed. Complete $CHANGELOG and run this command again."
    confirm "Commit $version on main, push it, and publish it once the tests pass?" ||
        die "Cancelled. Nothing was changed."

    sed -i.bak "s|^### v${version//./\\.} (UNRELEASED)|### v$version $(date +%d/%m/%Y)|" "$CHANGELOG"
    sed -i.bak "s/^__version__ = \".*\"\$/__version__ = \"$version\"/" "$VERSION_FILE"
    sed -i.bak "s/^\(Version: *\).*/\1$version/" "$SPEC_FILE"
    rm -f "$CHANGELOG.bak" "$VERSION_FILE.bak" "$SPEC_FILE.bak"
    git add "$CHANGELOG" "$VERSION_FILE" "$SPEC_FILE"
    git commit --quiet -m "Release version $version"
    git push --quiet origin main
else
    [[ -z "$(git status --porcelain)" ]] ||
        die "$version is already dated in $CHANGELOG: commit or undo your changes first."
    [[ "$(file_version)" == "$version" ]] || die "$VERSION_FILE does not say $version."
    echo "$version is already committed ($date)."
fi

echo "GitHub publishes $version once the tests pass, there is nothing to wait for here:"
echo "$ACTIONS"
