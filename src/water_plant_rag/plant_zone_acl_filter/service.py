"""Service facade for M2 plant_zone_acl_filter with config_hash binding."""

from __future__ import annotations

from typing import Any

from .contracts import (
    AclConfigHashMismatchError,
    AclDenialRecord,
    AclFilterDecision,
    PlantRolePolicy,
)
from .zone_acl_guard import evaluate_sop_access


class PlantZoneAclFilterService:
    """Enforces plant-zone ACL pruning and invalidates cached decisions on config_hash updates."""

    def __init__(
        self,
        policies: dict[str, dict[str, Any]],
        initial_config_hash: str = "bootstrap-unversioned",
        version_seq: int = 0,
    ) -> None:
        self._policies: dict[str, PlantRolePolicy] = {
            role_id: PlantRolePolicy.from_dict(role_id, cfg)
            for role_id, cfg in policies.items()
        }
        self._bound_config_hash = initial_config_hash
        self._version_seq = version_seq
        self._decision_cache: dict[tuple[str, str, str, str], AclFilterDecision] = {}

    @property
    def bound_config_hash(self) -> str:
        """Return currently bound SOP library config_hash."""
        return self._bound_config_hash

    @property
    def version_seq(self) -> int:
        """Return monotonically increasing registry broadcast sequence."""
        return self._version_seq

    def bind_config_hash(self, new_config_hash: str, version_seq: int) -> None:
        """Update bound config_hash and purge cached ACL evaluations upon SOP publication/rollback."""
        if new_config_hash != self._bound_config_hash or version_seq != self._version_seq:
            self._bound_config_hash = new_config_hash
            self._version_seq = version_seq
            self._decision_cache.clear()

    def get_policy(self, role_id: str) -> PlantRolePolicy:
        """Retrieve configured role policy or raise KeyError for unknown roles."""
        if role_id not in self._policies:
            raise KeyError(f"Unknown water plant role_id: {role_id}")
        return self._policies[role_id]

    def can_publish(self, role_id: str) -> bool:
        """Check whether the role is authorized to publish or roll back SOP revisions."""
        policy = self._policies.get(role_id)
        return bool(policy and policy.can_publish)

    def filter_sops(
        self,
        role_id: str,
        requested_plant_id: str,
        sops: list[dict[str, Any]],
        expected_config_hash: str | None = None,
        zone_hint: str | None = None,
    ) -> AclFilterDecision:
        """Prune SOP candidates by role plant/zone ACL and verify config_hash freshness."""
        if expected_config_hash is not None and expected_config_hash != self._bound_config_hash:
            raise AclConfigHashMismatchError(
                f"ACL config_hash mismatch: expected={expected_config_hash}, active={self._bound_config_hash}"
            )

        policy = self._policies.get(role_id)
        if policy is None:
            denials = tuple(
                AclDenialRecord(
                    sop_id=str(s.get("sop_id", "")),
                    plant_id=str(s.get("plant_id", "")),
                    zone_id=str(s.get("zone_id", "")),
                    reason_code="UNKNOWN_ROLE",
                    reason_detail=f"未登记角色 {role_id} 禁止访问任何水厂规程",
                )
                for s in sops
            )
            return AclFilterDecision(
                role_id=role_id,
                requested_plant_id=requested_plant_id,
                config_hash=self._bound_config_hash,
                version_seq=self._version_seq,
                allowed_sops=(),
                denied_records=denials,
                cache_hit=False,
            )

        cache_key = (role_id, requested_plant_id, self._bound_config_hash, zone_hint or "")
        cached = self._decision_cache.get(cache_key)
        if cached is not None and len(cached.allowed_sops) + len(cached.denied_records) == len(sops):
            return AclFilterDecision(
                role_id=cached.role_id,
                requested_plant_id=cached.requested_plant_id,
                config_hash=cached.config_hash,
                version_seq=cached.version_seq,
                allowed_sops=cached.allowed_sops,
                denied_records=cached.denied_records,
                cache_hit=True,
            )

        allowed, denied = evaluate_sop_access(policy, requested_plant_id, sops)
        decision = AclFilterDecision(
            role_id=role_id,
            requested_plant_id=requested_plant_id,
            config_hash=self._bound_config_hash,
            version_seq=self._version_seq,
            allowed_sops=tuple(allowed),
            denied_records=tuple(denied),
            cache_hit=False,
        )
        self._decision_cache[cache_key] = decision
        return decision
