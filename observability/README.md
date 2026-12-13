# Collector health metrics

Use [prometheus.yml](prometheus.yml) with Prometheus or VictoriaMetrics vmagent.
Use [otelcol.yaml](otelcol.yaml) with OpenTelemetry Collector Contrib. Its Prometheus
receiver scrapes the same endpoint. The debug exporter confirms ingestion locally.
Configure your own OTLP exporter with transport authentication for onward delivery.

Both examples assume release `bifurcate` in namespace `metering` and a scraper Pod
with label `bifurcate-scraper: "true"` in namespace `monitoring`. Change the target
and chart values together. The network policy requires a policy-enforcing CNI.
Keep port 9791 private. The service has no TLS or caller authentication. For off-cluster
tools run the scraper inside the cluster and export over an authenticated connection.

| Gauge | Meaning |
| --- | --- |
| `bifurcate_collector_ready` | 1 while the collection loop reports ready, 0 while unavailable |
| `bifurcate_outbox_pending_events` | Pending events at the latest local queue scan |
| `bifurcate_occupancy_pending_events` | Pending usage rows, including historical rows awaiting review |
| `bifurcate_resource_quota_pending_events` | Pending physical resource quota observations |

Monitor scrape failure separately with `up{job="bifurcate"} == 0`.
Readiness in idle mode confirms a working loop and outbox only.
It gives no guarantee about accounting, upstream data or settled payments.

Since v0.4.2, `/metrics/health` returns fixed, unlabeled health gauges.
Set `BIFURCATE_HEALTH_ONLY=1` for standalone processes to disable the detailed
HTTP metrics and browser query endpoints. The chart enables this mode. Existing
`prometheus.writePath` configurations can still push detailed usage metrics
including tenant and resource labels. Leave this option unset unless the
destination is authorized for the full data set.
