import io
import json
import time
from urllib.parse import parse_qs, urlsplit

import pytest

import bifurcate_collector as meter


TARGET = ("buyer", "buyer-work", "ledger", "10000000-0000-4000-8000-000000000001")
ROW = dict(zip(("tenant", "namespace", "name", "uid"), TARGET))


def item(second, target=TARGET):
    tenant, namespace, name, uid = target
    return {
        "apiVersion": meter.LEDGER_API, "kind": "TenantServiceInstance",
        "metadata": {"resourceVersion": str(second), "namespace": namespace, "name": name,
                     "uid": uid, "generation": 1, "labels": {"tenancy.re8ch.com/tenant": tenant}},
        "spec": {"tenantRef": tenant, "serviceClass": "application.ledger.v1", "lifecycle": "Requested",
                 "plan": "managed-access", "parameters": {}},
        "status": {"observedGeneration": 1, "phase": "Ready",
                   "access": {"endpointRef": "https://cn.ledger.re8ch.com", "authentication": "oauth",
                              "runtimeRef": "service://re8ch-ledger/ledger-api-gateway-local"},
                   "conditions": [{"type": "Ready", "status": "True", "reason": "ExistingServiceEndpointReady",
                                   "lastTransitionTime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(second))}]},
    }


def test_explicit_buyers_only(tmp_path, monkeypatch):
    assert meter.ledger_targets({}) == []
    assert meter.ledger_targets({"ledgerRuntime": {"enabled": "true", "buyers": [ROW]}}) == []
    cfg = {"enabled": True, "buyers": [ROW]}
    assert meter.ledger_targets({"ledgerRuntime": cfg}) == [TARGET]
    for rows in ([], [ROW, ROW], [{**ROW, "tenant": "*"}], [{**ROW, "name": "../other"}],
                 [{**ROW, "uid": ""}], [{**ROW, "url": "https://example.invalid"}]):
        with pytest.raises(ValueError):
            meter.ledger_targets({"ledgerRuntime": {**cfg, "buyers": rows}})
    with pytest.raises(ValueError):
        meter.ledger_targets({"ledgerRuntime": {**cfg, "url": "https://example.invalid"}})
    calls = []
    class Thread:
        def __init__(self, **kw):
            calls.append(kw["args"])
        def start(self):
            pass
    monkeypatch.setattr(meter.threading, "Thread", Thread)
    box = meter.Outbox(tmp_path / "outbox.db")
    meter.start_ledger({}, box)
    meter.start_ledger({"ledgerRuntime": {"enabled": True}}, box)
    assert calls == []
    meter.start_ledger({"ledgerRuntime": cfg}, box)
    assert {args[2] for args in calls} == {meter.ledger_watch, meter.ledger_deliver}
    assert all(args[0] == TARGET and args[1] != box.path for args in calls)


@pytest.mark.parametrize("section,key,value", [
    ("metadata", "uid", "other"), ("metadata", "namespace", "other"), ("metadata", "labels", {}),
    ("metadata", "deletionTimestamp", "2026-01-01T00:00:00Z"), ("spec", "tenantRef", "other"),
    ("spec", "serviceClass", "other"), ("spec", "plan", "other"), ("spec", "lifecycle", "Suspended"),
    ("status", "observedGeneration", 2), ("status", "access", {}), ("status", "phase", "Failed"),
    ("status", "conditions", []),
])
def test_interruption_breaks_continuity(tmp_path, section, key, value):
    box = meter.Outbox(tmp_path / "ledger.db")
    window = meter.LedgerWindow(TARGET, box)
    window.observe(item(100), 100)
    broken = item(110)
    broken[section][key] = value
    window.observe(broken, 110)
    window.observe(item(120), 120)
    assert box.pending() == []


def test_exact_seconds_restart_generation_and_watermark(tmp_path):
    box = meter.Outbox(tmp_path / "ledger.db")
    window = meter.LedgerWindow(TARGET, box)
    for t in [100, 117, 117, 175]:
        window.observe(item(t), t)
    changed = item(188)
    changed["metadata"]["generation"] = changed["status"]["observedGeneration"] = 2
    window.observe(changed, 188)
    reopened = meter.LedgerWindow(TARGET, meter.Outbox(box.path))
    for t in [100, 117, 110, 125, 200, 216]:
        reopened.observe(item(t), t)
    assert sorted(record["event"]["quantity"] for _, record in box.pending()) == [16, 17]
    assert meter.ledger_event(TARGET, 100, 117)["eventId"] != meter.ledger_event(
        (*TARGET[:3], TARGET[3][:-1] + "2"), 100, 117)["eventId"]
    assert meter.ledger_sample(TARGET, item(10), 100) is None
    assert meter.ledger_sample(TARGET, item(110), 100) is None


def test_native_watch_and_delivery_isolate_credentials(tmp_path, monkeypatch):
    box = meter.Outbox(tmp_path / "ledger.db")
    seen = []
    monkeypatch.setattr(meter, "ledger_token", lambda name: "Bearer fixture-" + name)
    monkeypatch.setattr(meter.ssl, "create_default_context", lambda **kw: object())
    now = int(time.time())
    class Response(io.BytesIO):
        status = 200
    class Watch:
        def __init__(self, host, **kw):
            assert host == "kubernetes.default.svc"
        def request(self, method, path, headers):
            assert method == "GET" and headers["Authorization"] == "Bearer fixture-kube-token"
            seen.append(path)
        def getresponse(self):
            if len(seen) == 1:
                return Response(json.dumps(item(now-30)).encode())
            changes = [{"type": "MODIFIED", "object": item(t)} for t in [now-20, now-3]]
            changes.append({"type": "ERROR"})
            return Response(b"".join(json.dumps(change).encode()+b"\n" for change in changes))
        def close(self):
            pass
    monkeypatch.setattr(meter, "HTTPSConnection", Watch)
    with pytest.raises(ValueError, match="interrupted"):
        meter.ledger_watch(TARGET, box)
    assert seen[0].endswith("/namespaces/buyer-work/tenantserviceinstances/ledger")
    query = parse_qs(urlsplit(seen[1]).query)
    assert query["fieldSelector"] == ["metadata.name=ledger"]
    assert query["resourceVersion"] == [str(now-30)]
    [(key, record)] = box.pending()
    assert record["event"]["quantity"] == 17
    sent = []
    class Sink:
        def __init__(self, host, port, **kw):
            assert (host, port) == ("nuclio-payment-registry-api.payments.svc.cluster.local", 8080)
        def request(self, method, path, body, headers):
            assert method == "POST" and path == "/v1/internal/credits/usage-events"
            assert headers["Authorization"] == "Bearer fixture-token"
            assert headers["Idempotency-Key"] == key
            assert json.loads(body) == {"event": record["event"], "service_ref": "platform/application.ledger.v1",
                                        "meter_code": "instance_runtime"}
            sent.append(body)
        def getresponse(self):
            response = Response(json.dumps({"event_id": "wrong" if len(sent) == 2 else key}).encode())
            response.status = 302 if len(sent) == 1 else 202
            return response
        def close(self):
            pass
    monkeypatch.setattr(meter, "HTTPConnection", Sink)
    for _ in range(2):
        with pytest.raises(ValueError):
            meter.ledger_deliver(TARGET, box)
        assert len(box.pending()) == 1
    meter.ledger_deliver(TARGET, box)
    assert len(set(sent)) == 1 and not box.pending()
