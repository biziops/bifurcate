#!/usr/bin/env bash
set -euo pipefail
channel=$1
v=$2
old=$3
[[ $v =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && $old =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
project=$PWD
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
original_kubeconfig=${KUBECONFIG:-$HOME/.kube/config}
export HOME="$tmp" DOCKER_CONFIG="$tmp/docker" GIT_TERMINAL_PROMPT=0
cd "$tmp"
get(){ curl -qfsSL --retry 3 --max-time 90 "$1" -o "$2"; }
release=https://github.com/biziops/bifurcate/releases/download
case "$channel" in
  source)
    get "https://github.com/biziops/bifurcate/archive/refs/tags/v$v.tar.gz" source.tgz
    tar xzf source.tgz
    test -s "bifurcate-$v/bifurcate_collector.py"
    ;;
  wheel)
    python3 -m venv app
    install_version(){
      file="bifurcate_collector-$1-py3-none-any.whl"
      get "$release/v$1/$file" "$file"
      get "$release/v$1/SHA256SUMS" sums
      grep -F "$file" sums | sha256sum -c -
      app/bin/pip install --no-index --no-cache-dir "$file"
      app/bin/bifurcate-collector --help | grep -q -- --outbox
      app/bin/python -c "from importlib.metadata import version;assert version('bifurcate-collector')=='$1'"
    }
    install_version "$old"
    install_version "$v"
    install_version "$old"
    ;;
  apt)
    get https://bifurc.org/apt/bifurcate.gpg key.gpg
    test "$(gpg --show-keys --with-colons key.gpg | awk -F: '/^fpr:/{print $10;exit}')" = 8ADB98E8744324FA89EBB29F49A2BAE6CFA9F9DD
    sudo install -m644 key.gpg /etc/apt/keyrings/bifurcate.gpg
    echo 'deb [signed-by=/etc/apt/keyrings/bifurcate.gpg] https://bifurc.org/apt/ ./' | sudo tee /etc/apt/sources.list.d/bifurcate.list
    sudo apt-get update -o Dir::Etc::sourcelist=sources.list.d/bifurcate.list -o Dir::Etc::sourceparts=- -o APT::Update::Error-Mode=any
    sudo apt-get install -y "bifurcate-collector=$v"
    bifurcate-collector --help | grep -q -- --outbox
    ;;
  helm)
    helm repo add bifurcate https://bifurc.org/charts
    helm repo update bifurcate
    for version in "$old" "$v"; do
      helm pull bifurcate/bifurcate --version "$version"
      helm template meter "./bifurcate-$version.tgz" > rendered
      image=$(awk '$1=="image:" {gsub(/"/,"",$2);print $2;exit}' rendered)
      docker pull "$image"
    done
    export KUBECONFIG="$original_kubeconfig"
    helm upgrade --install meter "./bifurcate-$old.tgz" --wait --timeout 3m
    helm upgrade meter "./bifurcate-$v.tgz" --wait --timeout 3m
    helm rollback meter 1 --wait --timeout 3m
    helm history meter
    uid=$(kubectl get pod -l app.kubernetes.io/instance=meter -o jsonpath='{.items[0].metadata.uid}')
    test -n "$uid"
    cp "$project/bifurcate_collector.py" "$project/charts/bifurcate/collector.py"
    if helm upgrade meter "$project/charts/bifurcate" --set pythonImage=registry.invalid/test:missing --wait --timeout 150s; then exit 1; fi
    kubectl get job meter-download
    test "$(kubectl get pod -l app.kubernetes.io/instance=meter -o jsonpath='{.items[0].metadata.uid}')" = "$uid"
    kubectl rollout status deploy/meter --timeout=30s
    ;;
  image)
    get "$release/v$v/image.txt" image
    ref=$(cat image)
    [[ $ref =~ ^ghcr.io/biziops/bifurcate@sha256:[0-9a-f]{64}$ ]]
    docker pull "$ref"
    docker run --rm --network none "$ref" --help | grep -q -- --outbox
    ;;
  brew)
    brew tap biziops/bifurcate https://github.com/biziops/bifurcate.git
    brew install biziops/bifurcate/bifurcate-collector
    brew test biziops/bifurcate/bifurcate-collector
    brew list --versions bifurcate-collector | grep -F " $v"
    ;;
  *) exit 2 ;;
esac
