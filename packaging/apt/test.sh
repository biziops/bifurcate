#!/usr/bin/env bash
# Exercise real APT verification and installation without mutating the runner.
set -euo pipefail
version=${1:?version required}
repo=$(realpath "${2:?output directory required}")
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 2
docker run --rm -i --mount "type=bind,source=$repo,target=/repo,readonly" ubuntu:24.04 bash -seu -- "$version" <<'END'
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq --error-on=any
apt-get install -qq -y --no-install-recommends python3
install -Dm644 /repo/bifurcate.gpg /etc/apt/keyrings/bifurcate.gpg
echo 'deb [signed-by=/etc/apt/keyrings/bifurcate.gpg] file:/repo/ ./' > /etc/apt/sources.list.d/bifurcate.list
opts=(-o Dir::Etc::sourcelist=/etc/apt/sources.list.d/bifurcate.list -o Dir::Etc::sourceparts=-)
apt-get "${opts[@]}" update --error-on=any
apt-get "${opts[@]}" install -y "bifurcate-collector=$1"
test "$(dpkg-query -W -f='${Version}' bifurcate-collector)" = "$1"
bifurcate-collector --help
bifurcate-billing --help
END
