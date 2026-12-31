set shell := ["bash", "-cu"]

compose := env_var_or_default("COMPOSE", "docker compose")
e2e_compose := "docker compose -f docker-compose.e2e.yml"

[private]
default:
    @just --list

# Runs before every Docker recipe. When Docker isn't running it opens Docker Desktop (macOS) and
# waits for it; when that isn't possible it stops with a hint, not a daemon error.
[no-exit-message]
[private]
require-docker:
    #!/usr/bin/env bash
    DOCKER_START_TIMEOUT_SECONDS=90
    fail() {
        printf '%s\n' "🐳 $1" >&2
        exit 1
    }
    # A custom COMPOSE (e.g. podman) doesn't need the Docker daemon.
    [[ "{{compose}}" == docker* ]] || exit 0
    command -v docker >/dev/null 2>&1 || fail "Docker isn't installed: https://docs.docker.com/get-docker/"
    docker info >/dev/null 2>&1 && exit 0
    command -v open >/dev/null 2>&1 && open -a Docker >/dev/null 2>&1 \
        || fail "Docker isn't running. Start it, then run this again."
    printf '🐳 Starting Docker Desktop' >&2
    for ((waited = 0; waited < DOCKER_START_TIMEOUT_SECONDS; waited += 2)); do
        if docker info >/dev/null 2>&1; then
            printf ' ready.\n' >&2
            exit 0
        fi
        printf '.' >&2
        sleep 2
    done
    printf '\n' >&2
    fail "Docker Desktop didn't start within ${DOCKER_START_TIMEOUT_SECONDS}s. Check it, then run this again."

# Run a compose service with build + cleanup, e.g. `just run ubuntu_tests`
[private]
run service: require-docker
    {{compose}} run --build --rm {{service}}

# Start a compose service with build, e.g. `just up ubuntu-pypi`
[private]
up service: require-docker
    {{compose}} up --build {{service}}

# Build one or more services, e.g. `just build ubuntu_tests ubuntu`
[private]
build +services: require-docker
    {{compose}} build {{services}}

# Aggressive Docker cleanup (images, containers, networks, build cache, volumes)
docker-prune: require-docker
    docker system prune -af --volumes

# Targeted cleanup for lshell compose stacks only
docker-clean-lshell: require-docker
    {{compose}} down --rmi local --volumes --remove-orphans
    {{e2e_compose}} down --rmi local --volumes --remove-orphans

# List available interactive sample configurations
sample-list:
    @ls -1 test/samples/*.conf | xargs -n1 basename
    @echo
    @echo "Run one with:"
    @echo "  just sample-ubuntu 01_baseline_allowlist.conf"
    @echo "  just sample-ubuntu sample=01_baseline_allowlist.conf"

# Run lshell interactively with one sample config on a chosen distro.
# Example: just sample-lshell debian 04_sudo_and_aliases.conf
[private]
sample-lshell distro sample='01_baseline_allowlist.conf': require-docker
    COMPOSE="{{compose}}" ./scripts/compose-sample-lshell.sh "{{distro}}" "{{sample}}"

# User-friendly distro shortcuts:
sample-debian sample='01_baseline_allowlist.conf':
    just sample-lshell debian {{sample}}

sample-ubuntu sample='01_baseline_allowlist.conf':
    just sample-lshell ubuntu {{sample}}

sample-fedora sample='01_baseline_allowlist.conf':
    just sample-lshell fedora {{sample}}

# Open a distro container as root with package-style suggested checks.
[private]
distro-login-shell distro pkg_cmd cfg='/app/etc/lshell.conf': require-docker
    COMPOSE="{{compose}}" ./scripts/compose-distro-login-shell.sh "{{distro}}" "{{pkg_cmd}}" "{{cfg}}"

# Debian
run-debian:
    just run debian

run-debian-root:
    just distro-login-shell debian "dpkg -s lshell"

test-debian:
    just run debian_tests

test-debian-pypi:
    just run debian-pypi

test-debian-pypi-pre:
    just run debian-pypi-pre

# Build a Debian package from the current workspace using Debian tooling
[private]
pkg-deb-build-debian: require-docker
    {{compose}} run --build --rm --user root --entrypoint bash debian /app/debian/scripts/debian-deb-build.sh

# Install latest built Debian package and verify CLI smoke checks
[private]
pkg-deb-install-debian: require-docker
    {{compose}} run --build --rm --user root --entrypoint bash debian /app/debian/scripts/debian-deb-install-smoke.sh

# Extract the previous release, which the upgrade tests start from
[private]
pkg-previous-release:
    rm -rf build/previous
    mkdir -p build/previous
    git archive 0.11.4 | tar -x -C build/previous

# Upgrade from the previous release to the built Debian package, then remove it
[private]
pkg-deb-upgrade-debian: require-docker
    {{compose}} run --build --rm --user root --entrypoint bash debian /app/debian/scripts/debian-deb-upgrade-smoke.sh

# Run against installed Debian package in two modes:
# - mode=tests (default): run full /app/test suite as testuser
# - mode=login: open root shell with testuser configured as /usr/bin/lshell
[private]
pkg-deb-run-debian-mode mode='tests': require-docker
    {{compose}} run --rm --user root -e MODE={{mode}} --entrypoint bash debian /app/debian/scripts/debian-deb-run.sh

[private]
pkg-deb-ensure-built:
    ./scripts/pkg-ensure-built.sh build/deb/.source-state.sha256 'build/deb/lshell_*_all.deb' pkg-deb-build 'Debian package'

# Build Debian package artifacts from current workspace
pkg-deb-build:
    just pkg-deb-build-debian
    ./scripts/pkg-write-source-stamp.sh build/deb/.source-state.sha256

# Build if needed, then run installed-package test suite
pkg-deb-test:
    just pkg-deb-ensure-built
    just pkg-deb-run-debian-mode tests

# Build if needed, then test upgrades from the previous release and the removal
pkg-deb-upgrade-test:
    just pkg-deb-ensure-built
    just pkg-previous-release
    just pkg-deb-upgrade-debian

# Build if needed, then open interactive login flow
pkg-deb-run:
    just pkg-deb-ensure-built
    just pkg-deb-run-debian-mode login

# Ubuntu
run-ubuntu:
    just run ubuntu

run-ubuntu-root:
    just distro-login-shell ubuntu "dpkg -s lshell"

test-ubuntu:
    just run ubuntu_tests

test-ubuntu-pypi:
    just run ubuntu-pypi

test-ubuntu-pypi-pre:
    just run ubuntu-pypi-pre

# Fedora
run-fedora:
    just run fedora

run-fedora-root:
    just distro-login-shell fedora "rpm -qi lshell"

test-fedora:
    just run fedora_tests

# Build an RPM from the current workspace using Fedora tooling
[private]
pkg-rpm-build-fedora: require-docker
    {{compose}} run --build --rm --user root --entrypoint bash fedora /app/rpm/scripts/fedora-rpm-build.sh

# Install latest built RPM in Fedora container and verify CLI smoke checks
[private]
pkg-rpm-install-fedora: require-docker
    {{compose}} run --build --rm --user root --entrypoint bash fedora /app/rpm/scripts/fedora-rpm-install-smoke.sh

# Upgrade from the previous release to the built RPM, then remove it
[private]
pkg-rpm-upgrade-fedora: require-docker
    {{compose}} run --build --rm --user root --entrypoint bash fedora /app/rpm/scripts/fedora-rpm-upgrade-smoke.sh

# Run against installed RPM in two modes:
# - mode=tests (default): run full /app/test suite as testuser
# - mode=login: open root shell with testuser configured as /usr/bin/lshell
[private]
pkg-rpm-run-fedora-mode mode='tests': require-docker
    {{compose}} run --rm --user root -e MODE={{mode}} --entrypoint bash fedora /app/rpm/scripts/fedora-rpm-run.sh

[private]
pkg-rpm-ensure-built:
    ./scripts/pkg-ensure-built.sh build/rpm/.source-state.sha256 'build/rpm/RPMS/noarch/lshell-*.rpm' pkg-rpm-build 'RPM package'

# Build RPM package artifacts from current workspace
pkg-rpm-build:
    just pkg-rpm-build-fedora
    ./scripts/pkg-write-source-stamp.sh build/rpm/.source-state.sha256

# Build if needed, then run installed-package test suite
pkg-rpm-test:
    just pkg-rpm-ensure-built
    just pkg-rpm-run-fedora-mode tests

# Build if needed, then test upgrades from the previous release and the removal
pkg-rpm-upgrade-test:
    just pkg-rpm-ensure-built
    just pkg-previous-release
    just pkg-rpm-upgrade-fedora

# Build if needed, then open interactive login flow
pkg-rpm-run:
    just pkg-rpm-ensure-built
    just pkg-rpm-run-fedora-mode login

test-fedora-pypi:
    just run fedora-pypi

test-fedora-pypi-pre:
    just run fedora-pypi-pre

# Real SSH end-to-end tests with Docker + Ansible only
test-ssh-e2e: require-docker
    ./scripts/test-ssh-e2e.sh "{{e2e_compose}}"

# Same, with the long tests, on several systems, e.g. `just test-ssh-e2e-long debian:12`
test-ssh-e2e-long +systems='ubuntu:24.04 ubuntu:22.04 debian:12 debian:13': require-docker
    for system in {{systems}}; do E2E_LONG=1 E2E_BASE=$system ./scripts/test-ssh-e2e.sh "{{e2e_compose}}" || exit 1; done

# Update config coverage manifest (supported keys + test fingerprint)
test-manifest-update:
    python3 scripts/update_config_coverage_manifest.py --write

# Verify config coverage manifest freshness
test-manifest-check:
    python3 scripts/update_config_coverage_manifest.py --check

# Lint Python sources
test-lint-flake8:
    pylint lshell test
    flake8 lshell test

# Run Atheris fuzzing in Debian Docker container (host deps not required)
test-fuzz-security-parser runs='20000': require-docker
    {{compose}} run --build --rm --entrypoint bash debian -lc "CLANG_BIN=clang python3 -m pip install --user --break-system-packages -r /app/requirements-fuzz.txt && PYTHONPATH=/app python3 /app/fuzz/fuzz_parser_policy.py -runs={{runs}}"

# Full local validation in one command
test-all: require-docker
    just test-lint-flake8
    ./scripts/test-all.sh "{{compose}}"
    just test-fuzz-security-parser
    just test-ssh-e2e

# Release the next version (0.11.1 -> 0.12.0), from main, with its section of CHANGELOG.md
release:
    ./scripts/release/release.sh

# Same, for a fix release (0.11.1 -> 0.11.2)
release-minor:
    ./scripts/release/release.sh minor

# Same, for a major release (0.11.1 -> 1.0.0)
release-major:
    ./scripts/release/release.sh major
