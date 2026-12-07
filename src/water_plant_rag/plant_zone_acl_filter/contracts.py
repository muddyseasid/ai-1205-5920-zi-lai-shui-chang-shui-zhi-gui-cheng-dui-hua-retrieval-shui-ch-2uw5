"""Data contracts for M2 plant_zone_acl_filter."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class AclConfigHashMismatchError(PermissionError):
    """Raised when caller config_hash does not match active SOP registry config_hash."""


@dataclass(frozen=True)
class PlantRolePolicy:
    """Access control specification for a water plant chemist or auditor role."""

    role_id: str
    allowed_plants: tuple[str, ...]
    allowed_zones: tuple[str, ...]
    clearance: str
    can_publish: bool = False

    @classmethod
    def from_dict(cls, role_id: str, data: dict[str, Any]) -> "PlantRolePolicy":
        """Build PlantRolePolicy from policy configuration dictionary."""
        return cls(
            role_id=role_id,
            allowed_plants=tuple(data.get("allowed_plants", ())),
            allowed_zones=tuple(data.get("allowed_zones", ())),
            clearance=str(data.get("clearance", "PLANT_OPERATOR")),
            can_publish=bool(data.get("can_publish", False)),
        )


@dataclass(frozen=True)
class AclDenialRecord:
    """Explicit denial audit record for a pruned SOP candidate."""

    sop_id: str
    plant_id: str
    zone_id: str
    reason_code: str
    reason_detail: str


@dataclass(frozen=True)
class AclFilterDecision:
    """Result of pre-retrieval plant-zone ACL pruning bound to config_hash."""

    role_id: str
    requested_plant_id: str
    config_hash: str
    version_seq: int
    allowed_sops: tuple[dict[str, Any], ...]
    denied_records: tuple[AclDenialRecord, ...]
    cache_hit: bool

    def allowed_sop_ids(self) -> tuple[str, ...]:
        """Return ordered tuple of permitted SOP identifiers."""
        return tuple(str(item["sop_id"]) for item in self.allowed_sops)
