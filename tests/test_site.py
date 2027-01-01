"""The pages in docs/ are current, and every link inside the site leads somewhere."""
import json
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path

import bifurcate_collector as collector

ROOT = Path(__file__).parents[1]
DOCS = ROOT / "docs"


def test_pages_are_built_from_the_current_source():
    done = subprocess.run([sys.executable, ROOT / "site/build.py", "--check"], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_links_inside_the_site_resolve():
    for page in DOCS.rglob("*.html"):
        text = page.read_text()
        assert "{{" not in text and " || " not in text, page
        for target in re.findall(r'(?:href|src)="([^"]+)"', text):
            path, _, anchor = target.partition("#")
            if "://" in path:
                continue
            path = path.split("?")[0]
            file = DOCS / path[1:] if path else page
            if file.is_dir():
                file /= "index.html"
            assert file.exists(), (page, target)
            assert not anchor or f'id="{anchor}"' in file.read_text(), (page, target)
    for icon in re.findall(r"url\((/[^)]+)\)", (DOCS / "site.css").read_text()):
        assert (DOCS / icon[1:]).exists(), icon


def test_the_example_on_the_home_page_is_what_the_collector_does():
    shown = json.loads((ROOT / "site/example-event.json").read_text())
    start, end = (int(datetime.fromisoformat(shown[k].replace("Z", "+00:00")).timestamp()) for k in ("periodStart", "periodEnd"))
    event = collector.usage_event(shown["tenantRef"], shown["resourceRef"], "compute", shown["meter"], 2 * (end - start),
                                  shown["unit"], start, end, shown["dimensions"])
    assert event == shown
    assert collector.occupancy_allowed(shown, {"enabled": True, "url": "x", "allowedTenants": [shown["tenantRef"]]})
    total = 60 * shown["quantity"]
    amount, _, _ = collector.price({"pricing": {"enabled": True}}, {"pricePerBillingUnit": 0.20, "billingUnitSize": 3600}, total)
    home = (DOCS / "index.html").read_text()
    assert f">{total:,} core-s<" in home and f">${amount:.2f}<" in home


def test_openapi_covers_the_collector(monkeypatch):
    monkeypatch.setenv("BIFURCATE_HEALTH_ONLY", "0")
    monkeypatch.setattr(collector, "load_config", dict)
    for file in ("docs/api/openapi.json", "zh/docs/api/openapi.json"):
        text = (DOCS / file).read_text()
        assert "{{" not in text and " || " not in text
    doc = json.loads((DOCS / "docs/api/openapi.json").read_text())
    paths = {path: item["get"] for path, item in doc["paths"].items() if "servers" not in item}
    handled = set(re.findall(r'parsed\.path == "([^"]+)"', (ROOT / "bifurcate_collector.py").read_text()))
    assert set(paths) == handled
    names = paths["/api/v1/browser/query"]["parameters"][0]["schema"]["enum"]
    assert set(names) == collector.BROWSER_METRICS
    server = ThreadingHTTPServer(("127.0.0.1", 0), collector.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        for path, operation in paths.items():
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}{path}") as response:
                    status, kind = response.status, response.headers.get_content_type()
            except urllib.error.HTTPError as error:
                status, kind = error.code, None
            answer = operation["responses"][str(status)]
            assert kind is None or kind in answer["content"], path
    finally:
        server.shutdown()
        server.server_close()
