import json
from pathlib import Path

import bifurcate_collector as collector

SCHEMA = json.loads((Path(__file__).parents[1] / "docs/protocol/usage-event.schema.json").read_text())


def test_collector_events_match_the_published_format():
    event = collector.usage_event("t", "app-1", "compute", "usage.requests", 2, "request", 0, 60, {}, 1.5, True)
    assert set(SCHEMA["required"]) <= set(event) <= set(SCHEMA["properties"])
    kinds = {"string": str, "number": (int, float), "object": dict, "boolean": bool}
    for name, value in event.items():
        assert isinstance(value, kinds[SCHEMA["properties"][name]["type"]]), name
