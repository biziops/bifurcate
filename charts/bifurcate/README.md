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

Without a sink, collected events remain queued. Monitor storage usage.
When enabling a delivery sink, configure its HTTPS URL and, for private images, set
`existingSinkSecret` to the name of a Secret with key `token`.
Use a credential scoped to the intended destinations. Increment `configRevision`
when changing mounted configuration to trigger a restart.
The PVC is retained when uninstalling. Reuse it via `persistence.existingClaim`.
Only one process may own the outbox at a time.

The private ClusterIP service exposes `/metrics/health` on port 9791 even during
degraded readiness. Restrict monitoring access via `scrape.namespace` and
`scrape.podLabels`. See [Prometheus, VictoriaMetrics and OpenTelemetry samples](https://github.com/biziops/bifurcate/tree/main/observability).
