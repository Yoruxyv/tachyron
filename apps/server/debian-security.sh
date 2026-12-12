#!/bin/sh
# Copyright (c) 2026 Hans Valerie
set -eu

# Keep Apt signature verification against the Debian archive keyring. Only
# this immutable snapshot opts out of the normal signed-metadata expiry.
sources=$(mktemp)
trap 'rm -f "$sources"' EXIT
printf '%s\n' 'deb [signed-by=/usr/share/keyrings/debian-archive-keyring.pgp check-valid-until=no] https://snapshot.debian.org/archive/debian-security/20261209T000000Z/ trixie-security main' > "$sources"

apt_security() {
    apt-get -o "Dir::Etc::sourcelist=$sources" -o 'Dir::Etc::sourceparts=-' "$@"
}

set -- \
    libc-bin=2.41-12+deb13u6 \
    libc6=2.41-12+deb13u6 \
    libssl3t64=3.5.10-1~deb13u1 \
    libzstd1=1.5.7+dfsg-1+deb13u1 \
    openssl=3.5.10-1~deb13u1 \
    openssl-provider-legacy=3.5.10-1~deb13u1

export DEBIAN_FRONTEND=noninteractive
apt_security update
apt_security install -y --no-install-recommends --only-upgrade "$@"
for pin do
    test "$(dpkg-query -W -f='${Version}' "${pin%=*}")" = "${pin#*=}"
done
