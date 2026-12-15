"""Verify mapped IDs against a local storage-gitops checkout."""

import json
from pathlib import Path
import sys

rules = json.loads(
    (
        Path(__file__).resolve().parents[1] / "bifurcate_provider/storage.json"
    ).read_text()
)
schemas = {"harbor": "swagger", "rook": "openapi", "rclone": "openapi"}
for provider, name in schemas.items():
    spec = json.loads(
        (Path(sys.argv[1]) / "api" / provider / (name + ".json")).read_text()
    )
    ids = [
        op["operationId"]
        for path in spec["paths"].values()
        for op in path.values()
        if isinstance(op, dict) and "operationId" in op
    ]
    mapped = [
        r["operation"]
        for r in rules
        if r["provider"] == provider and not r["decisions"][0]
    ]
    if provider == "harbor":
        # OCI distribution actions are not Harbor management operationIds.
        for action in ("oci.pull", "oci.push"):
            mapped.remove(action)
    invalid = [op for op in mapped if ids.count(op) != 1]
    if not mapped or invalid:
        raise SystemExit(f"{provider}: missing or ambiguous operations {invalid}")
    print(provider, len(mapped))
