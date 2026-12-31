#!/usr/bin/env bash

# Upgrade from the previous release to the package that was built, then to the final
# release of the same version, and remove it. build/previous has the previous release.

set -euo pipefail

NEW_RPM="$(ls -1t /app/build/rpm/RPMS/noarch/lshell-*.rpm | head -n1)"
WORKDIR="/tmp/lshell-upgrade"

fail() {
  echo "FAILED: $1" >&2
  exit 1
}

# build_rpm SOURCE [VERSION]: build a package and print its path.
build_rpm() {
  local topdir version
  version="${2:-$(awk '/^Version:/{print $2; exit}' "$1/rpm/lshell.spec")}"
  topdir="${WORKDIR}/${version}"
  mkdir -p "${topdir}"/{SOURCES,SPECS}
  tar -C "$1" --exclude=./build --exclude=./.git --transform "s,^\.,lshell-${version}," \
    -czf "${topdir}/SOURCES/lshell-${version}.tar.gz" .
  find "$1/rpm" -maxdepth 1 -type f -exec cp {} "${topdir}/SOURCES/" \;
  sed "s/^Version:.*/Version: ${version}/" "$1/rpm/lshell.spec" >"${topdir}/SPECS/lshell.spec"
  rpmbuild -bb --define "_topdir ${topdir}" "${topdir}/SPECS/lshell.spec" >&2
  ls "${topdir}"/RPMS/noarch/lshell-*.rpm
}

check_installed() {
  [ "$(rpm -q --qf '%{VERSION}' lshell)" = "$1" ] || fail "$1 is not installed"
  grep -qx /usr/bin/lshell /etc/shells || fail "lshell is not in /etc/shells"
  OUTPUT="$(printf 'echo upgrade-ok\n' | runuser -u nobody -- lshell --home_path=/tmp)"
  grep -q 'upgrade-ok$' <<<"${OUTPUT}" || fail "no session with $1"
}

# pyparsing: only to build the previous release.
dnf install -y rpm-build python3-devel python3-setuptools python3-wheel python3-pyparsing \
  util-linux
rm -rf "${WORKDIR}"
mkdir -p "${WORKDIR}"

echo "== previous release"
PREVIOUS_RPM="$(build_rpm /app/build/previous)"
dnf install -y "${PREVIOUS_RPM}"
# That package has its configuration in /usr/etc, where lshell does not read it.
cp /usr/etc/lshell.conf /etc/lshell.conf
echo "# edited by the administrator" | tee -a /etc/lshell.conf >>/usr/etc/lshell.conf
cp /etc/lshell.conf "${WORKDIR}/edited.conf"
check_installed "$(rpm -qp --qf '%{VERSION}' "${PREVIOUS_RPM}")"

echo "== upgrade"
dnf install -y "${NEW_RPM}"
NEW_VERSION="$(rpm -qp --qf '%{VERSION}' "${NEW_RPM}")"
check_installed "${NEW_VERSION}"
cmp /etc/lshell.conf "${WORKDIR}/edited.conf" || fail "the configuration changed"
cmp /usr/etc/lshell.conf.rpmsave "${WORKDIR}/edited.conf" || fail "the old file is lost"

FINAL_VERSION="${NEW_VERSION%%\~*}"
if [ "${FINAL_VERSION}" != "${NEW_VERSION}" ]; then
  echo "== release candidate to final release"
  dnf install -y "$(build_rpm /app "${FINAL_VERSION}")"
  check_installed "${FINAL_VERSION}"
  cmp /etc/lshell.conf "${WORKDIR}/edited.conf" || fail "the configuration changed"
fi

echo "== removal"
dnf remove -y lshell
! grep -q lshell /etc/shells || fail "lshell is still in /etc/shells"
[ ! -e /usr/bin/lshell ] || fail "/usr/bin/lshell is still there"
echo "Upgrade tests passed"
