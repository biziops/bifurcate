"""Resolve a server-bound Harbor project robot for one OCI repository action."""

from dataclasses import dataclass
import re

from . import Grant, Scope, _authorize


@dataclass(frozen=True)
class Binding:
    """Trusted resolver output. A binding belongs to one execution subject."""

    scope: Scope
    instance: str
    project_id: int
    robot_id: int
    expires: int
    action: str


@dataclass(frozen=True)
class RepositoryAccess:
    """Verified claim projected from the executing robot, never a raw token."""

    registry: str
    repository: str
    robot_id: int
    action: str
    expires: int
    allowed: bool


def _require(value):
    if value is not True:
        raise PermissionError("unresolved Harbor permission")


def _positive(n):
    return type(n) is int and n > 0


def _robot_allows(robot, project, action, now):
    _require(robot.get("disable") is False and robot.get("level") == "project")
    end = robot.get("expires_at")
    _require(type(end) is int and (end == -1 or end > now))
    rules = robot.get("permissions")
    _require(isinstance(rules, list) and len(rules) == 1)
    rule = rules[0]
    _require(rule["kind"] == "project" and rule["namespace"] == project)
    _require(isinstance(rule["access"], list))
    matches = 0
    for entry in rule["access"]:
        _require(entry["effect"] == "allow")
        _require(entry["resource"] != "*" and entry["action"] != "*")
        if entry["resource"] == "repository" and entry["action"] == action:
            matches += 1
    _require(matches == 1)


def authorize_repository(
    scope: Scope,
    grant: Grant,
    action: str,
    *,
    registry: str,
    repository: str,
    project_id: int,
    instance: dict,
    bindings: list[Binding],
    robot: dict,
    access: RepositoryAccess | None,
    now: int,
    protected: bool,
) -> None:
    """Check a single request against fresh trusted snapshots. Returns no credentials."""
    try:
        _require(type(now) is int and now >= 0 and action in ("pull", "push"))
        _require(scope.provider == "harbor" and protected is False)
        _require(bool(re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", registry)))
        _require(
            bool(
                re.fullmatch(
                    r"[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+",
                    repository,
                )
            )
        )
        project = repository.split("/", 1)[0]
        _require(scope.target == f"https://{registry}/{repository}")
        spec, meta, status = instance["spec"], instance["metadata"], instance["status"]
        _require(
            spec["serviceClass"] == "registry.harbor.v1"
            and spec["tenantRef"] == scope.tenant
        )
        _require(
            spec["parameters"]["project"] == project
            and spec["lifecycle"] == "Requested"
        )
        _require(
            spec["plan"] == "build-push"
            or (spec["plan"] == "pull" and action == "pull")
        )
        _require(status["phase"] == "Ready" and _positive(meta["generation"]))
        _require(
            _positive(status["observedGeneration"])
            and status["observedGeneration"] == meta["generation"]
        )
        _require(len(bindings) == 1)
        link = bindings[0]
        _require(link.action == action)
        _require(link.scope == scope and _positive(link.expires) and now < link.expires)
        _require(
            isinstance(meta["uid"], str)
            and bool(meta["uid"])
            and meta["uid"] == link.instance
        )
        _require(
            _positive(project_id)
            and _positive(link.project_id)
            and project_id == link.project_id
        )
        state = status["access"]
        _require(state["credentialVerified"] is True and state["project"] == project)
        _require(
            isinstance(state["robotCredentialRef"], str)
            and bool(state["robotCredentialRef"])
        )
        _require(
            access is not None
            and access.allowed is True
            and _positive(access.expires)
            and now < access.expires
        )
        ids = (state["robotId"], robot["id"], link.robot_id, access.robot_id)
        _require(all(map(_positive, ids)) and len(set(ids)) == 1)
        _require(
            (access.registry, access.repository, access.action)
            == (registry, repository, action)
        )
        _robot_allows(robot, project, action, now)
        _authorize(
            scope, grant, "oci." + action, now=now, native=True, protected=protected
        )
    except (AttributeError, KeyError, TypeError, IndexError, ValueError):
        raise PermissionError("invalid Harbor evidence") from None
