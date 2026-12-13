# Bifurcate

[Product](https://bifurc.org/) · [简体中文](https://bifurc.org/zh/) · [Releases](https://github.com/biziops/bifurcate/releases)

Prometheus usage collector with an SQLite outbox. Bifurcate builds a Python wheel and a Linux amd64 image from that wheel. Verify the release artifact before installation.

    set -e
    base=https://github.com/biziops/bifurcate/releases/download/v0.4.4
    file=bifurcate_collector-0.4.4-py3-none-any.whl
    curl -fsSL "$base/$file" -o "$file"
    curl -fsSL "$base/SHA256SUMS" -o SHA256SUMS
    grep -F "$file" SHA256SUMS | shasum -a 256 -c -
    python3 -m venv .venv
    .venv/bin/python -m pip install --no-index --no-cache-dir "$file"
    .venv/bin/bifurcate-collector --help

Provide a private JSON configuration and writable persistent outbox. Restrict the metrics listener on port 9791 to trusted monitoring clients. Billing and identity run separately.

Origin: [biziops/identity-gitops](https://github.com/biziops/identity-gitops/tree/9011e58/tools/metering).
