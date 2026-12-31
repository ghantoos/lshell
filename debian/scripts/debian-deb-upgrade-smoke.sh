#!/usr/bin/env bash

# Upgrade from the previous release to the package that was built, then to the final
# release of the same version, and remove it. build/previous has the previous release.

set -euo pipefail

PREVIOUS_VERSION="0.11.4-1"
NEW_DEB="$(ls -1t /app/build/deb/lshell_*_all.deb | head -n1)"
WORKDIR="/tmp/lshell-upgrade"

fail() {
  echo "FAILED: $1" >&2
  exit 1
}

install_deb() {
  # Keep an edited configuration without a question, as unattended upgrades do.
  DEBIAN_FRONTEND=noninteractive apt-get install -y \
    -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold "$1"
}

check_installed() {
  [ "$(dpkg-query -W -f '${Version}' lshell)" = "$1" ] || fail "$1 is not installed"
  grep -qx /usr/bin/lshell /etc/shells || fail "lshell is not in /etc/shells"
  OUTPUT="$(printf 'echo upgrade-ok\n' | runuser -u nobody -- lshell --home_path=/tmp)"
  grep -q 'upgrade-ok$' <<<"${OUTPUT}" || fail "no session with $1"
}

apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y build-essential dpkg-dev fakeroot
DEBIAN_FRONTEND=noninteractive apt-get build-dep -y /app

rm -rf "${WORKDIR}"
mkdir -p "${WORKDIR}"
cp -a /app/build/previous "${WORKDIR}/source"
cd "${WORKDIR}/source"
cp CHANGELOG.md CHANGES
sed -E -i "1s/^lshell \\([^)]*\\) /lshell (${PREVIOUS_VERSION}) /" debian/changelog
DEB_BUILD_OPTIONS=nocheck dpkg-buildpackage -us -uc -b
cd /

echo "== previous release"
install_deb "${WORKDIR}/lshell_${PREVIOUS_VERSION}_all.deb"
check_installed "${PREVIOUS_VERSION}"
echo "# edited by the administrator" >>/etc/lshell.conf
cp /etc/lshell.conf "${WORKDIR}/edited.conf"

echo "== upgrade"
install_deb "${NEW_DEB}"
NEW_VERSION="$(dpkg-deb -f "${NEW_DEB}" Version)"
check_installed "${NEW_VERSION}"
cmp /etc/lshell.conf "${WORKDIR}/edited.conf" || fail "the configuration changed"

FINAL_VERSION="${NEW_VERSION/\~*-/-}"
if [ "${FINAL_VERSION}" != "${NEW_VERSION}" ]; then
  echo "== release candidate to final release"
  dpkg-deb -R "${NEW_DEB}" "${WORKDIR}/final"
  sed -i "s/^Version: .*/Version: ${FINAL_VERSION}/" "${WORKDIR}/final/DEBIAN/control"
  dpkg-deb --root-owner-group -b "${WORKDIR}/final" "${WORKDIR}/final.deb"
  install_deb "${WORKDIR}/final.deb"
  check_installed "${FINAL_VERSION}"
  cmp /etc/lshell.conf "${WORKDIR}/edited.conf" || fail "the configuration changed"
fi

echo "== removal"
DEBIAN_FRONTEND=noninteractive apt-get remove -y lshell
! grep -q lshell /etc/shells || fail "lshell is still in /etc/shells"
[ ! -e /usr/bin/lshell ] || fail "/usr/bin/lshell is still there"
cmp /etc/lshell.conf "${WORKDIR}/edited.conf" || fail "the configuration changed"
echo "Upgrade tests passed"
