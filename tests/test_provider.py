from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
from uuid import uuid4

import pytest

from bifurcate_provider import (
    Grant,
    Meter,
    Scope,
    authorize,
    delegate,
    delegation_effect,
)


scope = Scope("harbor", "tenant", uuid4(), "operator", "project/repository")
read = Grant(scope, "resource", "getArtifact", 50, True)
proof = "a" * 64


def check(grant, native=True, protected=False, effect="", **changes):
    authorize(
        replace(grant.scope, **changes),
        grant,
        grant.operation,
        now=10,
        native=native,
        protected=protected,
        effect=effect,
    )


def test_native_scope_and_revocation():
    check(read)
    for args in (
        dict(tenant="other"),
        dict(binding=uuid4()),
        dict(protected=True),
        dict(subject="other"),
        dict(target="other"),
        dict(native=None),
        dict(native=False),
        dict(native=1),
        dict(provider="rook"),
    ):
        with pytest.raises(PermissionError):
            check(read, **args)
    for grant in (
        replace(read, enabled=False),
        replace(read, expires=10),
        replace(read, operation="unknown"),
        replace(read, plane="account"),
    ):
        with pytest.raises(PermissionError):
            check(grant)


@pytest.mark.parametrize(
    "provider,op,plane",
    [
        ("harbor", "setUserSysAdmin", "root"),
        ("harbor", "deleteUser", "account"),
        ("harbor", "updateUserPassword", "root"),
        ("harbor", "RefreshSec", "root"),
        ("rook", "patchCephRookIoV1NamespacedCephClient", "root"),
        ("rclone", "callFileOperation", "resource"),
    ],
)
def test_management_never_delegated(provider, op, plane):
    for native in (True, False, None):
        with pytest.raises(PermissionError):
            check(
                Grant(replace(scope, provider=provider), plane, op, 50, True, proof),
                native=native,
                effect=proof,
            )


def test_native_account_and_role_mutations_bind_the_exact_effect():
    for provider, plane, op in [
        ("harbor", "account", "updateUserProfile"),
        ("harbor", "authorization", "updateProjectMember"),
        ("rook", "account", "readCephRookIoV1NamespacedCephObjectStoreUser"),
    ]:
        grant = Grant(replace(scope, provider=provider), plane, op, 50, True, proof)
        check(grant, effect=proof)
        for changes in (
            {"protected": True},
            {"native": False},
            {"native": None},
            {"effect": "b" * 64},
            {"target": "different-account"},
        ):
            with pytest.raises(PermissionError):
                check(grant, **{"effect": proof, **changes})


def test_virtual_account_does_not_override_native_denial():
    rclone = replace(scope, provider="rclone")
    grant = Grant(rclone, "account", "account.disable", 50, True, proof)
    check(grant, native=None, effect=proof)
    with pytest.raises(PermissionError):
        check(grant, native=False, effect=proof)
    check(Grant(rclone, "resource", "downloadFile", 50, True))


def test_separate_authority_and_no_amplification():
    child = replace(read, scope=replace(scope, subject="reader"), expires=30)
    authority = Grant(
        scope, "authorization", "grant", 40, True, delegation_effect(child)
    )

    def share(c=child, a=authority):
        delegate(read, a, c, now=10, protected=False, native=True)

    share()
    for c in (
        replace(child, operation="deleteArtifact"),
        replace(child, expires=45),
        replace(child, scope=replace(scope, subject="other")),
        replace(child, scope=replace(child.scope, binding=uuid4())),
    ):
        with pytest.raises(PermissionError):
            share(c)
    for a in (read, replace(authority, enabled=False), replace(authority, expires=29)):
        with pytest.raises(PermissionError):
            share(a=a)


def test_usage_and_replay():
    m = Meter(
        uuid4(), uuid4(), uuid4(), uuid4(), uuid4(), "asset", "app.transfer", "GiB"
    )
    q = dict(
        id=str(m.quota),
        model_id=str(m.model),
        consumer_account=str(m.consumer),
        resource_ref=m.resource,
        allow_provider=True,
    )
    model = dict(
        id=str(m.model),
        owner_account=str(m.provider),
        meter=m.meter,
        measurement_unit=m.unit,
        quota_resource=m.resource,
    )
    start = datetime.now(timezone.utc) - timedelta(minutes=5)
    observation = dict(
        binding=m.binding,
        event="delivery-1",
        quantity="9007199254740993.000000001",
        start=start,
        end=start + timedelta(minutes=1),
        evidence_sha256=proof,
    )
    receipt_id = str(uuid4())
    calls = []

    def rpc(name, **args):
        if name == "bifurcate_quota_read":
            return q
        if name == "bifurcate_model_read":
            return model
        assert name == "bifurcate_measurement_record"
        calls.append(args)
        return dict(
            id=receipt_id,
            quota_id=str(m.quota),
            event_id=args["p_event_id"],
            evidence_sha256=proof,
        )

    assert m.record(rpc, **observation) == m.record(rpc, **observation) == receipt_id
    assert calls[0] == calls[1] and calls[0]["p_quantity"] == observation["quantity"]
    for field in ("meter", "unit", "resource", "model", "consumer", "provider"):
        with pytest.raises(PermissionError):
            replace(m, **{field: uuid4()}).record(rpc, **observation)
    q["allow_provider"] = False
    with pytest.raises(PermissionError):
        m.record(rpc, **observation)
    assert len(calls) == 2
    client = Mock()
    for changes in (
        dict(quantity="0"),
        dict(quantity="1e3"),
        dict(quantity="1.0000000001"),
        dict(binding=uuid4()),
        dict(end=start),
        dict(evidence_sha256="raw"),
    ):
        with pytest.raises(ValueError):
            m.record(client, **{**observation, **changes})
    client.assert_not_called()


def test_lean_table():
    import json
    import shutil
    import subprocess
    from importlib.resources import files
    from pathlib import Path

    table = json.loads(files("bifurcate_provider").joinpath("storage.json").read_text())
    assert all(
        r["decisions"] in ([False, False, True], [True, False, False], [False] * 3)
        for r in table
    )
    assert all(not any(r["decisions"]) for r in table if r["plane"] == "root")
    if not shutil.which("lean"):
        return
    source = Path(__file__).resolve().parents[1] / "formal/Storage.lean"
    generated = subprocess.check_output(
        [
            "lean",
            "+leanprover/lean4:v4.19.0",
            "-DwarningAsError=true",
            "--run",
            str(source),
        ]
    )
    assert json.loads(generated) == table
