# Bifurcate

[Product](https://bifurc.org/) · [简体中文](https://bifurc.org/zh/) · [Releases](https://github.com/biziops/bifurcate/releases)

Prometheus usage collector with an SQLite outbox. Bifurcate builds a Python wheel and a Linux amd64 image from that wheel. Verify the release artifact before installation.

    gh release download v0.4.4 -R biziops/bifurcate -p '*.whl'
    gh attestation verify bifurcate_collector-0.4.4-py3-none-any.whl -R biziops/bifurcate
    uv tool install ./bifurcate_collector-0.4.4-py3-none-any.whl
    bifurcate-collector --help

Provide a private JSON configuration and writable persistent outbox. Restrict the metrics listener on port 9791 to trusted monitoring clients. Billing and identity run separately.

Origin: [biziops/identity-gitops](https://github.com/biziops/identity-gitops/tree/9011e58/tools/metering).

[Provider authorization and measurement](formal/README.md) covers the optional
Python interface for services using existing Bifurcate subscriptions.
