# Bifurcate

[Product](https://bifurc.org/) · [简体中文](https://bifurc.org/zh/) · [Releases](https://github.com/biziops/bifurcate/releases)

Prometheus usage collector with an SQLite outbox. Bifurcate builds a Python wheel and a Linux amd64 image from that wheel. Verify the release artifact before installation.

    gh release download v0.6.0 -R biziops/bifurcate -p '*.whl'
    gh attestation verify bifurcate_collector-0.6.0-py3-none-any.whl -R biziops/bifurcate
    uv tool install ./bifurcate_collector-0.6.0-py3-none-any.whl
    bifurcate-collector --help

Provide a private JSON configuration and writable persistent outbox. Restrict the metrics listener on port 9791 to trusted monitoring clients. Identity and payment run separately.

`bifurcate-billing` receives the collector's events and bills them at the prices
in a JSON file such as [examples/prices.json](examples/prices.json). It is part of
the package from version 0.7.0 and never receives payments. See
[Make your first bill](https://bifurc.org/install/#billing).

Origin: [biziops/identity-gitops](https://github.com/biziops/identity-gitops/tree/9011e58/tools/metering).

The website in `docs/` is built from `site/`. Edit there, then run
`python3 site/build.py`.

[Provider authorization and measurement](formal/README.md) covers the optional
Python interface for services using existing Bifurcate subscriptions.

[Provider protocol](docs/protocol/v0.md): sign in at [bifurc.org/app](https://bifurc.org/app/)
with any OpenID Connect provider that follows it, and the usage event format.

[API reference](https://bifurc.org/docs/api/): the HTTP interfaces as OpenAPI 3.1,
kept in `site/openapi.json`.

### Optional Ledger runtime observations

The default configuration does not start a Ledger worker. Enable this only
for reviewed buyers whose Ledger access, prepaid billing, suspension and
recovery are already operational. The buyer list does not provision access.
A sample configuration using fictitious identifiers follows.

```json
{
  "ledgerRuntime": {
    "enabled": true,
    "buyers": [{
      "tenant": "buyer",
      "namespace": "buyer-work",
      "name": "ledger",
      "uid": "10000000-0000-4000-8000-000000000001"
    }]
  }
}
```

Verify each namespace and instance UID against the buyer before rollout.
Use one collector replica with persistent writable state and restart on
configuration changes. A replacement instance requires a new reviewed UID.
Removing an entry stops its worker and leaves its pending database on disk.
Reconcile pending deliveries before removing a buyer.

Only the platform collector deployment supports this mode. The standalone
chart grants no cluster access. The platform deployment needs all of the
following.

* Project separate files under `/var/run/secrets/re8ch-usage/`. The Kubernetes
  API uses `ca.crt` and an API-audience `kube-token`. The payment service uses
  `token` with audience `re8ch-usage` for the existing collector identity.
* Grant only namespaced `get` and `watch` on `tenancy.re8ch.com`
  `tenantserviceinstances` restricted by `resourceNames` to the selected
  instances. The watch includes the exact name selector.
* Permit the Kubernetes API and the private payment registry in the
  deployment's trusted network. The registry receives the unpriced event in
  its existing usage envelope. The collector never follows a redirect or
  uses a configurable destination for these credentials.

Time is counted between consecutive verified Ready heartbeats from the
provider controller. It currently refreshes the Ready condition every
reconcile. A changed generation, stale observation, missed watch history,
failed read, restart or gap over 45 seconds breaks continuity. The first
heartbeat establishes a baseline. Unobserved time is never backfilled.
Each UID has a separate SQLite outbox and durable high-water mark.
The registry must return HTTP 202 and the matching event ID before
acknowledgment. Usage delivery and cluster reads run independently of
occupancy and resource quota collection.
