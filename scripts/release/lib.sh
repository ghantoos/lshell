# Shared by release.sh and publish.sh (sourced, not run).
VERSION_FILE="lshell/variables.py"
SPEC_FILE="rpm/lshell.spec"
CHANGELOG="CHANGELOG.md"
DEB_CHANGELOG="debian/changelog"

die() {
    echo "$*" >&2
    exit 1
}

# The latest final version that is tagged in the history of HEAD. Release candidates do
# not count.
last_version() {
    git tag --merged HEAD | sed -n -E '/^[0-9]+(\.[0-9]+)+$/p' | sort -V | tail -n 1
}

# next_version LAST "" | major | minor
next_version() {
    local major minor patch
    IFS=. read -r major minor patch <<<"$1"
    case "$2" in
        "") echo "$major.$((minor + 1)).0" ;;
        major) echo "$((major + 1)).0.0" ;;
        minor) echo "$major.$minor.$((${patch:-0} + 1))" ;;
        *) die "Usage: just release (0.11.1 -> 0.12.0), just release-major (-> 1.0.0) or just release-minor (-> 0.11.2)" ;;
    esac
}

file_version() {
    sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$VERSION_FILE"
}

# The date of a version in the changelog, or UNRELEASED. Empty without a section.
changelog_date() {
    awk -v heading="### v$1 " '
        index($0, heading) == 1 {
            date = substr($0, length(heading) + 1)
            gsub(/[() \r]/, "", date)
            print date
            exit
        }' "$CHANGELOG"
}

# The changes of a version, without the heading.
version_notes() {
    awk -v heading="### v$1 " '
        /^### / { keep = index($0, heading) == 1; next }
        keep && (started || NF) { started = 1; print }' "$CHANGELOG"
}
