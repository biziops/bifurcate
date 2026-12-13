# Bifurcate collector

This chart runs one Linux amd64 collector with a durable SQLite outbox.
Use a cluster with a policy-enforcing CNI, a default StorageClass or existing RWO PVC,
and access to Docker Hub. Release charts embed the verified wheel module. For the private GHCR image set bundledCollector=false and provide
`imagePullSecrets[0].name` in the release namespace.

```sh
helm repo add bifurcate https://bifurc.org/charts
helm repo update bifurcate
helm upgrade --install bifurcate bifurcate/bifurcate \
  --namespace metering --create-namespace --wait
```

For a reproducible install pin the chart version with `--version` and, for private images, set
`--set-string image.digest=sha256:...` using the digest in the matching
release's `image.txt`. The digest overrides the image tag.

The default runs idle with no usage reporting. To enable collection, mount a
pre-existing Secret using `existingConfigSecret` with key `config.json`.
Choose the trusted Prometheus URL, actual query and tenant and resource label
names. For example, a local-only configuration could use:

```json
{
  "prometheus": {"baseURL":"http://prometheus.monitoring.svc:9090","timeoutSeconds":5},
  "tenantLabels": {"tenant":"tenant","resource":"resource"},
  "meters": {"usage":[{"name":"requests","domain":"http","query":"increase(requests_total[1m])","unit":"requests"}]}
}
```

A disabled sink creates no new pending entries for that channel. Existing
pending events stay in the outbox. For delivery, configure an HTTPS URL and set
`existingSinkSecret` to the name of a Secret with key `token`.
Use a credential scoped to the intended destinations. Increment `configRevision`
when changing mounted configuration to trigger a restart.
To send raw occupancy facts, set the following key in the private configuration.
Replace the destination and tenant with the authorized values.

```json
{
  "occupancySink": {
    "enabled": true,
    "url": "https://billing.example.org/v1/internal/bifurcate/occupancy-observations",
    "allowedTenants": ["example"],
    "batchSize": 100,
    "maxBatchesPerCycle": 100
  }
}
```

Only unpriced, unposted CPU and memory observations for explicitly allowed tenants
are eligible. Namespace requests, claim requests and workload usage are separate
views and must never be summed as independent charges. The endpoint must return
HTTP 201 with an `accepted` array containing exactly the submitted event IDs.
On an uncertain result the same IDs are retried. No automatic pricing or settlement
is requested. ResourceQuota snapshots continue through their own channel.

The PVC is retained when uninstalling. Reuse it via `persistence.existingClaim`.
Only one process may own the outbox at a time.

The private ClusterIP service exposes `/metrics/health` on port 9791 even during
degraded readiness. Restrict monitoring access via `scrape.namespace` and
`scrape.podLabels`. See [Prometheus, VictoriaMetrics and OpenTelemetry samples](https://github.com/biziops/bifurcate/tree/main/observability).
