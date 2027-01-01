import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import bifurcate_billing as billing
import bifurcate_collector as collector

PRICES = (Path(__file__).parents[1] / "examples/prices.json").read_text()
COLLECTOR, OWNER = "collector-token-for-tests", "owner-token-for-tests-only"
CPU = "occupancy.tenant-namespace-cpu-request"
HOUR = 1767225600  # 2026-01-01T00:00:00Z


def minute(i, quantity=120, tenant="customer-a", resource="notes-production", meter=CPU, unit="core-second"):
    start = HOUR + 60 * i
    return collector.usage_event(tenant, resource, "compute", meter, quantity, unit, start, start + 60, {})


class Client:
    def __init__(self, tmp_path, prices=PRICES):
        self.ledger = billing.Ledger(tmp_path / "billing.db", billing.load_prices(prices))
        self.server = billing.serve(self.ledger, COLLECTOR, OWNER, "127.0.0.1", 0)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def __call__(self, method, path, body=None, token=OWNER):
        data = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
        request = urllib.request.Request(self.url + path, data=data, method=method, headers={"Authorization": "Bearer " + token})
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def send(self, *events):
        return self("POST", "/usage-events", {"events": list(events)}, COLLECTOR)

    def issue(self, before="2026-01-01T01:00:00Z", tenant="customer-a"):
        return self("POST", "/bills", {"tenantRef": tenant, "before": before})


@pytest.fixture
def client(tmp_path):
    made = Client(tmp_path)
    yield made
    made.server.shutdown()
    made.server.server_close()


def test_the_collector_delivers_an_hour_and_it_becomes_one_line(client, tmp_path):
    outbox = collector.Outbox(tmp_path / "outbox.db")
    for i in range(60):
        outbox.put(minute(i))
    sink = {"enabled": True, "url": client.url + "/usage-events", "allowedTenants": ["customer-a"], "batchSize": 25}
    collector.deliver_occupancy(sink, outbox, {"Content-Type": "application/json", "Authorization": "Bearer " + COLLECTOR})
    assert outbox.pending() == []
    status, bill = client.issue()
    assert status == 201 and bill["total"] == "0.40" and bill["currency"] == "CNY"
    assert bill["lines"] == [{
        "resourceRef": "notes-production", "meter": CPU, "periodStart": "2026-01-01T00:00:00Z", "periodEnd": "2026-01-01T01:00:00Z",
        "events": 60, "measured": {"quantity": "7200", "unit": "core-second", "per": "3600"},
        "quantity": "2", "unit": "core-hour", "unitPrice": "0.2", "amount": "0.40"}]
    status, proof = client("GET", f"/bills/{bill['id']}/events")
    assert proof["next"] is None and sorted(e["periodStart"] for e in proof["events"]) == [minute(i)["periodStart"] for i in range(60)]
    assert minute(0) in proof["events"]


def test_an_event_counts_once_and_a_conflict_records_nothing(client):
    assert client.send(minute(0)) == (201, {"accepted": [minute(0)["eventId"]]})
    assert client.send(minute(0))[0] == 201
    status, body = client.send(minute(1), {**minute(0), "quantity": 1})
    assert (status, body["error"]) == (409, "event_conflict")
    _, draft = client("GET", "/bill-lines?tenantRef=customer-a&before=2026-01-01T01:00:00Z")
    assert draft["lines"][0]["events"] == 1


def test_an_issued_bill_does_not_change(client):
    client.send(minute(0), minute(1, 3600))
    first = client.issue()
    client.ledger.prices = billing.load_prices(PRICES.replace("0.20", "9"))
    client.send(minute(2, 3600))  # Arrives after the bill, for a time before it.
    assert client.issue() == (200, first[1])
    assert client("GET", f"/bills/{first[1]['id']}") == (200, first[1])
    status, second = client.issue("2026-01-01T02:00:00Z")
    assert status == 201 and second["total"] == "9.00" and second["lines"][0]["events"] == 1
    _, listed = client("GET", "/bills?tenantRef=customer-a")
    assert [b["total"] for b in listed["bills"]] == [first[1]["total"], "9.00"]
    assert client.send(minute(0))[0] == 201  # A late repeat is known and is not billed again.
    assert client.issue("2026-01-01T03:00:00Z")[1]["error"] == "nothing_to_bill"


def test_simultaneous_requests_make_one_bill(client):
    client.send(*(minute(i) for i in range(60)))
    answers = []
    threads = [threading.Thread(target=lambda: answers.append(client.issue())) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(status for status, _ in answers) == [200] * 7 + [201]
    assert len({body["id"] for _, body in answers}) == 1


def test_usage_without_a_price_stops_the_bill(client):
    memory = minute(0, meter="occupancy.tenant-namespace-memory-request", unit="GiB-second")
    client.send(minute(0), memory)
    status, body = client.issue()
    assert (status, body["error"]) == (409, "price_missing") and body["unpriced"][0]["meter"] == memory["meter"]
    assert client("GET", "/bills?tenantRef=customer-a")[1]["bills"] == []


def test_amounts_are_exact(tmp_path):
    made = Client(tmp_path, json.dumps({"currency": "USD", "prices": {"m": {"unit": "u", "price": "0.1"}, "h": {"unit": "u", "price": "0.005"}}}))
    made.send(*(minute(i, 0.1, meter="m", unit="u") for i in range(3)), minute(0, 1, meter="h", unit="u"))
    _, bill = made.issue()
    amounts = {line["meter"]: (line["quantity"], line["amount"]) for line in bill["lines"]}
    assert amounts == {"m": ("0.3", "0.03"), "h": ("1", "0.01")} and bill["total"] == "0.04"
    made.server.shutdown()
    made.server.server_close()


def test_tenants_and_tokens_are_separate(client):
    client.send(minute(0), minute(0, tenant="customer-b"))
    assert client.issue()[1]["lines"][0]["events"] == 1
    assert client("GET", "/bills?tenantRef=customer-b")[1]["bills"] == []
    body = {"tenantRef": "customer-b", "before": "2026-01-01T01:00:00Z"}
    for method, path, token in (("POST", "/bills", COLLECTOR), ("GET", "/bills/1", COLLECTOR), ("GET", "/bills/1", ""), ("POST", "/usage-events", OWNER)):
        assert client(method, path, body if method == "POST" else None, token)[0] == 401
    with pytest.raises(ValueError):
        billing.serve(client.ledger, OWNER, OWNER, "127.0.0.1", 0)


@pytest.mark.parametrize("change", [
    {"quantity": -1}, {"quantity": "1"}, {"quantity": True}, {"tenantRef": ""}, {"eventId": None}, {"periodEnd": "2026-01-01T00:00:00Z"},
    {"periodStart": "2026-01-01"}, {"pricingApplied": True}, {"resourceRef": "\ud800"}])
def test_bad_events_are_refused(client, change):
    status, _ = client.send(minute(1), {**minute(0), **change})
    assert status == 400
    assert client.issue()[1]["error"] == "nothing_to_bill"


def test_bad_requests_are_refused(client):
    assert client("POST", "/usage-events", b'{"events":[{"quantity":NaN}]}', COLLECTOR)[0] == 400
    assert client.send()[0] == 400
    assert client.send(minute(0), minute(0))[0] == 400
    assert client.issue("2999-01-01T00:00:00Z")[1]["error"] == "period_not_over"
    assert client("GET", "/bills/99")[0] == 404
    assert client("GET", "/healthz", token="")[0] == 200


@pytest.mark.parametrize("price", [{"price": "1"}, {"unit": "u", "price": "-1"}, {"unit": "u", "price": "x"}, {"unit": "u", "price": "1", "per": 0}, {"unit": "u", "price": "1", "per": 60}])
def test_a_wrong_price_list_does_not_start(price):
    with pytest.raises(ValueError):
        billing.load_prices(json.dumps({"currency": "USD", "prices": {"m": price}}))


def test_openapi_describes_this_service(client):
    """Every path answers as documented, and the example bill is the one the service makes."""
    doc = json.loads((Path(__file__).parents[1] / "docs/docs/api/openapi.json").read_text())
    paths = {path: item for path, item in doc["paths"].items() if item.get("servers", [{}])[0].get("url") == "http://localhost:9792"}
    event = json.loads((Path(__file__).parents[1] / "site/example-event.json").read_text())
    start = 1798761600
    client.send(*(collector.usage_event(event["tenantRef"], event["resourceRef"], "compute", event["meter"], 120, event["unit"],
                                        start + 60 * i, start + 60 * i + 60, event["dimensions"]) for i in range(60)))
    asked = {"/usage-events": ("", {"events": [event]}), "/bill-lines": ("?tenantRef=customer-a&before=2027-01-01T01:00:00Z", None),
             "/bills": ("?tenantRef=customer-a", {"tenantRef": "customer-a", "before": "2027-01-01T01:00:00Z"}), "/bills/{id}": ("", None), "/bills/{id}/events": ("", None)}
    assert set(paths) == set(asked)
    for path, (query, body) in asked.items():
        for method in sorted(set(paths[path]) - {"servers"}, reverse=True):
            token = COLLECTOR if path == "/usage-events" else OWNER
            status, got = client(method.upper(), path.replace("{id}", "1") + query, body if method == "post" else None, token)
            shown = paths[path][method]["responses"][str(status)]["content"]["application/json"]["example"]
            assert set(got) == set(shown), path
            if path in ("/bill-lines", "/bills/{id}"):
                assert {**got, "issuedAt": 0} == {**shown, "issuedAt": 0}
