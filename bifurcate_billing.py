"""Turn usage events into bill lines at your own prices. Standard library and SQLite only.

It receives what the collector delivers, and never receives or moves money.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
import argparse
import hmac
import json
import re
import sqlite3
import urllib.parse

MAX_BODY = 4 * 1024 * 1024
MAX_EVENTS = 100
PAGE = 1000
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class Refused(Exception):
    def __init__(self, status: int, error: str, **details: Any):
        super().__init__(error)
        self.status, self.body = status, {"error": error, **details}


def parse(raw: str | bytes) -> Any:
    def constant(name: str) -> None:
        raise ValueError(name)
    return json.loads(raw, parse_float=Decimal, parse_constant=constant)


def dump(value: Any) -> str:
    # Amounts and quantities are text, so that no reader rounds them.
    return json.dumps(value, default=plain)


def plain(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def instant(value: Any, name: str) -> int:
    """Microseconds since 1970, so that equal times compare equal in any time zone."""
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            raise ValueError
        return (moment - EPOCH) // timedelta(microseconds=1)
    except (AttributeError, ValueError, OverflowError):
        raise Refused(400, "invalid_time", field=name) from None


def iso(value: int) -> str:
    return (EPOCH + timedelta(microseconds=value)).isoformat().replace("+00:00", "Z")


def load_prices(text: str) -> dict[str, Any]:
    """Check the whole price list at start, not while a bill is being made."""
    config = parse(text)
    if not isinstance(config, dict) or not re.fullmatch(r"[A-Z]{3}", str(config.get("currency"))):
        raise ValueError("currency must be a three-letter code")
    decimals = config.get("decimals", 2)
    if type(decimals) is not int or not 0 <= decimals <= 6:
        raise ValueError("decimals must be 0 to 6")
    if not isinstance(config.get("prices"), dict):
        raise ValueError("prices must be an object")
    prices = {}
    for meter, entry in config["prices"].items():
        try:
            price, per = Decimal(str(entry["price"])), Decimal(str(entry.get("per", 1)))
            unit = entry["unit"]
            billed = entry.get("billedUnit", unit)
            if not (price.is_finite() and price >= 0 and per.is_finite() and per > 0):
                raise ValueError
            if not all(isinstance(name, str) and name for name in (unit, billed)) or (per != 1 and "billedUnit" not in entry):
                raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError, InvalidOperation):
            raise ValueError(f"invalid price for {meter}") from None
        prices[meter] = {"unit": unit, "per": per, "billedUnit": billed, "price": price}
    return {"currency": config["currency"], "decimals": decimals, "prices": prices}


def check_event(event: Any) -> tuple[Any, ...]:
    if not isinstance(event, dict):
        raise Refused(400, "invalid_event")
    key = event.get("eventId")
    for name in ("eventId", "tenantRef", "resourceRef", "meter", "unit"):
        if not isinstance(event.get(name), str) or not event[name].strip():
            raise Refused(400, "invalid_event", eventId=key, field=name)
    quantity = event.get("quantity")
    if type(quantity) not in (int, Decimal) or not 0 <= quantity < Decimal("1e21"):
        raise Refused(400, "invalid_event", eventId=key, field="quantity")
    if event.get("pricingApplied", False) is not False or event.get("accountingPosted", False) is not False:
        raise Refused(400, "already_priced", eventId=key)
    start, end = instant(event.get("periodStart"), "periodStart"), instant(event.get("periodEnd"), "periodEnd")
    if start >= end:
        raise Refused(400, "invalid_event", eventId=key, field="periodEnd")
    return (key, event["tenantRef"], event["resourceRef"], event["meter"], event["unit"], str(quantity), start, end,
            json.dumps(event, default=float, sort_keys=True))


class Ledger:
    def __init__(self, path: Path, prices: dict[str, Any]):
        self.path, self.prices = path, prices
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS bills(number INTEGER PRIMARY KEY AUTOINCREMENT,tenant TEXT NOT NULL,"
                       "before INTEGER NOT NULL,bill_json TEXT NOT NULL,UNIQUE(tenant,before))")
            db.execute("CREATE TABLE IF NOT EXISTS events(event_id TEXT PRIMARY KEY,tenant TEXT NOT NULL,resource TEXT NOT NULL,"
                       "meter TEXT NOT NULL,unit TEXT NOT NULL,quantity TEXT NOT NULL,period_start INTEGER NOT NULL,"
                       "period_end INTEGER NOT NULL,event_json TEXT NOT NULL,bill INTEGER REFERENCES bills(number))")
            db.execute("CREATE INDEX IF NOT EXISTS events_open ON events(tenant,bill,period_end)")
            db.execute("CREATE INDEX IF NOT EXISTS events_bill ON events(bill,event_id)")

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10, isolation_level=None)

    def receive(self, body: Any) -> dict[str, Any]:
        """All events of a request are recorded, or none."""
        events = body.get("events") if isinstance(body, dict) else None
        if not isinstance(events, list) or not 1 <= len(events) <= MAX_EVENTS:
            raise Refused(400, "invalid_batch")
        rows = [check_event(event) for event in events]
        if len({row[0] for row in rows}) != len(rows):
            raise Refused(400, "repeated_event_in_batch")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for row in rows:
                known = db.execute("SELECT event_json FROM events WHERE event_id=?", row[:1]).fetchone()
                if known is None:
                    db.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,NULL)", row)
                elif known[0] != row[-1]:
                    raise Refused(409, "event_conflict", eventId=row[0])
        return {"accepted": [row[0] for row in rows]}

    def draft(self, db: sqlite3.Connection, tenant: str, before: int) -> dict[str, Any]:
        """Everything of a tenant that is not on a bill yet and ended by then."""
        groups: dict[tuple[str, str, str], list[Any]] = {}
        with localcontext() as context:
            context.prec = 60
            for resource, meter, unit, quantity, start, end in db.execute(
                    "SELECT resource,meter,unit,quantity,period_start,period_end FROM events "
                    "WHERE tenant=? AND bill IS NULL AND period_end<=?", (tenant, before)):
                group = groups.setdefault((resource, meter, unit), [Decimal(0), 0, start, end])
                group[0] += Decimal(quantity)
                group[1] += 1
                group[2], group[3] = min(group[2], start), max(group[3], end)
            cent, total = Decimal(1).scaleb(-self.prices["decimals"]), Decimal(0)
            lines, unpriced = [], []
            for (resource, meter, unit), (quantity, count, start, end) in sorted(groups.items()):
                price = self.prices["prices"].get(meter)
                if price is None or price["unit"] != unit:
                    unpriced.append({"resourceRef": resource, "meter": meter, "unit": unit, "quantity": quantity, "events": count})
                    continue
                amount = (quantity * price["price"] / price["per"]).quantize(cent, ROUND_HALF_UP)
                total += amount
                lines.append({
                    "resourceRef": resource, "meter": meter, "periodStart": iso(start), "periodEnd": iso(end), "events": count,
                    "measured": {"quantity": quantity, "unit": unit, "per": price["per"]},
                    "quantity": (quantity / price["per"]).quantize(Decimal("0.000001"), ROUND_HALF_UP), "unit": price["billedUnit"],
                    "unitPrice": price["price"], "amount": format(amount, "f"),
                })
            return {"tenantRef": tenant, "before": iso(before), "currency": self.prices["currency"], "lines": lines,
                    "total": format(total.quantize(cent), "f"), "unpriced": unpriced}

    def preview(self, tenant: str, before: int) -> dict[str, Any]:
        with closing(self.connect()) as db:
            return self.draft(db, tenant, before)

    def issue(self, tenant: str, before: int) -> tuple[bool, dict[str, Any]]:
        """Fix the lines and mark their events. The same request again returns the same bill."""
        now = (datetime.now(timezone.utc) - EPOCH) // timedelta(microseconds=1)
        if before > now:
            raise Refused(400, "period_not_over")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            known = db.execute("SELECT bill_json FROM bills WHERE tenant=? AND before=?", (tenant, before)).fetchone()
            if known:
                return False, json.loads(known[0])
            bill = self.draft(db, tenant, before)
            unpriced = bill.pop("unpriced")
            if unpriced:
                # Leaving it out would hide usage. A free meter needs the price 0.
                raise Refused(409, "price_missing", unpriced=unpriced)
            if not bill["lines"]:
                raise Refused(409, "nothing_to_bill")
            number = db.execute("INSERT INTO bills(tenant,before,bill_json) VALUES(?,?,'')", (tenant, before)).lastrowid
            bill = {"id": str(number), "issuedAt": iso(now), **bill}
            db.execute("UPDATE bills SET bill_json=? WHERE number=?", (dump(bill), number))
            db.execute("UPDATE events SET bill=? WHERE tenant=? AND bill IS NULL AND period_end<=?", (number, tenant, before))
            return True, json.loads(dump(bill))

    def bills(self, tenant: str, after: int) -> dict[str, Any]:
        with closing(self.connect()) as db:
            rows = db.execute("SELECT number,bill_json FROM bills WHERE tenant=? AND number>? ORDER BY number LIMIT ?",
                              (tenant, after, PAGE + 1)).fetchall()
        found = [{k: v for k, v in json.loads(raw).items() if k != "lines"} for _, raw in rows[:PAGE]]
        return {"bills": found, "next": str(rows[PAGE - 1][0]) if len(rows) > PAGE else None}

    def bill(self, number: int) -> dict[str, Any]:
        with closing(self.connect()) as db:
            row = db.execute("SELECT bill_json FROM bills WHERE number=?", (number,)).fetchone()
        if row is None:
            raise Refused(404, "not_found")
        return json.loads(row[0])

    def evidence(self, number: int, after: str) -> dict[str, Any]:
        self.bill(number)
        with closing(self.connect()) as db:
            rows = db.execute("SELECT event_id,event_json FROM events WHERE bill=? AND event_id>? ORDER BY event_id LIMIT ?",
                              (number, after, PAGE + 1)).fetchall()
        return {"events": [json.loads(raw) for _, raw in rows[:PAGE]], "next": rows[PAGE - 1][0] if len(rows) > PAGE else None}


class Handler(BaseHTTPRequestHandler):
    timeout = 30
    ledger: Ledger
    collector_token: str
    owner_token: str

    def authorize(self, token: str) -> None:
        scheme, _, given = self.headers.get("Authorization", "").partition(" ")
        if scheme != "Bearer" or not hmac.compare_digest(given.strip().encode(), token.encode()):
            raise Refused(401, "unauthorized")

    def body(self) -> Any:
        length = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"[0-9]{1,9}", length):
            raise Refused(411, "length_required")
        if int(length) > MAX_BODY:
            raise Refused(413, "too_large")
        try:
            return parse(self.rfile.read(int(length)))
        except (ValueError, RecursionError):
            raise Refused(400, "invalid_json") from None

    def answer(self) -> tuple[int, Any]:
        url = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        request = (self.command, url.path)
        if request == ("GET", "/healthz"):
            return 200, {"status": "ok"}
        if request == ("POST", "/usage-events"):
            self.authorize(self.collector_token)
            return 201, self.ledger.receive(self.body())
        self.authorize(self.owner_token)

        def tenant(source: Any) -> str:
            value = source.get("tenantRef") if isinstance(source, dict) else None
            if not isinstance(value, str) or not value:
                raise Refused(400, "tenant_required")
            return value
        if request == ("GET", "/bill-lines"):
            return 200, self.ledger.preview(tenant(query), instant(query.get("before"), "before"))
        if request == ("POST", "/bills"):
            body = self.body()
            new, bill = self.ledger.issue(tenant(body), instant(body.get("before"), "before"))
            return 201 if new else 200, bill
        if request == ("GET", "/bills"):
            after = query.get("after", "0")
            if not re.fullmatch(r"[0-9]{1,18}", after):
                raise Refused(400, "invalid_cursor")
            return 200, self.ledger.bills(tenant(query), int(after))
        found = re.fullmatch(r"/bills/([0-9]{1,18})(/events)?", url.path)
        if self.command == "GET" and found:
            number = int(found[1])
            return 200, self.ledger.evidence(number, query.get("after", "")) if found[2] else self.ledger.bill(number)
        raise Refused(404, "not_found")

    def handle_request(self) -> None:
        try:
            status, body = self.answer()
        except Refused as refused:
            status, body = refused.status, refused.body
        except UnicodeError:
            status, body = 400, {"error": "invalid_text"}
        except sqlite3.Error:
            status, body = 503, {"error": "storage_unavailable"}
        raw = dump(body).encode()
        self.close_connection = True  # A refused request may have an unread body.
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = handle_request

    def log_message(self, fmt: str, *args: Any) -> None:
        return


def serve(ledger: Ledger, collector_token: str, owner_token: str, host: str, port: int) -> ThreadingHTTPServer:
    if min(len(collector_token), len(owner_token)) < 16 or collector_token == owner_token:
        raise ValueError("use two different tokens of at least 16 characters")
    bound = type("BoundHandler", (Handler,), {"ledger": ledger, "collector_token": collector_token, "owner_token": owner_token})
    return ThreadingHTTPServer((host, port), bound)


def main() -> None:
    parser = argparse.ArgumentParser(description="Receive usage events and bill them at your prices. Takes no payments.")
    parser.add_argument("--prices", type=Path, required=True, help="JSON price list")
    parser.add_argument("--database", type=Path, required=True, help="SQLite file, created if missing")
    parser.add_argument("--collector-token", type=Path, required=True, help="file with the token the collector sends")
    parser.add_argument("--owner-token", type=Path, required=True, help="file with the token that reads and issues bills")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9792)
    args = parser.parse_args()
    try:
        ledger = Ledger(args.database, load_prices(args.prices.read_text()))
        server = serve(ledger, args.collector_token.read_text().strip(), args.owner_token.read_text().strip(), args.host, args.port)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(2, f"bifurcate-billing: {error}\n")
    server.serve_forever()


if __name__ == "__main__":
    main()
