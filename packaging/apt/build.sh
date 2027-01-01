#!/usr/bin/env bash
# Build a flat, signed repository from the already-tested, dependency-free wheel.
set -euo pipefail
set +x
version=${1:?version required}
wheel=${2:?wheel path required}
dest=${3:?output directory required}
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 2
: "${APT_SIGNING_KEY:?base64 signing key required}"
export -n APT_SIGNING_KEY
work=$(mktemp -d)
export GNUPGHOME="$work/gnupg"
trap 'gpgconf --kill gpg-agent || true; rm -rf "$work"' EXIT
install -d -m 0700 "$GNUPGHOME"
printf '%s' "$APT_SIGNING_KEY" | base64 -d | gpg --batch --quiet --import
unset APT_SIGNING_KEY
fingerprint=$(gpg --batch --with-colons --list-secret-keys | awk -F: '$1=="sec"{n++; primary=1} primary && $1=="fpr" {print $10; primary=0} END{if(n!=1)exit 1}')
[[ -n $fingerprint ]]
if [[ -f $dest/fingerprint.txt && $(cat "$dest/fingerprint.txt") != "$fingerprint" ]]; then
    echo 'Refusing silent APT signing key rotation' >&2
    exit 1
fi
root="$work/root"
repo="$work/repo"
mkdir -p "$root"/{DEBIAN,usr/bin,usr/lib/bifurcate} "$repo/pool"
python3 - "$version" "$wheel" "$root/usr/lib/bifurcate" <<'PY'
from email.parser import BytesParser
from pathlib import Path
import sys
import zipfile

version, source, dest = sys.argv[1:]
with zipfile.ZipFile(source) as wheel:
    meta = BytesParser().parsebytes(wheel.read(f'bifurcate_collector-{version}.dist-info/METADATA'))
    if meta['Name'] != 'bifurcate-collector' or meta['Version'] != version or meta['Requires-Dist']:
        sys.exit('Unexpected wheel name, version or dependencies')
    for name in ('collector', 'billing'):
        Path(dest, name + '.py').write_bytes(wheel.read(f'bifurcate_{name}.py'))
PY
for name in collector billing; do
    cat > "$root/usr/bin/bifurcate-$name" <<END
#!/bin/sh
exec /usr/bin/python3 -I /usr/lib/bifurcate/$name.py "\$@"
END
    chmod 0755 "$root/usr/bin/bifurcate-$name"
done
cat > "$root/DEBIAN/control" <<END
Package: bifurcate-collector
Version: $version
Architecture: all
Maintainer: biziops <biziops@users.noreply.github.com>
Homepage: https://bifurc.org/
Section: net
Priority: optional
Depends: python3 (>= 3.11)
Description: Bifurcate usage collector and billing service
 Collect Prometheus usage with a persistent SQLite outbox and bill it
 at your own prices.
END
deb="bifurcate-collector_${version}_all.deb"
dpkg-deb --root-owner-group --build "$root" "$repo/pool/$deb"
gpg --batch --export-options export-minimal --export "$fingerprint" > "$repo/bifurcate.gpg"
printf '%s\n' "$fingerprint" > "$repo/fingerprint.txt"
(
    cd "$repo"
    dpkg-scanpackages pool /dev/null > Packages
    gzip -n -9 -c Packages > Packages.gz
    apt-ftparchive -o APT::FTPArchive::Release::Origin=biziops -o APT::FTPArchive::Release::Label=Bifurcate release . > "$work/Release"
    mv "$work/Release" Release
    gpg --batch --local-user "$fingerprint" --digest-algo SHA256 --clearsign -o InRelease Release
    gpg --batch --local-user "$fingerprint" --digest-algo SHA256 --armor --detach-sign -o Release.gpg Release
    gpgv --keyring "$repo/bifurcate.gpg" InRelease
)
# Preserve older .debs so cached indexes continue to resolve during a Pages update.
mkdir -p "$dest"
cp -R "$repo/." "$dest/"
