import importlib.util
import json
from pathlib import Path
import pytest
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('supplier_metering', ROOT / 'bifurcate_collector.py')
metering = importlib.util.module_from_spec(spec)
spec.loader.exec_module(metering)


def test_usage_replay_is_idempotent_and_conflicts_preserve_original(tmp_path):
    outbox = metering.Outbox(tmp_path / 'outbox.db')
    event = {'eventId': 'synthetic-event', 'quantity': 1}
    outbox.put(event)
    outbox.put(event)
    with pytest.raises(ValueError, match='idempotency conflict'):
        outbox.put({**event, 'quantity': 2})
    assert outbox.pending() == [('synthetic-event', event)]
    reopened = metering.Outbox(tmp_path / 'outbox.db')
    assert reopened.pending() == [('synthetic-event', event)]



def test_resource_quota_is_exact_fact_without_invented_tenant_or_charge(tmp_path,monkeypatch):
    samples=[{'metric':{'namespace':'unattributed','resourcequota':'native','resource':'requests.memory','type':kind},
              'value':[1700000000,value]} for kind,value in [('hard','9007199254740993'),('used','9007199254740994')]]
    monkeypatch.setattr(metering,'prometheus_query',lambda *args:samples)
    box=metering.Outbox(tmp_path/'outbox.db')
    config={'resourceQuotaSink':{'enabled':True,'clusterRef':'fixture'},'prometheus':{'baseURL':'https://example.invalid','timeoutSeconds':1}}
    metering.collect_resource_quotas(config,box)
    metering.collect_resource_quotas(config,box)
    records=box.pending();assert len(records)==1
    event=records[0][1];assert event['kind']=='resource-quota-observation'
    assert event['body']['capacity']=='9007199254740993' and event['body']['used']=='9007199254740994'
    assert 'tenant' not in event['body'] and 'price' not in event['body']
    samples.pop()
    with pytest.raises(ValueError,match='incomplete'):
        metering.collect_resource_quotas(config,box)


def test_disabled_legacy_sink_cannot_starve_physical_observations(tmp_path,monkeypatch):
    box=metering.Outbox(tmp_path/'outbox.db')
    for index in range(150):box.put({'eventId':'legacy-'+str(index),'quantity':1})
    for index in range(299):
        box.put({'eventId':'physical-'+str(index),'kind':'resource-quota-observation','body':{'capacity':'1','used':'2'}})
    token=tmp_path/'token';token.write_text('fixture-collector-token');monkeypatch.setattr(metering,'USAGE_TOKEN_PATH',token)
    seen=[]
    class Response:
        status=201
        def __enter__(self):return self
        def __exit__(self,*args):return False
    def send(request,**kwargs):
        seen.append(request.full_url);return Response()
    monkeypatch.setattr(metering.urllib.request,'urlopen',send)
    metering.deliver({'resourceQuotaSink':{'enabled':True,'url':'https://example.invalid/observations'}},box)
    assert seen==['https://example.invalid/observations']*299
    assert box.pending(kind='resource-quota-observation')==[]
    assert len(box.pending(limit=1000,kind='usage'))==150


def test_existing_physical_outbox_records_keep_their_delivery_channel(tmp_path):
    import sqlite3,json
    path=tmp_path/'old.db'
    event={'eventId':'retained-fact','kind':'resource-quota-observation','body':{'capacity':'1','used':'2'}}
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE events(event_id TEXT PRIMARY KEY,event_json TEXT NOT NULL,created_at INTEGER NOT NULL,delivered_at INTEGER)')
        db.execute('INSERT INTO events VALUES(?,?,1,NULL)',(event['eventId'],json.dumps(event)))
    box=metering.Outbox(path)
    assert box.pending(kind='resource-quota-observation')==[(event['eventId'],event)]
    assert box.pending(kind='usage')==[]


def test_main_collection_cycle_queues_physical_facts_with_node_allocation_enabled(tmp_path,monkeypatch):
    samples=[{'metric':{'namespace':'exporter','exported_namespace':namespace,'cluster':'fixture','resourcequota':'quota','resource':'pods','type':kind},
              'value':[1700000000,value]} for namespace in ['customer-a','customer-b'] for kind,value in [('hard','2'),('used','1')]]
    monkeypatch.setattr(metering,'prometheus_query',lambda base,query,timeout:samples if query=='kube_resourcequota' else [])
    config={'resourceQuotaSink':{'enabled':True,'clusterRef':'fixture','namespaceLabel':'exported_namespace'},
        'prometheus':{'baseURL':'https://example.invalid','timeoutSeconds':1},
        'tenantLabels':{'tenant':'tenant','resource':'resource'},'meters':{},
        'nodeCostAllocation':{'enabled':True,'hourlyCostQuery':'cost','weightQuery':'weights','resources':[]}}
    box=metering.Outbox(tmp_path/'outbox.db');metering.collect_once(config,box,1700000000,1700000060)
    facts=[event['body'] for _,event in box.pending(kind='resource-quota-observation')]
    assert {event['resource'] for event in facts}=={'k8s://fixture/namespaces/'+namespace+'/resourcequotas/quota' for namespace in ['customer-a','customer-b']}
    samples[0]['metric']['cluster']='foreign'
    with pytest.raises(ValueError,match='cluster mismatch'):
        metering.collect_once(config,box,1700000060,1700000120)


def test_health_scrape_does_not_disclose_usage(monkeypatch):
    import threading
    import urllib.error
    import urllib.request

    monkeypatch.setattr(metering, "READY", False)
    monkeypatch.setattr(metering, "METRICS", {})
    metering.set_metric("birfucate_usage_total", {"tenant": "private-fixture"}, 999)
    metering.set_metric("birfucate_outbox_pending_events", {"tenant": "private-fixture"}, 31)
    metering.set_metric("birfucate_outbox_pending_events", {}, 5)
    with metering.ThreadingHTTPServer(("127.0.0.1", 0), metering.Handler) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            monkeypatch.setenv("BIFURCATE_HEALTH_ONLY", "1")
            with urllib.request.urlopen(base + "/metrics/health", timeout=5) as response:
                assert response.headers.get_content_type() == "text/plain"
                payload = response.read().decode()
                assert "private-fixture" not in payload
                assert [line for line in payload.splitlines() if not line.startswith("#")] == [
                    "bifurcate_collector_ready 0", "bifurcate_outbox_pending_events 5.0",
                    "bifurcate_occupancy_pending_events 0", "bifurcate_resource_quota_pending_events 0"]
            for path in ["/metrics", "/api/v1/browser/query?metric=cpu"]:
                with pytest.raises(urllib.error.HTTPError) as exc:
                    urllib.request.urlopen(base + path, timeout=5)
                assert exc.value.code == 404
            monkeypatch.setenv("BIFURCATE_HEALTH_ONLY", "0")
            with urllib.request.urlopen(base + "/metrics", timeout=5) as response:
                assert b"private-fixture" in response.read()
        finally:
            server.shutdown()
            thread.join(timeout=5)


def observation(n, **overrides):
    event = metering.usage_event("customer", f"r-{n}", "compute", "occupancy.tenant-claim-cpu-request",
                                 n, "core-second", 1700000000, 1700000060, {"durationSeconds": 60})
    return {**event, **overrides}


@pytest.fixture
def sink(tmp_path, monkeypatch):
    token = tmp_path / "token"
    token.write_text("fixture")
    monkeypatch.setattr(metering, "USAGE_TOKEN_PATH", token)
    return {"enabled": True, "url": "https://example.invalid/occupancy-observations",
            "allowedTenants": ["customer"], "batchSize": 100, "maxBatchesPerCycle": 1}


class Ack:
    def __init__(self, ids, status=201):
        self.status = status
        self.ids = ids

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit):
        return json.dumps({"accepted": self.ids}).encode()[:limit]


def test_restart_does_not_overlap_or_extrapolate_downtime(tmp_path):
    box = metering.Outbox(tmp_path / "events")
    assert box.restart_start(1700000060, 60) == 1700000000
    box.put(observation(1))
    box.delivered(observation(1)["eventId"])
    box.put({"eventId": "quota", "kind": "resource-quota-observation"})
    restarted = metering.Outbox(box.path)
    assert restarted.restart_start(1700000065, 60) == 1700000060
    assert restarted.restart_start(1700000200, 60) == 1700000140


def test_occupancy_allowlist_and_disabled_producer(tmp_path, monkeypatch, sink):
    box = metering.Outbox(tmp_path / "events")
    monkeypatch.setattr(metering, "prometheus_query", lambda *args: [
        {"metric": {"t": "customer", "r": "r1"}, "value": [0, "0"]},
        {"metric": {"t": "other", "r": "r1"}, "value": [0, "1"]}])
    config = {"prometheus": {"baseURL": "unused", "timeoutSeconds": 1},
              "tenantLabels": {"tenant": "t", "resource": "r"},
              "meters": {"occupancy": [
                  {"query": "fixture", "name": name.removeprefix("occupancy."),
                   "domain": "compute", "unit": unit}
                  for name, unit in {**metering.OCCUPANCY_UNITS, "occupancy.unsupported": "core-second"}.items()]}}
    for inactive in [{}, {**sink, "enabled": False}, {**sink, "allowedTenants": []}]:
        metering.collect_once({**config, "occupancySink": inactive}, box, 1700000000, 1700000060)
        assert not box.pending()
    metering.collect_once({**config, "occupancySink": sink}, box, 1700000000, 1700000060)
    assert len(box.pending()) == 6
    assert all(event["quantity"] == 0 and event["tenantRef"] == "customer" for _, event in box.pending())


@pytest.mark.parametrize("receipt,status", [
    ([], 201), ([0], 201), ([0, 0], 201), ([0, 2], 201), ([0, 1, 1], 201), ([0, 1], 200)])
def test_occupancy_requires_exact_receipt(tmp_path, monkeypatch, sink, receipt, status):
    box = metering.Outbox(tmp_path / "events")
    ids = [observation(i)["eventId"] for i in range(3)]
    for i in (0, 1):
        box.put(observation(i))
    monkeypatch.setattr(metering.urllib.request, "urlopen", lambda *a, **k: Ack([ids[i] for i in receipt], status))
    metering.deliver({"occupancySink": sink}, box)
    assert {key for key, _ in box.pending()} == set(ids[:2])


def test_occupancy_drains_original_eligible_rows_only(tmp_path, monkeypatch, sink):
    box = metering.Outbox(tmp_path / "events")
    excluded = [observation(201, tenantRef="other"), observation(202, pricingApplied=True),
                observation(203, accountingPosted=True), observation(204, meter="unknown"),
                observation(205, cost=1), observation(206, unit="bytes")]
    for event in excluded + [observation(i) for i in range(101)]:
        box.put(event)
    box.put({"eventId": "quota", "kind": "resource-quota-observation", "body": {}})
    pending = [e for _, e in box.pending(200, "usage") if e not in excluded]
    seen = []
    def send(request, **kwargs):
        if request.full_url.endswith("/quotas"):
            raise TimeoutError
        assert request.get_header("Authorization") == "Bearer fixture"
        events = json.loads(request.data)["events"]
        seen.append(events)
        return Ack([e["eventId"] for e in reversed(events)])
    monkeypatch.setattr(metering.urllib.request, "urlopen", send)
    config = {"occupancySink": {**sink, "batchSize": 500},
              "resourceQuotaSink": {"enabled": True, "url": "https://example.invalid/quotas"}}
    metering.deliver(config, box)
    assert seen == [pending[:100]]
    metering.deliver(config, metering.Outbox(box.path))
    assert seen == [pending[:100], pending[100:]]
    assert {key for key, _ in box.pending(kind="usage")} == {e["eventId"] for e in excluded}
    metering.scan_outbox(box)
    assert "bifurcate_occupancy_pending_events 6.0" in metering.render_health_metrics().decode()
    assert "bifurcate_resource_quota_pending_events 1.0" in metering.render_health_metrics().decode()
