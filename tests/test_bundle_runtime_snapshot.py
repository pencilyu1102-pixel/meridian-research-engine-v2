"""Contract tests for the single-build BundleRuntimeSnapshot."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from tools import bundle_data_card_resolver as resolver
from tools.bundle_runtime_snapshot import build_bundle_runtime_snapshot

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "examples" / "full_chain_sample"
CANONICAL = SAMPLE / "synthetic_data_cards.json"


def _official_bundle() -> dict:
    bundle = json.loads((SAMPLE / "research_bundle.json").read_text(encoding="utf-8"))
    bundle["_bundle_dir"] = str(SAMPLE)
    return bundle


def _copy_bundle(tmp_path: Path) -> dict:
    for name in (
        "research_bundle.json",
        "synthetic_source_records.json",
        "synthetic_fetch_manifest.json",
        "synthetic_data_cards.json",
        "synthetic_industry_fields.json",
    ):
        shutil.copy(SAMPLE / name, tmp_path / name)
    bundle = json.loads((tmp_path / "research_bundle.json").read_text(encoding="utf-8"))
    bundle["_bundle_dir"] = str(tmp_path)
    return bundle


def _file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_official_snapshot_is_intake_and_parity_oracle_matches():
    bundle = _official_bundle()
    snapshot = build_bundle_runtime_snapshot(bundle)
    golden = json.loads(CANONICAL.read_text(encoding="utf-8"))
    assert bundle["data_cards"]["mode"] == "datasource_intake"
    assert "path" not in bundle["data_cards"]
    assert snapshot.resolved_data_cards.generated_count == 11
    assert list(snapshot.resolved_data_cards.cards) == golden
    assert any(card["can_enter_conclusion"] == "reference_only" for card in snapshot.resolved_data_cards.cards)


def test_official_snapshot_contract_and_artifact_keys_match_bundle():
    from scripts.validate_agent_report import load_bundle

    bundle = load_bundle(SAMPLE / "research_bundle.json")
    snapshot = build_bundle_runtime_snapshot(bundle)
    assert set(snapshot.artifact_hashes) == {
        "data_card_records",
        "data_card_manifest",
        "generated_data_cards",
        "industry_hard_fields",
    }
    assert snapshot.bundle_sha256 == bundle["meta"]["bundle_sha256"]
    assert "_bundle_dir" not in json.loads((SAMPLE / "research_bundle.json").read_text())


def test_snapshot_captures_industry_bytes_and_hardlock_does_not_read_again(tmp_path, monkeypatch):
    from scripts.validate_agent_report import build_hardlock_from_bundle

    bundle = _copy_bundle(tmp_path)
    industry_path = tmp_path / "synthetic_industry_fields.json"
    snapshot = build_bundle_runtime_snapshot(bundle)
    original_raw = snapshot.industry_hard_fields_raw
    assert hashlib.sha256(original_raw).hexdigest() == snapshot.artifact_hashes["industry_hard_fields"]
    mutated = json.loads(industry_path.read_text())
    mutated["fields"]["mcr_or_mlr"]["present"] = False
    industry_path.write_text(json.dumps(mutated), encoding="utf-8")
    assert snapshot.industry_hard_fields_raw == original_raw

    def fail_read(*_args, **_kwargs):
        raise AssertionError("Hardlock reread industry sidecar")

    monkeypatch.setattr(Path, "read_bytes", fail_read)
    old_verdict = build_hardlock_from_bundle(bundle, snapshot=snapshot)
    assert old_verdict["status"] == "PASS_TEST_ONLY"
    assert snapshot.load_industry_hard_fields()["fields"]["mcr_or_mlr"]["present"] is True


def test_snapshot_contract_guard_fails_closed_without_resolver(tmp_path, monkeypatch):
    from scripts.validate_agent_report import (
        build_hardlock_from_bundle,
        check_binding,
        compute_artifact_hashes,
        compute_bundle_hash,
    )

    path_a = tmp_path / "a"
    path_b = tmp_path / "b"
    path_a.mkdir()
    path_b.mkdir()
    bundle_a = _copy_bundle(path_a)
    bundle_b = _copy_bundle(path_b)
    snapshot_b = build_bundle_runtime_snapshot(bundle_b)
    bundle_a["meta"]["symbol"] = "DIFFERENT"
    monkeypatch.setattr(
        "tools.bundle_runtime_snapshot.resolve_bundle_data_cards",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("resolver called")),
    )
    with pytest.raises(ValueError, match="does not match bundle"):
        compute_artifact_hashes(bundle_a, snapshot=snapshot_b)
    with pytest.raises(ValueError, match="does not match bundle"):
        compute_bundle_hash(bundle_a, snapshot=snapshot_b)
    with pytest.raises(ValueError, match="does not match bundle"):
        check_binding({}, bundle_a, snapshot=snapshot_b)
    with pytest.raises(ValueError, match="does not match bundle"):
        build_hardlock_from_bundle(bundle_a, snapshot=snapshot_b)


def test_snapshot_resolves_once_and_does_not_mutate_bundle(monkeypatch):
    bundle = _official_bundle()
    before = copy.deepcopy(bundle)
    calls = {"resolver": 0, "generator": 0, "runner": 0}
    original_resolve = resolver.resolve_bundle_data_cards
    original_generate = resolver.generate_datasource_cards
    original_run_batch = resolver.run_batch

    def counted_resolve(value):
        calls["resolver"] += 1
        return original_resolve(value)

    def counted_generate(*args, **kwargs):
        calls["generator"] += 1
        return original_generate(*args, **kwargs)

    def counted_run(*args, **kwargs):
        calls["runner"] += 1
        return original_run_batch(*args, **kwargs)

    monkeypatch.setattr("tools.bundle_runtime_snapshot.resolve_bundle_data_cards", counted_resolve)
    monkeypatch.setattr(resolver, "generate_datasource_cards", counted_generate)
    monkeypatch.setattr(resolver, "run_batch", counted_run)
    first = build_bundle_runtime_snapshot(bundle)
    assert calls == {"resolver": 1, "generator": 1, "runner": 3}
    second = build_bundle_runtime_snapshot(bundle)
    assert calls == {"resolver": 2, "generator": 2, "runner": 6}
    assert bundle == before
    assert first.bundle_sha256 == second.bundle_sha256
    assert first.artifact_hashes == second.artifact_hashes
    assert first.artifact_hashes is not second.artifact_hashes


def test_snapshot_hash_changes_for_records_and_industry_but_not_golden_fixture(tmp_path):
    bundle = _copy_bundle(tmp_path)
    first = build_bundle_runtime_snapshot(bundle)
    records = json.loads((tmp_path / "synthetic_source_records.json").read_text())
    records[0]["value"] = "changed"
    (tmp_path / "synthetic_source_records.json").write_text(json.dumps(records), encoding="utf-8")
    changed_records = build_bundle_runtime_snapshot(bundle)
    assert changed_records.artifact_hashes["data_card_records"] != first.artifact_hashes["data_card_records"]
    assert changed_records.bundle_sha256 != first.bundle_sha256

    (tmp_path / "synthetic_source_records.json").write_bytes((SAMPLE / "synthetic_source_records.json").read_bytes())
    before_golden = _file_sha(CANONICAL)
    (tmp_path / "synthetic_data_cards.json").write_text("changed golden fixture", encoding="utf-8")
    assert build_bundle_runtime_snapshot(bundle).bundle_sha256 == first.bundle_sha256
    assert _file_sha(CANONICAL) == before_golden

    industry = json.loads((tmp_path / "synthetic_industry_fields.json").read_text())
    industry["fields"]["mcr_or_mlr"]["notes"] = "changed"
    (tmp_path / "synthetic_industry_fields.json").write_text(json.dumps(industry), encoding="utf-8")
    assert build_bundle_runtime_snapshot(bundle).bundle_sha256 != first.bundle_sha256


def test_manifest_reformat_changes_raw_and_bundle_hash_but_not_generated_cards(tmp_path):
    bundle = _copy_bundle(tmp_path)
    first = build_bundle_runtime_snapshot(bundle)
    manifest = json.loads((tmp_path / "synthetic_fetch_manifest.json").read_text())
    (tmp_path / "synthetic_fetch_manifest.json").write_text(json.dumps(manifest, indent=4), encoding="utf-8")
    second = build_bundle_runtime_snapshot(bundle)
    assert second.artifact_hashes["data_card_manifest"] != first.artifact_hashes["data_card_manifest"]
    assert second.artifact_hashes["generated_data_cards"] == first.artifact_hashes["generated_data_cards"]
    assert second.bundle_sha256 != first.bundle_sha256


@pytest.mark.parametrize("field", ["records_path", "manifest_path"])
def test_intake_path_fail_closed(tmp_path, field):
    bundle = _copy_bundle(tmp_path)
    bundle["data_cards"][field] = "../../../etc/passwd"
    with pytest.raises(ValueError, match="escapes"):
        build_bundle_runtime_snapshot(bundle)


def test_missing_intake_artifact_fails_closed(tmp_path):
    bundle = _copy_bundle(tmp_path)
    (tmp_path / "synthetic_source_records.json").unlink()
    with pytest.raises(FileNotFoundError):
        build_bundle_runtime_snapshot(bundle)
