"""Provider-side checks. All bindings and grants come from trusted resolvers."""

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from importlib.resources import files
import json
import re
from typing import Callable
from uuid import UUID


def _rules():
    result = {}
    for row in json.loads(files(__package__).joinpath("storage.json").read_text()):
        key = row["provider"], row["operation"]
        if key in result:
            raise ValueError("duplicate storage operation")
        result[key] = row
    return result


_RULES = _rules()


@dataclass(frozen=True)
class Scope:
    provider: str
    tenant: str
    binding: UUID
    subject: str
    target: str


@dataclass(frozen=True)
class Grant:
    scope: Scope
    plane: str
    operation: str
    expires: int
    enabled: bool
    # Digest of the complete resolved mutation, including recipient and rights.
    effect: str = ""


def authorize(
    scope: Scope,
    grant: Grant,
    operation: str,
    *,
    now: int,
    native: bool | None,
    protected: bool,
    effect: str = "",
) -> None:
    """Check one resolved operation; never retry a native refusal as a virtual grant."""
    if operation in ("oci.pull", "oci.push"):
        raise PermissionError("use harbor.authorize_repository for OCI actions")
    _authorize(scope, grant, operation, now=now, native=native, protected=protected, effect=effect)


def _authorize(scope, grant, operation, *, now, native, protected, effect=""):
    rule = _RULES.get((scope.provider, operation))
    if (
        not rule
        or protected is not False
        or grant.enabled is not True
        or not scope.subject
        or not scope.tenant
        or not scope.target
        or not isinstance(scope.binding, UUID)
        or not scope.binding.int
        or scope != grant.scope
        or type(now) is not int
        or type(grant.expires) is not int
        or not 0 <= now < grant.expires
        or grant.operation != operation
        or grant.plane != rule["plane"]
        or effect != grant.effect
        or (
            rule["plane"] in ("account", "authorization")
            and not re.fullmatch("[0-9a-f]{64}", effect)
        )
    ):
        raise PermissionError("storage grant mismatch")
    # Index order is fixed by Storage.exportRule. An unknown native result is
    # never equivalent to an operation intentionally handled by Bifurcate.
    if native is not None and type(native) is not bool:
        raise PermissionError("invalid native decision")
    if not rule["decisions"][0 if native is None else 1 + int(native)]:
        raise PermissionError("storage operation denied")


def delegation_effect(child: Grant) -> str:
    fields = [
        child.scope.subject,
        child.plane,
        child.operation,
        child.effect,
        child.expires,
    ]
    return sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def delegate(
    parent: Grant,
    authority: Grant,
    child: Grant,
    *,
    now: int,
    protected: bool,
    native: bool | None,
) -> None:
    """Require both grant authority and the right being shared."""
    a, b = parent.scope, child.scope
    if (
        parent.plane == "authorization"
        or not b.subject
        or (a.provider, a.tenant, a.binding, a.target)
        != (b.provider, b.tenant, b.binding, b.target)
        or child.plane != parent.plane
        or child.operation != parent.operation
        or child.effect != parent.effect
        or child.enabled is not True
        or type(child.expires) is not int
        or not now < child.expires <= min(parent.expires, authority.expires)
    ):
        raise PermissionError("delegation would expand access")
    authorize(
        a,
        parent,
        parent.operation,
        now=now,
        native=native,
        protected=protected,
        effect=parent.effect,
    )
    authorize(
        a,
        authority,
        "grant",
        now=now,
        native=None,
        protected=protected,
        effect=delegation_effect(child),
    )


@dataclass(frozen=True)
class Meter:
    """Server-resolved subscription. Never derive this binding from a usage report."""

    binding: UUID
    quota: UUID
    model: UUID
    consumer: UUID
    provider: UUID
    resource: str
    meter: str
    unit: str

    def record(
        self,
        rpc: Callable,
        *,
        binding: UUID,
        event: str,
        quantity: str,
        start: datetime,
        end: datetime,
        evidence_sha256: str,
    ) -> str:
        """Record verified usage only. The ledger owns rating and settlement."""
        if (
            binding != self.binding
            or not isinstance(binding, UUID)
            or not binding.int
            or not isinstance(quantity, str)
            or not re.fullmatch(r"[0-9]{1,21}(?:\.[0-9]{1,9})?", quantity)
            or not quantity.strip("0.")
            or not isinstance(event, str)
            or not event.strip()
            or not re.fullmatch("[0-9a-f]{64}", evidence_sha256)
            or start.utcoffset() is None
            or end.utcoffset() is None
            or end <= start
        ):
            raise ValueError("invalid usage observation")
        quota = rpc("bifurcate_quota_read", p_quota=str(self.quota))
        if (
            quota["id"] != str(self.quota)
            or quota["model_id"] != str(self.model)
            or quota["consumer_account"] != str(self.consumer)
            or quota["resource_ref"] != self.resource
            or quota["allow_provider"] is not True
        ):
            raise PermissionError("provider quota mismatch")
        model = rpc("bifurcate_model_read", p_model=str(self.model))
        if (
            model["id"] != str(self.model)
            or model["owner_account"] != str(self.provider)
            or model["meter"] != self.meter
            or model["measurement_unit"] != self.unit
            or model.get("quota_resource", self.resource) != self.resource
        ):
            raise PermissionError("provider tariff mismatch")
        # Keep the event key independent of mutable quantities and evidence.
        key = sha256((str(binding) + "/" + event).encode()).hexdigest()
        receipt = rpc(
            "bifurcate_measurement_record",
            p_quota=str(self.quota),
            p_event_id=key,
            p_quantity=quantity,
            p_start=start.isoformat(),
            p_end=end.isoformat(),
            p_evidence_sha256=evidence_sha256,
        )
        if (
            receipt["quota_id"] != str(self.quota)
            or receipt["event_id"] != key
            or receipt["evidence_sha256"] != evidence_sha256
        ):
            raise ValueError("mismatched measurement receipt")
        return str(UUID(receipt["id"]))
