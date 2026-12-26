#!/usr/bin/env python3
"""Prometheus-backed Occupancy and Bifurcation usage collector."""

from __future__ import annotations

import hashlib
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from decimal import Decimal, InvalidOperation, localcontext
from datetime import datetime, timezone
import json
import math
import os
import re
import sqlite3
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

CONFIG_PATH = Path(os.getenv("BIRFUCATE_CONFIG", "/etc/birfucate/config.json"))
OUTBOX_PATH = Path(os.getenv("BIRFUCATE_OUTBOX", "/var/lib/birfucate/outbox.db"))
USAGE_TOKEN_PATH = Path(os.getenv("BIRFUCATE_USAGE_TOKEN_PATH", "/var/run/secrets/re8ch-usage/token"))
LOCK = threading.Lock()
METRICS: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
READY = False
LAST_SUCCESS = 0.0
BROWSER_METRICS = frozenset({
    "birfucate_occupancy_current",
    "birfucate_occupancy_units_total",
    "birfucate_usage_total",
    "birfucate_bifurcation_occurrences_total",
    "birfucate_bifurcation_intensity",
    "birfucate_bifurcation_fanout",
    "birfucate_bifurcation_score_total",
    "birfucate_metered_cost_total",
    "birfucate_tenant_cost_total",
    "birfucate_unallocated_cost_total",
    "birfucate_tenant_resource_count",
})


def load_config() -> dict[str, Any]:
    return json.loads(CONFIG_PATH.read_text())


def prometheus_query(base_url: str, query: str, timeout: int) -> list[dict[str, Any]]:
    url = base_url.rstrip("/") + "/api/v1/query?" + urllib.parse.urlencode({"query": query})
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.load(response)
    if payload.get("status") != "success":
        raise RuntimeError("Prometheus query failed")
    return payload.get("data", {}).get("result", [])


def browser_query(config: dict[str, Any], metric: str) -> dict[str, Any]:
    browser = config.get("browserAPI") or {}
    if not browser.get("enabled"):
        raise PermissionError("browser_api_disabled")
    if metric not in BROWSER_METRICS:
        raise ValueError("metric_not_allowed")
    lookback = max(60, min(3600, int(browser.get("lookbackSeconds", 600))))
    prom = config["prometheus"]
    result = prometheus_query(
        prom["baseURL"], f"last_over_time({metric}[{lookback}s])", int(prom["timeoutSeconds"])
    )
    return {"status": "success", "data": {"resultType": "vector", "result": result}}


def vector(items: list[dict[str, Any]], tenant_label: str, resource_label: str) -> dict[tuple[str, str], float]:
    result: dict[tuple[str, str], float] = {}
    for item in items:
        labels = item.get("metric") or {}
        tenant, resource = str(labels.get(tenant_label) or ""), str(labels.get(resource_label) or "")
        if not tenant or not resource:
            continue
        try:
            value = float((item.get("value") or [0, 0])[1])
        except (TypeError, ValueError, IndexError):
            continue
        if math.isfinite(value) and value >= 0:
            result[(tenant, resource)] = value
    return result


def labeled_vector(items: list[dict[str, Any]], labels: list[str]) -> dict[tuple[str, ...], float]:
    """Return finite non-negative samples keyed by required Prometheus labels."""
    result: dict[tuple[str, ...], float] = {}
    for item in items:
        metric = item.get("metric") or {}
        key = tuple(str(metric.get(label) or "") for label in labels)
        if any(not value for value in key):
            continue
        try:
            value = float((item.get("value") or [0, 0])[1])
        except (TypeError, ValueError, IndexError):
            continue
        if math.isfinite(value) and value >= 0:
            result[key] = value
    return result


def set_metric(name: str, labels: dict[str, str], value: float) -> None:
    key = (name, tuple(sorted((str(k), str(v)) for k, v in labels.items())))
    with LOCK:
        METRICS[key] = float(value)


def add_metric(name: str, labels: dict[str, str], value: float) -> None:
    key = (name, tuple(sorted((str(k), str(v)) for k, v in labels.items())))
    with LOCK:
        METRICS[key] = METRICS.get(key, 0.0) + float(value)


def event_id(parts: list[Any]) -> str:
    raw = json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()
    return "ue_" + hashlib.sha256(raw).hexdigest()[:32]


OCCUPANCY_UNITS = {
    f"occupancy.tenant-{scope}-{resource}-{stat}": unit
    for scope, stat in (("namespace", "request"), ("claim", "request"), ("workload", "used"))
    for resource, unit in (("cpu", "core-second"), ("memory", "GiB-second"))
}


def occupancy_allowed(event: dict[str, Any], sink: dict[str, Any]) -> bool:
    allowed = sink.get("allowedTenants")
    quantity = event.get("quantity")
    return (
        sink.get("enabled") is True and bool(sink.get("url"))
        and isinstance(allowed, list) and event.get("tenantRef") in allowed
        and event.get("serviceClass") == "compute.workload.v1"
        and event.get("meter") in OCCUPANCY_UNITS
        and event.get("unit") == OCCUPANCY_UNITS[event["meter"]]
        and type(quantity) in (int, float) and math.isfinite(quantity) and quantity >= 0
        and event.get("pricingApplied") is False and event.get("accountingPosted") is False
        and not any(key in event for key in ("cost", "currency", "costAllocated"))
    )


class Outbox:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS events(event_id TEXT PRIMARY KEY,event_json TEXT NOT NULL,created_at INTEGER NOT NULL,delivered_at INTEGER,kind TEXT NOT NULL DEFAULT 'usage')")
            if "kind" not in {row[1] for row in db.execute("PRAGMA table_info(events)")}:
                db.execute("ALTER TABLE events ADD COLUMN kind TEXT NOT NULL DEFAULT 'usage'")
                for key,raw in db.execute("SELECT event_id,event_json FROM events"):
                    if json.loads(raw).get("kind")=="resource-quota-observation":
                        db.execute("UPDATE events SET kind=? WHERE event_id=?",("resource-quota-observation",key))
            db.execute("CREATE INDEX IF NOT EXISTS events_delivery_kind ON events(kind,delivered_at,created_at)")

    def connect(self):
        return sqlite3.connect(self.path)

    def put(self, event: dict[str, Any]) -> None:
        with self.connect() as db:
            existing = db.execute("SELECT event_json FROM events WHERE event_id=?", (event["eventId"],)).fetchone()
            if existing and json.loads(existing[0]) != event:
                raise ValueError("usage event idempotency conflict")
            db.execute("INSERT OR IGNORE INTO events(event_id,event_json,created_at,delivered_at,kind) VALUES(?,?,?,NULL,?)", (event["eventId"], json.dumps(event, sort_keys=True), int(time.time()),event.get("kind","usage")))

    def pending(self, limit: int = 100, kind: str | None = None) -> list[tuple[str, dict[str, Any]]]:
        with self.connect() as db:
            rows = db.execute("SELECT event_id,event_json FROM events WHERE delivered_at IS NULL AND (? IS NULL OR kind=?) ORDER BY created_at,event_id LIMIT ?", (kind,kind,limit)).fetchall()
        return [(row[0], json.loads(row[1])) for row in rows]

    def restart_start(self, now: int, interval: int) -> int:
        # Both pending and acknowledged records establish a watermark. A long
        # outage is not evidence of continuous consumption.
        with self.connect() as db:
            latest, = db.execute(
                "SELECT max(json_extract(event_json,'$.periodEnd')) FROM events "
                "WHERE kind='usage' AND json_extract(event_json,'$.meter') LIKE 'occupancy.%'"
            ).fetchone()
        if latest is None:
            return now - interval
        previous = int(datetime.fromisoformat(latest.replace("Z", "+00:00")).timestamp())
        return max(previous, now - interval)

    def occupancy_rows(self, sink: dict[str, Any], limit: int) -> list[dict[str, Any]]:
        # Previously queued records keep their original IDs. Never acknowledge a
        # different tenant's events, or let them hide eligible rows behind them.
        batch = []
        with self.connect() as db:
            for key, raw in db.execute(
                "SELECT event_id,event_json FROM events WHERE delivered_at IS NULL "
                "AND kind='usage' ORDER BY created_at,event_id"
            ):
                event = json.loads(raw)
                if key == event.get("eventId") and occupancy_allowed(event, sink):
                    batch.append(event)
                    if len(batch) == limit:
                        break
        return batch

    def acknowledge_occupancy(self, ids: list[str]) -> None:
        with self.connect() as db:
            changed = db.execute(
                "UPDATE events SET delivered_at=? WHERE delivered_at IS NULL AND kind='usage' "
                f"AND event_id IN ({','.join('?' for _ in ids)})",
                (int(time.time()), *ids),
            ).rowcount
            if changed != len(ids):
                raise RuntimeError("occupancy batch changed before acknowledgement")

    def delivered(self, event_id_value: str) -> None:
        with self.connect() as db:
            db.execute("UPDATE events SET delivered_at=? WHERE event_id=?", (int(time.time()), event_id_value))

    def prune(self, retention_days: int) -> None:
        cutoff = int(time.time()) - retention_days * 86400
        with self.connect() as db:
            db.execute("DELETE FROM events WHERE delivered_at IS NOT NULL AND delivered_at < ?", (cutoff,))


def price(config: dict[str, Any], meter: dict[str, Any], quantity: float) -> tuple[float, bool, str]:
    pricing = config.get("pricing") or {}
    rate = meter.get("pricePerBillingUnit")
    unit_size = float(meter.get("billingUnitSize", 1))
    applied = bool(pricing.get("enabled")) and rate is not None and unit_size > 0
    return (quantity / unit_size * float(rate) if applied else 0.0, applied, str(pricing.get("currency", "CNY")))


def usage_event(tenant: str, resource: str, domain: str, meter: str, quantity: float, unit: str, start: int, end: int, dimensions: dict[str, Any], cost: float = 0, priced: bool = False, currency: str = "CNY", service_class: str | None = None) -> dict[str, Any]:
    stable = [tenant, resource, domain, meter, start, end]
    iso = lambda value: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(value))
    event = {
        "eventId": event_id(stable), "tenantRef": tenant, "resourceRef": resource,
        "serviceClass": service_class or {"compute": "compute.workload.v1", "ceph": "storage.volume.v1", "pigsty": "database.postgresql.shared.v1", "networks": "network.tenant.v1"}[domain],
        "meter": meter, "quantity": quantity, "unit": unit, "periodStart": iso(start), "periodEnd": iso(end),
        "regionRef": "meter-source", "sourceOperationId": "birfucate:" + event_id(stable)[3:], "observedAt": iso(end),
        "schemaVersion": "usage.re8ch.com/v1", "dimensions": dimensions,
        "pricingApplied": priced, "accountingPosted": False,
    }
    if priced:
        event.update({"cost": cost, "currency": currency})
    return event


def collect_node_cost_allocation(
    config: dict[str, Any], start: int, end: int, queue: Any,
    tenant_resources: set[tuple[str, str, str]], tenant_costs: dict[tuple[str, str], float],
) -> None:
    """Allocate contracted node cost from observed CPU/RAM capacity shares."""
    allocation = config.get("nodeCostAllocation") or {}
    if not allocation.get("enabled"):
        return
    prom = config["prometheus"]
    query_base_url = prom.get("queryBaseURL") or prom["baseURL"]
    timeout = int(prom["timeoutSeconds"])
    node_label = str(allocation.get("nodeLabel", "node"))
    tenant_label = str(allocation.get("tenantLabel", "tenant"))
    currency_label = str(allocation.get("currencyLabel", "currency"))
    interval = max(1, end - start)
    costs = labeled_vector(
        prometheus_query(query_base_url, allocation["hourlyCostQuery"], timeout),
        [node_label, currency_label],
    )
    weights = labeled_vector(
        prometheus_query(query_base_url, allocation["weightQuery"], timeout),
        [node_label, "resource"],
    )
    for resource in allocation.get("resources", []):
        resource_name = str(resource["name"])
        capacities = labeled_vector(
            prometheus_query(query_base_url, resource["capacityQuery"], timeout), [node_label]
        )
        usages = labeled_vector(
            prometheus_query(query_base_url, resource["usageQuery"], timeout), [node_label, tenant_label]
        )
        for (node, currency), hourly_cost in costs.items():
            capacity = capacities.get((node,), 0.0)
            weight = weights.get((node, resource_name), 0.0)
            if hourly_cost <= 0 or capacity <= 0 or weight <= 0:
                continue
            node_usages = {tenant: value for (usage_node, tenant), value in usages.items() if usage_node == node}
            total_usage = sum(node_usages.values())
            # Capacity is the normal denominator. If telemetry briefly exceeds
            # allocatable capacity, normalize by observed total to ensure the
            # cost pool is never over-allocated.
            denominator = max(capacity, total_usage)
            pool_cost = hourly_cost * interval / 3600.0 * weight
            allocated_cost = 0.0
            for tenant, usage in node_usages.items():
                cost = pool_cost * usage / denominator
                allocated_cost += cost
                labels = {
                    "tenant": tenant, "resource_ref": node, "domain": "compute",
                    "resource_type": f"node-{resource_name}-cost", "purpose": "actual-node-cost",
                    "meter": f"node-{resource_name}-cost-allocation", "unit": resource["unit"],
                    "currency": currency, "priced": "true", "cost_basis": "contracted-node-cost",
                }
                add_metric("birfucate_metered_cost_total", labels, cost)
                tenant_resources.add((tenant, node, f"node-{resource_name}-cost"))
                tenant_costs[(tenant, currency)] = tenant_costs.get((tenant, currency), 0.0) + cost
                event = usage_event(
                    tenant, node, "compute", f"cost.node-{resource_name}", usage * interval,
                    resource["unit"], start, end,
                    {"observed": usage, "capacity": capacity, "share": usage / denominator,
                     "allocationWeight": weight, "costBasis": "contracted-node-cost",
                     "nodeHourlyCost": hourly_cost, "resourceType": f"node-{resource_name}-cost",
                     "purpose": "actual-node-cost"},
                    service_class="compute.workload.v1",
                )
                event.update({"cost": cost, "currency": currency, "costAllocated": True})
                queue(event)
            add_metric(
                "birfucate_unallocated_cost_total",
                {"node": node, "resource": resource_name, "currency": currency,
                 "cost_basis": "contracted-node-cost"},
                max(0.0, pool_cost - allocated_cost),
            )


def collect_resource_quotas(config: dict[str, Any], outbox: Outbox) -> None:
    sink = config.get("resourceQuotaSink") or {}
    if not sink.get("enabled"):
        return
    cluster_ref = str(sink.get("clusterRef") or "")
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}",cluster_ref):
        raise ValueError("ResourceQuota source requires an explicit clusterRef")
    namespace_label = str(sink.get("namespaceLabel","namespace"))
    prom = config["prometheus"]
    samples = prometheus_query(prom.get("queryBaseURL") or prom["baseURL"],
        sink.get("query", "kube_resourcequota"), int(prom["timeoutSeconds"]))
    snapshots: dict[tuple[str, ...], dict[str, Any]] = {}
    for sample in samples:
        labels = sample.get("metric") or {}
        if "cluster" in labels and labels["cluster"]!=cluster_ref:
            raise ValueError("ResourceQuota source cluster mismatch")
        key = tuple(str(labels.get(k) or "") for k in (namespace_label, "resourcequota", "resource"))
        if not all(key) or labels.get("type") not in ("hard", "used"):
            continue
        try:
            with localcontext() as context:
                context.prec = 40
                raw = Decimal(str(sample["value"][1]))
                if not raw.is_finite() or raw < 0 or raw >= Decimal("1e21") or raw != raw.quantize(Decimal("0.000000001")):
                    raise ValueError("unrepresentable ResourceQuota quantity")
        except (KeyError, IndexError, InvalidOperation) as error:
            raise ValueError("invalid ResourceQuota sample") from error
        item = snapshots.setdefault(key, {})
        value = format(raw, "f")
        # Duplicate conflicting series must not silently choose an authority.
        if labels["type"] in item and item[labels["type"]] != value:
            raise ValueError("conflicting ResourceQuota series")
        item[labels["type"]] = value
        item["timestamp"] = int(Decimal(str(sample["value"][0])))
    for (namespace, name, resource), values in snapshots.items():
        if "hard" not in values or "used" not in values:
            raise ValueError("incomplete ResourceQuota observation")
        unit = "core" if resource.endswith("cpu") else "byte" if any(k in resource for k in ("memory", "storage")) else "count"
        body = {"resource": "k8s://"+cluster_ref+"/namespaces/"+namespace+"/resourcequotas/"+name,
            "meter": resource, "unit": unit, "capacity": values["hard"], "used": values["used"],
            "observed": datetime.fromtimestamp(values["timestamp"],timezone.utc).isoformat()}
        tenant = (sink.get("namespaceTenants") or {}).get(namespace)
        if tenant:
            body["tenant"] = tenant
        digest = hashlib.sha256(json.dumps(body,sort_keys=True,separators=(",", ":")).encode()).hexdigest()
        body.update(event_id="resource-quota:"+digest,evidence=digest)
        outbox.put({"eventId":body["event_id"],"kind":"resource-quota-observation","body":body})


def collect_once(config: dict[str, Any], outbox: Outbox, start: int, end: int) -> None:
    try:
        collect_resource_quotas(config, outbox)
    finally:
        collect_meters(config, outbox, start, end)


def collect_meters(config: dict[str, Any], outbox: Outbox, start: int, end: int) -> None:
    interval = max(1, end - start)
    sink = config.get("occupancySink") or {}
    def queue(event: dict[str, Any]) -> None:
        if occupancy_allowed(event, sink):
            outbox.put(event)
    prom = config["prometheus"]
    query_base_url = prom.get("queryBaseURL") or prom["baseURL"]
    tenant_label = config["tenantLabels"]["tenant"]
    resource_label = config["tenantLabels"]["resource"]
    tenant_resources: set[tuple[str, str, str]] = set()
    tenant_costs: dict[tuple[str, str], float] = {}
    set_metric("birfucate_dependency_up", {"dependency": "prometheus"}, 1)
    opencost = config.get("opencost") or {}
    if opencost.get("enabled"):
        request = urllib.request.Request(opencost["baseURL"].rstrip("/") + opencost["allocationPath"], headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=int(prom["timeoutSeconds"])) as response:
                set_metric("birfucate_dependency_up", {"dependency": "opencost"}, 1 if response.status == 200 else 0)
        except urllib.error.URLError:
            set_metric("birfucate_dependency_up", {"dependency": "opencost"}, 0)
    try:
        collect_node_cost_allocation(config, start, end, queue, tenant_resources, tenant_costs)
        set_metric("birfucate_dependency_up", {"dependency": "node-cost-allocation"}, 1)
    except (KeyError, OSError, RuntimeError, urllib.error.URLError):
        # Cost enrichment must not suppress raw occupancy and bifurcation facts
        # while its upstream metrics are rolling out or temporarily unavailable.
        set_metric("birfucate_dependency_up", {"dependency": "node-cost-allocation"}, 0)
    for meter in config["meters"].get("occupancy", []):
        values = vector(prometheus_query(query_base_url, meter["query"], int(prom["timeoutSeconds"])), meter.get("tenantLabel", tenant_label), meter.get("resourceLabel", resource_label))
        for (tenant, resource), gauge in values.items():
            quantity = gauge * interval
            resource_type = str(meter.get("resourceType", meter["domain"]))
            purpose = str(meter.get("purpose", meter["name"]))
            cost, priced, currency = price(config, meter, quantity)
            labels = {"tenant": tenant, "resource_ref": resource, "domain": meter["domain"], "resource_type": resource_type, "purpose": purpose, "meter": meter["name"], "unit": meter["unit"]}
            set_metric("birfucate_occupancy_current", labels, gauge)
            add_metric("birfucate_occupancy_units_total", labels, quantity)
            add_metric("birfucate_metered_cost_total", {**labels, "currency": currency, "priced": str(priced).lower()}, cost)
            tenant_resources.add((tenant, resource, resource_type))
            tenant_costs[(tenant, currency)] = tenant_costs.get((tenant, currency), 0) + cost
            queue(usage_event(tenant, resource, meter["domain"], "occupancy." + meter["name"], quantity, meter["unit"], start, end, {"gauge": gauge, "durationSeconds": interval, "resourceType": resource_type, "purpose": purpose}, cost, priced, currency, meter.get("serviceClass")))
    for meter in config["meters"].get("usage", []):
        values = vector(prometheus_query(query_base_url, meter["query"], int(prom["timeoutSeconds"])), meter.get("tenantLabel", tenant_label), meter.get("resourceLabel", resource_label))
        for (tenant, resource), observed in values.items():
            quantity = observed * interval if meter.get("valueKind") == "rate" else observed
            resource_type = str(meter.get("resourceType", meter["domain"]))
            purpose = str(meter.get("purpose", meter["name"]))
            if meter.get("costFromQuantity"):
                priced = bool((config.get("pricing") or {}).get("enabled"))
                cost, currency = (quantity if priced else 0.0), str(meter.get("currency", "USD"))
            else:
                cost, priced, currency = price(config, meter, quantity)
            labels = {"tenant": tenant, "resource_ref": resource, "domain": meter["domain"], "resource_type": resource_type, "purpose": purpose, "meter": meter["name"], "unit": meter["unit"]}
            add_metric("birfucate_usage_total", labels, quantity)
            add_metric("birfucate_metered_cost_total", {**labels, "currency": currency, "priced": str(priced).lower()}, cost)
            tenant_resources.add((tenant, resource, resource_type))
            tenant_costs[(tenant, currency)] = tenant_costs.get((tenant, currency), 0) + cost
            queue(usage_event(tenant, resource, meter["domain"], "usage." + meter["name"], quantity, meter["unit"], start, end, {"resourceType": resource_type, "purpose": purpose}, cost, priced, currency, meter.get("serviceClass")))
    for meter in config["meters"].get("bifurcation", []):
        counts = vector(prometheus_query(query_base_url, meter["countQuery"], int(prom["timeoutSeconds"])), tenant_label, resource_label)
        intensities = vector(prometheus_query(query_base_url, meter["intensityQuery"], int(prom["timeoutSeconds"])), tenant_label, resource_label)
        fanouts = vector(prometheus_query(query_base_url, meter["fanoutQuery"], int(prom["timeoutSeconds"])), tenant_label, resource_label)
        for (tenant, resource), rate in counts.items():
            occurrences = rate * interval
            intensity = intensities.get((tenant, resource), 0.0)
            fanout = max(1.0, fanouts.get((tenant, resource), 1.0))
            reference = max(float(meter.get("referenceIntensity", 1)), 0.000001)
            strength = math.log2(1.0 + intensity / reference)
            score = occurrences * strength * fanout
            resource_type = str(meter.get("resourceType", meter["domain"]))
            purpose = str(meter.get("purpose", meter["name"]))
            cost, priced, currency = price(config, meter, score)
            labels = {"tenant": tenant, "resource_ref": resource, "domain": meter["domain"], "resource_type": resource_type, "purpose": purpose, "meter": meter["name"]}
            add_metric("birfucate_bifurcation_occurrences_total", {**labels, "unit": meter["occurrenceUnit"]}, occurrences)
            set_metric("birfucate_bifurcation_intensity", {**labels, "unit": meter["intensityUnit"]}, intensity)
            set_metric("birfucate_bifurcation_fanout", labels, fanout)
            add_metric("birfucate_bifurcation_score_total", labels, score)
            add_metric("birfucate_metered_cost_total", {**labels, "unit": "bifurcation-point", "currency": currency, "priced": str(priced).lower()}, cost)
            tenant_resources.add((tenant, resource, resource_type))
            tenant_costs[(tenant, currency)] = tenant_costs.get((tenant, currency), 0) + cost
            queue(usage_event(tenant, resource, meter["domain"], "bifurcation." + meter["name"], score, "bifurcation-point", start, end, {"occurrences": occurrences, "occurrenceUnit": meter["occurrenceUnit"], "intensity": intensity, "intensityUnit": meter["intensityUnit"], "referenceIntensity": reference, "fanout": fanout, "strength": strength, "resourceType": resource_type, "purpose": purpose}, cost, priced, currency))
    counts: dict[tuple[str, str], int] = {}
    for tenant, _resource, resource_type in tenant_resources:
        counts[(tenant, resource_type)] = counts.get((tenant, resource_type), 0) + 1
    for (tenant, resource_type), count in counts.items():
        set_metric("birfucate_tenant_resource_count", {"tenant": tenant, "resource_type": resource_type}, count)
    for (tenant, currency), cost in tenant_costs.items():
        add_metric("birfucate_tenant_cost_total", {"tenant": tenant, "currency": currency}, cost)


def deliver_resource_observations(config: dict[str, Any], outbox: Outbox, headers: dict[str,str]) -> None:
    sink = config.get("resourceQuotaSink") or {}
    if not sink.get("enabled"):
        return
    for key,event in outbox.pending(limit=max(1,min(5000,int(sink.get("batchSize",1000)))),kind="resource-quota-observation"):
        request=urllib.request.Request(sink["url"],data=json.dumps(event["body"]).encode(),headers=headers,method="POST")
        try:
            with urllib.request.urlopen(request,timeout=int(sink.get("timeoutSeconds",10))) as response:
                if not 200 <= response.status < 300:
                    set_metric("birfucate_dependency_up",{"dependency":"resource-quota-sink"},0)
                    return
            outbox.delivered(key)
            set_metric("birfucate_dependency_up",{"dependency":"resource-quota-sink"},1)
        except urllib.error.URLError:
            set_metric("birfucate_dependency_up",{"dependency":"resource-quota-sink"},0)
            return


def deliver_occupancy(sink: dict[str, Any], outbox: Outbox, headers: dict[str, str]) -> None:
    size = max(1, min(100, int(sink.get("batchSize", 100))))
    batches = max(1, min(100, int(sink.get("maxBatchesPerCycle", 100))))
    events = outbox.occupancy_rows(sink, size * batches)
    for start in range(0, len(events), size):
        batch = events[start:start + size]
        ids = [event["eventId"] for event in batch]
        request = urllib.request.Request(
            sink["url"], data=json.dumps({"events": batch}, allow_nan=False).encode(),
            headers=headers, method="POST",
        )
        with urllib.request.urlopen(request, timeout=int(sink.get("timeoutSeconds", 10))) as response:
            if response.status != 201:
                raise ValueError("unexpected occupancy status")
            receipt = json.loads(response.read(65537))
        # Retry the same IDs on partial, duplicate, malformed or foreign receipts.
        accepted = receipt.get("accepted") if isinstance(receipt, dict) else None
        if (not isinstance(accepted, list) or not all(isinstance(key, str) for key in accepted)
                or len(accepted) != len(ids) or set(accepted) != set(ids)):
            raise ValueError("incomplete occupancy acknowledgement")
        outbox.acknowledge_occupancy(ids)
        set_metric("birfucate_dependency_up", {"dependency": "occupancy-sink"}, 1)


def deliver(config: dict[str, Any], outbox: Outbox) -> None:
    sink = config.get("occupancySink") or {}
    if not sink.get("enabled") and not (config.get("resourceQuotaSink") or {}).get("enabled"):
        return
    token = USAGE_TOKEN_PATH.read_text().strip()
    if not token:
        raise RuntimeError("usage service account token is empty")
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + token}
    try:
        deliver_resource_observations(config, outbox, headers)
    except (OSError, HTTPException, ValueError, KeyError):
        set_metric("birfucate_dependency_up", {"dependency": "resource-quota-sink"}, 0)
    if sink.get("enabled"):
        try:
            deliver_occupancy(sink, outbox, headers)
        except (OSError, HTTPException, ValueError, KeyError):
            set_metric("birfucate_dependency_up", {"dependency": "occupancy-sink"}, 0)


def scan_outbox(outbox: Outbox) -> None:
    with outbox.connect() as db:
        counts = dict(db.execute("SELECT kind,count(*) FROM events WHERE delivered_at IS NULL GROUP BY kind"))
    set_metric("birfucate_outbox_pending_events", {}, sum(counts.values()))
    set_metric("bifurcate_occupancy_pending_events", {}, counts.get("usage", 0))
    set_metric("bifurcate_resource_quota_pending_events", {}, counts.get("resource-quota-observation", 0))


def render_metrics(timestamp_ms: int | None = None) -> bytes:
    suffix = f" {timestamp_ms}" if timestamp_ms is not None else ""
    lines = ["# HELP birfucate_up Whether the last collection completed.", "# TYPE birfucate_up gauge", f"birfucate_up {1 if READY else 0}{suffix}", "# HELP birfucate_last_success_unixtime Last successful collection time.", "# TYPE birfucate_last_success_unixtime gauge", f"birfucate_last_success_unixtime {LAST_SUCCESS}{suffix}"]
    with LOCK:
        items = sorted(METRICS.items())
    for (name, labels), value in items:
        encoded = ",".join(f'{key}="{str(val).replace(chr(92), chr(92)+chr(92)).replace(chr(34), chr(92)+chr(34))}"' for key, val in labels)
        lines.append(f"{name}{{{encoded}}} {value}{suffix}")
    return ("\n".join(lines) + "\n").encode()


def publish_metrics(config: dict[str, Any]) -> None:
    prom = config["prometheus"]
    path = str(prom.get("writePath") or "").strip()
    if not path:
        return
    request = urllib.request.Request(prom["baseURL"].rstrip("/") + path, data=render_metrics(int(time.time() * 1000)), headers={"Content-Type": "text/plain"}, method="POST")
    with urllib.request.urlopen(request, timeout=int(prom["timeoutSeconds"])) as response:
        if not 200 <= response.status < 300:
            raise RuntimeError("VictoriaMetrics import failed")


def render_health_metrics() -> bytes:
    """Export only fixed, unlabeled gauges. The detailed registry contains tenant data."""
    with LOCK:
        pending = METRICS.get(("birfucate_outbox_pending_events", ()), 0)
        usage = METRICS.get(("bifurcate_occupancy_pending_events", ()), 0)
        quotas = METRICS.get(("bifurcate_resource_quota_pending_events", ()), 0)
    return (
        "# HELP bifurcate_collector_ready Whether the collector is ready.\n"
        "# TYPE bifurcate_collector_ready gauge\n"
        f"bifurcate_collector_ready {int(READY)}\n"
        "# HELP bifurcate_outbox_pending_events Pending events at the last outbox scan.\n"
        "# TYPE bifurcate_outbox_pending_events gauge\n"
        f"bifurcate_outbox_pending_events {pending}\n"
        "# TYPE bifurcate_occupancy_pending_events gauge\n"
        f"bifurcate_occupancy_pending_events {usage}\n"
        "# TYPE bifurcate_resource_quota_pending_events gauge\n"
        f"bifurcate_resource_quota_pending_events {quotas}\n"
    ).encode()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        health_only = os.getenv("BIFURCATE_HEALTH_ONLY", "0") == "1"
        if parsed.path == "/metrics/health":
            body, status, content_type = render_health_metrics(), 200, "text/plain; version=0.0.4"
        elif parsed.path == "/metrics" and not health_only:
            body, status, content_type = render_metrics(), 200, "text/plain; version=0.0.4"
        elif parsed.path == "/healthz":
            body, status, content_type = b'{"status":"ok"}', 200, "application/json"
        elif parsed.path == "/readyz":
            body, status, content_type = (b'{"status":"ready"}', 200, "application/json") if READY else (b'{"status":"not-ready"}', 503, "application/json")
        elif parsed.path == "/api/v1/browser/query" and not health_only:
            params = urllib.parse.parse_qs(parsed.query)
            metric = (params.get("metric") or [""])[0]
            try:
                body = json.dumps(browser_query(load_config(), metric), separators=(",", ":")).encode()
                status, content_type = 200, "application/json"
            except PermissionError as exc:
                body, status, content_type = json.dumps({"status": "error", "error": str(exc)}).encode(), 404, "application/json"
            except ValueError as exc:
                body, status, content_type = json.dumps({"status": "error", "error": str(exc)}).encode(), 400, "application/json"
            except (OSError, RuntimeError, urllib.error.URLError) as exc:
                body, status, content_type = json.dumps({"status": "error", "error": str(exc)}).encode(), 502, "application/json"
        else:
            body, status, content_type = b'{"error":"not_found"}', 404, "application/json"
        self.send_response(status); self.send_header("Content-Type", content_type); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def log_message(self, fmt: str, *args: Any) -> None:
        return


# Ledger uses two different projected credentials. Neither token is configurable
# via the customer-provided sink or Prometheus settings.
LEDGER_MOUNT = Path("/var/run/secrets/re8ch-usage")
LEDGER_CLASS = "application.ledger.v1"
LEDGER_KIND = "ledger-runtime"
LEDGER_API = "tenancy.re8ch.com/v1alpha1"
LEDGER_HOST = "nuclio-payment-registry-api.payments.svc.cluster.local"
LEDGER_PATH = "/v1/internal/credits/usage-events"


def ledger_targets(config):
    section = config.get("ledgerRuntime")
    if not isinstance(section, dict) or section.get("enabled") is not True:
        return []
    buyers = section.get("buyers")
    if set(section) != {"enabled", "buyers"} or not isinstance(buyers, list) or not 1 <= len(buyers) <= 32:
        raise ValueError("invalid Ledger buyer list")
    targets, names, uids = [], set(), set()
    for row in buyers:
        if not isinstance(row, dict) or set(row) != {"tenant", "namespace", "name", "uid"}:
            raise ValueError("invalid Ledger target")
        tenant, namespace, name, uid = (row[k] for k in ("tenant", "namespace", "name", "uid"))
        if (not all(isinstance(s, str) and re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s)
                    for s in (tenant, namespace, name))
                or not isinstance(uid, str) or not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", uid)
                or (tenant, name) in names or uid in uids):
            raise ValueError("invalid or duplicate Ledger buyer")
        names.add((tenant, name))
        uids.add(uid)
        targets.append((tenant, namespace, name, uid))
    return targets


def ledger_sample(target, item, now):
    tenant, namespace, name, uid = target
    meta, spec, status = item["metadata"], item["spec"], item.get("status") or {}
    generation = meta.get("generation")
    access = status.get("access") or {}
    if (item.get("kind") != "TenantServiceInstance" or item.get("apiVersion") != LEDGER_API
            or (meta.get("namespace"), meta.get("name"), meta.get("uid")) != (namespace, name, uid)
            or meta.get("deletionTimestamp") or meta.get("labels", {}).get("tenancy.re8ch.com/tenant") != tenant
            or spec.get("tenantRef") != tenant or spec.get("serviceClass") != LEDGER_CLASS
            or spec.get("plan") != "managed-access" or spec.get("parameters") != {}
            or spec.get("lifecycle") != "Requested" or status.get("phase") != "Ready"
            or type(generation) is not int or generation < 1 or type(status.get("observedGeneration")) is not int
            or status["observedGeneration"] != generation or access.get("authentication") != "oauth"
            or access.get("endpointRef") != "https://cn.ledger.re8ch.com"
            or access.get("runtimeRef") != "service://re8ch-ledger/ledger-api-gateway-local"):
        return None
    ready = [c for c in status.get("conditions", []) if c.get("type") == "Ready"]
    if len(ready) != 1 or ready[0].get("status") != "True" or ready[0].get("reason") != "ExistingServiceEndpointReady":
        return None
    stamp = datetime.strptime(ready[0]["lastTransitionTime"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    end = int(stamp.timestamp())
    return (generation, end) if 0 <= now - end <= 45 else None


def ledger_event(target, start, end):
    tenant, namespace, name, uid = target
    event = usage_event(tenant, f"service://{tenant}/{name}", "application", "usage.instance_runtime",
                        end-start, "second", start, end,
                        {"resourceType": "service-instance", "purpose": "instance-runtime",
                         "billingEligible": True, "namespace": namespace, "instanceUID": uid},
                        service_class=LEDGER_CLASS)
    key = event_id([LEDGER_CLASS, tenant, namespace, name, uid, start, end])
    event.update(eventId=key, sourceOperationId="birfucate:" + key[3:])
    return {"eventId": key, "kind": LEDGER_KIND, "start": start, "end": end, "event": event}


class LedgerWindow:
    def __init__(self, target, box):
        self.target, self.box = target, box
        self.previous = None
        with box.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS watermark(uid TEXT PRIMARY KEY, end INTEGER NOT NULL)")

    def observe(self, item, now):
        previous, self.previous = self.previous, None
        sample = ledger_sample(self.target, item, now)
        if not sample:
            return
        generation, end = sample
        if previous and previous[0] == generation and 0 < end - previous[1] <= 45:
            start = previous[1]
            record = ledger_event(self.target, start, end)
            uid = self.target[3]
            with self.box.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                saved = db.execute("SELECT end FROM watermark WHERE uid=?", (uid,)).fetchone()
                if not saved or start >= saved[0]:
                    db.execute("INSERT INTO events(event_id,event_json,created_at,kind) VALUES(?,?,?,?)",
                               (record["eventId"], json.dumps(record, sort_keys=True), now, LEDGER_KIND))
                    db.execute("INSERT OR REPLACE INTO watermark VALUES(?,?)", (uid, end))
        self.previous = sample


def ledger_token(filename):
    token = (LEDGER_MOUNT / filename).read_text().strip()
    if not token:
        raise ValueError("missing Ledger projection")
    return "Bearer " + token


def ledger_watch(target, box):
    # Start with a named GET for the watch cursor only. No time before the
    # first fresh MODIFIED heartbeat is charged, including reconnect gaps.
    _, namespace, name, _ = target
    path = f"/apis/{LEDGER_API}/namespaces/{namespace}/tenantserviceinstances"
    ctx = ssl.create_default_context(cafile=str(LEDGER_MOUNT / "ca.crt"))
    window = LedgerWindow(target, box)
    cursor = None
    while True:
        conn = HTTPSConnection("kubernetes.default.svc", timeout=60, context=ctx)
        try:
            headers = {"Authorization": ledger_token("kube-token"), "Accept": "application/json"}
            if not cursor:
                conn.request("GET", path + "/" + name, headers=headers)
                response = conn.getresponse()
                if response.status != 200:
                    raise ValueError("Ledger GET failed")
                cursor = json.loads(response.read(262145))["metadata"]["resourceVersion"]
            if not isinstance(cursor, str) or not cursor:
                raise ValueError("missing Ledger cursor")
            query = urllib.parse.urlencode({"watch": "true", "timeoutSeconds": 300,
                                            "fieldSelector": "metadata.name=" + name,
                                            "resourceVersion": cursor})
            conn.request("GET", path + "?" + query, headers=headers)
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError("Ledger watch unavailable")
            opened = time.monotonic()
            while line := response.readline(262145):
                if len(line) > 262144:
                    raise ValueError("oversized Ledger observation")
                change = json.loads(line)
                if change["type"] != "MODIFIED":
                    raise ValueError("Ledger watch interrupted")
                item = change["object"]
                cursor = item["metadata"]["resourceVersion"]
                window.observe(item, int(time.time()))
            # A full watch timeout can resume at its last observed version.
            # Early disconnects require a new GET and a fresh baseline.
            if time.monotonic() - opened < 299:
                raise ValueError("short Ledger watch")
        finally:
            conn.close()
        time.sleep(1)


def ledger_deliver(target, box):
    for key, record in box.pending(limit=25, kind=LEDGER_KIND):
        start, end = record["start"], record["end"]
        if (type(start) is not int or type(end) is not int or not 0 < end-start <= 45
                or record != ledger_event(target, start, end) or record["eventId"] != key):
            raise ValueError("unexpected Ledger envelope")
        body = {"event": record["event"], "service_ref": "platform/" + LEDGER_CLASS,
                "meter_code": "instance_runtime"}
        headers = {"Authorization": ledger_token("token"), "Content-Type": "application/json",
                   "Idempotency-Key": key}
        # Internal service only. No proxy, redirect, configurable URL or shared sink.
        conn = HTTPConnection(LEDGER_HOST, 8080, timeout=5)
        try:
            conn.request("POST", LEDGER_PATH, json.dumps(body).encode(), headers)
            response = conn.getresponse()
            if response.status != 202 or json.loads(response.read(65536)).get("event_id") != key:
                raise ValueError("unconfirmed Ledger usage")
            box.delivered(key)
        finally:
            conn.close()
    box.prune(30)


def ledger_worker(target, path, operation):
    while True:
        try:
            operation(target, Outbox(path))
        except Exception:
            # Never log bearer material, tenant names or provider responses.
            add_metric("birfucate_sink_failures_total", {"sink": operation.__name__}, 1)
        time.sleep(10)


def start_ledger(config, outbox):
    try:
        targets = ledger_targets(config)
    except ValueError:
        print('{"level":"error","event":"invalid_ledger_targets"}', flush=True)
        return
    for target in targets:
        path = outbox.path.with_name("ledger-" + target[3] + ".db")
        for operation in (ledger_watch, ledger_deliver):
            threading.Thread(target=ledger_worker, args=(target, path, operation), daemon=True).start()


def loop(config: dict[str, Any], outbox: Outbox) -> None:
    global READY, LAST_SUCCESS
    interval = max(10, int(config.get("collectionIntervalSeconds", 60)))
    start = outbox.restart_start(int(time.time()), interval)
    while True:
        end = int(time.time())
        if end <= start:
            time.sleep(interval)
            continue
        try:
            try:
                collect_once(config, outbox, start, end)
                READY, LAST_SUCCESS = True, time.time()
            finally:
                # Pending events must still drain when a fresh scrape fails.
                deliver(config, outbox)
                scan_outbox(outbox)
            publish_metrics(config)
            outbox.prune(int(config.get("outbox", {}).get("retentionDays", 30)))
        except Exception as exc:
            READY = False
            print(json.dumps({"level": "error", "event": "collection_failed", "error": str(exc)}), flush=True)
        start = end
        time.sleep(interval)


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Collect Prometheus usage with a durable outbox.")
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--outbox", type=Path, default=OUTBOX_PATH)
    args = parser.parse_args()
    config, outbox = json.loads(args.config.read_text()), Outbox(args.outbox)
    start_ledger(config, outbox)
    threading.Thread(target=loop, args=(config, outbox), daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 9791), Handler).serve_forever()


if __name__ == "__main__":
    main()
