from dataclasses import replace
from uuid import UUID

import pytest

from bifurcate_provider import Scope, Grant, authorize
from bifurcate_provider.harbor import Binding, RepositoryAccess, authorize_repository


def request(action="push"):
    registry, repo = "registry.example", "team/service"
    scope = Scope(
        "harbor",
        "team",
        UUID(int=7),
        "workflow:release:run-42",
        f"https://{registry}/{repo}",
    )
    return dict(
        scope=scope,
        grant=Grant(scope, "resource", "oci." + action, 90, True),
        action=action,
        registry=registry,
        repository=repo,
        project_id=27,
        now=40,
        protected=False,
        instance=dict(
            metadata=dict(uid="instance", generation=3),
            spec=dict(
                serviceClass="registry.harbor.v1",
                tenantRef="team",
                plan="build-push",
                parameters=dict(project="team"),
                lifecycle="Requested",
            ),
            status=dict(
                phase="Ready",
                observedGeneration=3,
                access=dict(
                    credentialVerified=True,
                    robotCredentialRef="opaque",
                    robotId=81,
                    project="team",
                ),
            ),
        ),
        bindings=[Binding(scope, "instance", 27, 81, 70, action)],
        robot=dict(
            id=81,
            level="project",
            disable=False,
            expires_at=100,
            permissions=[
                dict(
                    kind="project",
                    namespace="team",
                    access=[
                        dict(resource="repository", action=a, effect="allow")
                        for a in ["list", "pull", "push"]
                    ],
                )
            ],
        ),
        access=RepositoryAccess(registry, repo, 81, action, 60, True),
    )


@pytest.mark.parametrize("action", ["push", "pull"])
def test_verified_request(action):
    r = request(action)
    assert authorize_repository(**r) is None
    with pytest.raises(PermissionError):
        authorize(
            r["scope"],
            r["grant"],
            "oci." + action,
            now=40,
            native=True,
            protected=False,
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("instance.status.phase", "Failed"),
        ("instance.status.observedGeneration", 2),
        ("instance.spec.plan", "pull"),
        ("instance.spec.tenantRef", "other"),
        ("instance.status.access.robotId", 1),
        ("instance.status.access.credentialVerified", False),
        ("instance.metadata.uid", "replacement"),
        ("bindings", []),
        ("project_id", 28),
        ("robot.disable", True),
        ("robot.expires_at", 40),
        ("robot.id", 82),
        ("robot.permissions", []),
        ("protected", True),
        ("access", None),
        ("now", 60),
        ("repository", "team/other"),
        ("registry", "other.example"),
        ("action", "delete"),
    ],
)
def test_fail_closed(field, value):
    r = request()
    target = r
    *keys, last = field.split(".")
    for key in keys:
        target = target[key]
    target[last] = value
    with pytest.raises(PermissionError):
        authorize_repository(**r)


def test_same_robot_is_not_same_authority():
    r = request()
    for change in [
        dict(access=replace(r["access"], allowed=False)),
        dict(access=replace(r["access"], repository="team/other")),
        dict(access=replace(r["access"], action="pull")),
        dict(access=replace(r["access"], robot_id=42)),
        dict(bindings=r["bindings"] * 2),
        dict(bindings=[replace(r["bindings"][0], action="pull")]),
        dict(grant=replace(r["grant"], enabled=False)),
        dict(grant=replace(r["grant"], operation="oci.pull")),
        dict(scope=replace(r["scope"], subject="other")),
    ]:
        with pytest.raises(PermissionError):
            authorize_repository(**(r | change))
    for effect in ["deny", "unknown", None]:
        r["robot"]["permissions"][0]["access"][-1]["effect"] = effect
        with pytest.raises(PermissionError):
            authorize_repository(**r)
