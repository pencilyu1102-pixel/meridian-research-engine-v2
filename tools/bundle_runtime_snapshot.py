"""Single-build runtime snapshot for Bundle data and transitive hashing."""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from tools.bundle_data_card_resolver import (
    ResolvedDataCards,
    resolve_bundle_data_cards,
    resolve_safe_artifact_path,
)


@dataclass(frozen=True)
class BundleRuntimeSnapshot:
    """Values produced from one Bundle resolution and one sidecar read."""

    resolved_data_cards: ResolvedDataCards
    industry_hard_fields_raw: bytes
    artifact_hashes: dict[str, str]
    bundle_contract_sha256: str
    bundle_sha256: str

    def load_industry_hard_fields(self) -> dict[str, Any]:
        """Decode the exact industry sidecar bytes captured by this snapshot."""
        payload = json.loads(self.industry_hard_fields_raw.decode("utf-8"))
        if not isinstance(payload, dict):
            raise TypeError("Industry hard fields sidecar JSON must be an object")
        return payload


def _canonical_hash(value: Any) -> str:
    raw = json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _bundle_contract_hash(bundle: Mapping[str, Any]) -> str:
    clean = copy.deepcopy(dict(bundle))
    clean.pop("_bundle_dir", None)
    meta = clean.get("meta")
    if isinstance(meta, dict):
        meta.pop("bundle_sha256", None)
    return _canonical_hash(clean)


def assert_snapshot_matches_bundle(
    bundle: Mapping[str, Any],
    snapshot: BundleRuntimeSnapshot,
) -> None:
    """Fail closed if a Snapshot belongs to a different in-memory Bundle."""
    if _bundle_contract_hash(bundle) != snapshot.bundle_contract_sha256:
        raise ValueError("runtime snapshot does not match bundle")


def build_bundle_runtime_snapshot(bundle: Mapping[str, Any]) -> BundleRuntimeSnapshot:
    """Resolve cards once and capture all transitive runtime inputs."""
    resolved = resolve_bundle_data_cards(bundle)
    artifact_hashes = dict(resolved.artifact_hashes)

    bundle_dir = bundle.get("_bundle_dir")
    if not bundle_dir:
        raise ValueError("bundle is missing runtime _bundle_dir")
    industry = bundle.get("industry_hard_fields", {})
    if not isinstance(industry, Mapping) or not industry.get("path"):
        raise ValueError("bundle industry_hard_fields.path is required")
    industry_path = resolve_safe_artifact_path(str(industry["path"]), bundle_dir)
    industry_raw = industry_path.read_bytes()
    industry_payload = json.loads(industry_raw.decode("utf-8"))
    if not isinstance(industry_payload, dict):
        raise TypeError("Industry hard fields sidecar JSON must be an object")
    artifact_hashes["industry_hard_fields"] = hashlib.sha256(industry_raw).hexdigest()

    contract_sha256 = _bundle_contract_hash(bundle)
    clean = copy.deepcopy(dict(bundle))
    clean.pop("_bundle_dir", None)
    meta = clean.get("meta")
    if isinstance(meta, dict):
        meta.pop("bundle_sha256", None)
    clean["_artifact_hashes"] = dict(artifact_hashes)
    bundle_sha256 = _canonical_hash(clean)
    return BundleRuntimeSnapshot(
        resolved_data_cards=resolved,
        industry_hard_fields_raw=industry_raw,
        artifact_hashes=dict(artifact_hashes),
        bundle_contract_sha256=contract_sha256,
        bundle_sha256=bundle_sha256,
    )
