"""Core ACL evaluation logic for water plants, process zones, and clearance ranks."""

from __future__ import annotations

from typing import Any

from .contracts import AclDenialRecord, PlantRolePolicy

CLEARANCE_RANK: dict[str, int] = {
    "PLANT_OPERATOR": 1,
    "SENIOR_CHEMIST": 2,
    "EMERGENCY_LEAD": 2,
    "CHIEF_AUDITOR": 3,
}


def get_clearance_rank(clearance: str) -> int:
    """Map clearance name to comparable ordinal level."""
    return CLEARANCE_RANK.get(clearance, 0)


def evaluate_sop_access(
    policy: PlantRolePolicy,
    requested_plant_id: str,
    sops: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[AclDenialRecord]]:
    """Prune SOP candidates against plant scope, zone scope, and clearance rank."""
    if requested_plant_id not in policy.allowed_plants:
        denials = [
            AclDenialRecord(
                sop_id=str(sop.get("sop_id", "")),
                plant_id=str(sop.get("plant_id", "")),
                zone_id=str(sop.get("zone_id", "")),
                reason_code="PLANT_ROLE_FORBIDDEN",
                reason_detail=f"角色 {policy.role_id} 无权访问水厂 {requested_plant_id}",
            )
            for sop in sops
        ]
        return [], denials

    allowed: list[dict[str, Any]] = []
    denied: list[AclDenialRecord] = []
    role_rank = get_clearance_rank(policy.clearance)

    for sop in sops:
        sop_id = str(sop.get("sop_id", ""))
        sop_plant = str(sop.get("plant_id", ""))
        sop_zone = str(sop.get("zone_id", ""))
        req_clearance = str(sop.get("required_clearance", "PLANT_OPERATOR"))

        if sop_plant != requested_plant_id:
            denied.append(
                AclDenialRecord(
                    sop_id=sop_id,
                    plant_id=sop_plant,
                    zone_id=sop_zone,
                    reason_code="CROSS_PLANT_ISOLATED",
                    reason_detail=f"跨厂规程 {sop_plant} 已从 {requested_plant_id} 检索空间隔离",
                )
            )
            continue

        if sop_plant not in policy.allowed_plants:
            denied.append(
                AclDenialRecord(
                    sop_id=sop_id,
                    plant_id=sop_plant,
                    zone_id=sop_zone,
                    reason_code="PLANT_ACL_DENIED",
                    reason_detail=f"角色 {policy.role_id} 未授权访问水厂 {sop_plant}",
                )
            )
            continue

        if sop_zone not in policy.allowed_zones:
            denied.append(
                AclDenialRecord(
                    sop_id=sop_id,
                    plant_id=sop_plant,
                    zone_id=sop_zone,
                    reason_code="ZONE_ACL_DENIED",
                    reason_detail=f"角色 {policy.role_id} 仅限车间 {policy.allowed_zones}，拒绝 {sop_zone}",
                )
            )
            continue

        if role_rank < get_clearance_rank(req_clearance):
            denied.append(
                AclDenialRecord(
                    sop_id=sop_id,
                    plant_id=sop_plant,
                    zone_id=sop_zone,
                    reason_code="CLEARANCE_INSUFFICIENT",
                    reason_detail=f"需要权限等级 {req_clearance}，当前角色为 {policy.clearance}",
                )
            )
            continue

        allowed.append(dict(sop))

    return allowed, denied
