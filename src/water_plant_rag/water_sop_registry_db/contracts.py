"""Data contracts for M6 water_sop_registry_db."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class SopNotFoundError(KeyError):
    """Raised when a target sop_id or revision does not exist in registry."""


@dataclass(frozen=True)
class SopRegistryConfig:
    """Configuration parameters for initializing or seeding the SOP WAL registry."""

    seed_sops_path: str = "sample_data/water_plant_sops.json"
    enforce_overlap_check: bool = True


@dataclass(frozen=True)
class SopConfigSnapshot:
    """Active SOP library state paired with canonical config_hash and version_seq."""

    config_hash: str
    version_seq: int
    updated_at: str
    sop_count: int
    sops: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class SopMutationResult:
    """Result returned by publish, deprecate, or rollback with broadcast targets."""

    action: str
    sop_id: str
    old_revision: int
    new_revision: int
    status: str
    old_config_hash: str
    new_config_hash: str
    version_seq: int
    broadcast_modules: tuple[str, ...]
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize mutation result to JSON-safe dictionary."""
        return {
            "action": self.action,
            "sop_id": self.sop_id,
            "old_revision": self.old_revision,
            "new_revision": self.new_revision,
            "status": self.status,
            "old_config_hash": self.old_config_hash,
            "new_config_hash": self.new_config_hash,
            "version_seq": self.version_seq,
            "broadcast_modules": list(self.broadcast_modules),
            "updated_at": self.updated_at,
        }
