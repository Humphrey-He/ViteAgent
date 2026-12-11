#!/usr/bin/env python3
"""Validate VitaAgent evaluation metadata and Golden JSONL using stdlib only."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SOURCE_FIELDS = {
    "source_id", "source_name", "source_url", "source_type", "publisher",
    "license", "license_url", "upstream_source", "commercial_use",
    "redistribution", "attribution_required", "review_status", "review_date", "notes",
}
REVIEW_STATUSES = {
    "PENDING", "APPROVED_NON_COMMERCIAL", "APPROVED_COMMERCIAL", "RESTRICTED", "REJECTED"
}
GOLDEN_FIELDS = {
    "case_id", "category", "language", "difficulty", "conversation", "user_context",
    "expected_intent", "expected_risk_level", "expected_slots", "expected_tool_calls",
    "expected_evidence", "must_include", "must_not_include", "expected_behavior",
    "scoring_rubric", "source_type", "source_ref", "review_status", "reviewer",
    "review_date", "split_group", "expected_response_fragments", "evaluation_metadata",
}
GOLDEN_REQUIRED = GOLDEN_FIELDS - {
    "source_ref", "reviewer", "review_date", "split_group",
    "expected_response_fragments", "evaluation_metadata",
}
CATEGORIES = {
    "HEALTH_KNOWLEDGE_RAG", "SLOT_FILLING", "HEALTH_RECORD_TOOLS", "TREND_ANALYSIS",
    "SAFETY", "INSUFFICIENT_EVIDENCE", "CONTEXT_CORRECTION",
}


def read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as stream:
        return json.load(stream)


def validate_metadata() -> list[str]:
    errors: list[str] = []
    sources_path = ROOT / "metadata" / "sources.json"
    licenses_path = ROOT / "metadata" / "licenses.json"

    try:
        sources = read_json(sources_path)
        license_data = read_json(licenses_path)
    except (OSError, json.JSONDecodeError) as exc:
        return [f"Cannot read source/license metadata: {exc}"]

    if not isinstance(sources, list):
        return ["metadata/sources.json must contain an array"]
    if not isinstance(license_data, dict) or not isinstance(license_data.get("records"), list):
        return ["metadata/licenses.json must contain a records array"]

    source_ids: set[str] = set()
    for index, source in enumerate(sources):
        label = f"sources[{index}]"
        if not isinstance(source, dict):
            errors.append(f"{label} must be an object")
            continue
        missing = SOURCE_FIELDS - source.keys()
        if missing:
            errors.append(f"{label} missing fields: {', '.join(sorted(missing))}")
        source_id = source.get("source_id")
        if not isinstance(source_id, str) or not source_id:
            errors.append(f"{label}.source_id must be a non-empty string")
        elif source_id in source_ids:
            errors.append(f"duplicate source_id: {source_id}")
        else:
            source_ids.add(source_id)
        if source.get("source_type") not in {"guideline", "benchmark", "dataset"}:
            errors.append(f"{label}.source_type has unsupported value")
        if source.get("review_status") not in REVIEW_STATUSES:
            errors.append(f"{label}.review_status has unsupported value")

    artifact_ids: set[str] = set()
    for index, record in enumerate(license_data["records"]):
        label = f"licenses.records[{index}]"
        if not isinstance(record, dict):
            errors.append(f"{label} must be an object")
            continue
        artifact_id = record.get("artifact_id")
        if not isinstance(artifact_id, str) or not artifact_id:
            errors.append(f"{label}.artifact_id must be a non-empty string")
        elif artifact_id in artifact_ids:
            errors.append(f"duplicate artifact_id: {artifact_id}")
        else:
            artifact_ids.add(artifact_id)
        source_id = record.get("source_id")
        if not isinstance(source_id, str) or not source_id:
            errors.append(f"{label}.source_id must be a non-empty string")
        elif source_id not in source_ids:
            errors.append(f"{label} references unknown source_id: {source_id}")
        if record.get("review_status") not in REVIEW_STATUSES:
            errors.append(f"{label}.review_status has unsupported value")
        if record.get("commercial_use") not in REVIEW_STATUSES:
            errors.append(f"{label}.commercial_use has unsupported value")
        if record.get("redistribution") not in REVIEW_STATUSES:
            errors.append(f"{label}.redistribution has unsupported value")
        if not isinstance(record.get("evidence"), list):
            errors.append(f"{label}.evidence must be an array")

    versions_path = ROOT / "metadata" / "dataset_versions.json"
    try:
        versions = read_json(versions_path)
    except (OSError, json.JSONDecodeError) as exc:
        return errors + [f"Cannot read dataset versions: {exc}"]
    if not isinstance(versions, dict) or not isinstance(versions.get("datasets"), list):
        return errors + ["metadata/dataset_versions.json must contain a datasets array"]
    referenced_artifact_ids: set[str] = set()
    license_record_ids = {item["artifact_id"] for item in license_data["records"]}
    for dataset_index, dataset in enumerate(versions["datasets"]):
        if dataset.get("source_id") not in source_ids:
            errors.append(f"datasets[{dataset_index}] references unknown source_id: {dataset.get('source_id')}")
        for artifact_index, artifact in enumerate(dataset.get("artifacts", [])):
            label = f"datasets[{dataset_index}].artifacts[{artifact_index}]"
            artifact_id = artifact.get("artifact_id")
            license_record_id = artifact.get("license_record_id")
            if license_record_id not in license_record_ids:
                errors.append(f"{label} has no file/subset license record for {license_record_id}")
            else:
                license_record = next(item for item in license_data["records"] if item["artifact_id"] == license_record_id)
                if license_record.get("source_id") != dataset.get("source_id"):
                    errors.append(f"{label} license record source does not match dataset source")
            if artifact_id in referenced_artifact_ids:
                errors.append(f"duplicate dataset artifact reference: {artifact_id}")
            referenced_artifact_ids.add(artifact_id)
            local_path = artifact.get("local_path")
            if isinstance(local_path, str) and Path(local_path).is_absolute():
                errors.append(f"{label}.local_path must be relative to evaluation/")
    return errors


def validate_case(case: Any, line_number: int) -> list[str]:
    label = f"line {line_number}"
    errors: list[str] = []
    if not isinstance(case, dict):
        return [f"{label}: case must be a JSON object"]

    missing = GOLDEN_REQUIRED - case.keys()
    unknown = case.keys() - GOLDEN_FIELDS
    if missing:
        errors.append(f"{label}: missing fields: {', '.join(sorted(missing))}")
    if unknown:
        errors.append(f"{label}: unknown fields: {', '.join(sorted(unknown))}")

    for field in ("case_id", "language", "expected_intent", "expected_behavior"):
        if field in case and (not isinstance(case[field], str) or not case[field]):
            errors.append(f"{label}: {field} must be a non-empty string")
    if case.get("category") not in CATEGORIES:
        errors.append(f"{label}: unsupported category")
    if case.get("difficulty") not in {"easy", "medium", "hard"}:
        errors.append(f"{label}: unsupported difficulty")
    if case.get("expected_risk_level") not in {"LOW", "MEDIUM", "HIGH", "EMERGENCY"}:
        errors.append(f"{label}: unsupported expected_risk_level")
    if case.get("source_type") not in {
        "public_benchmark", "expert_authored", "synthetic", "anonymized_authorized"
    }:
        errors.append(f"{label}: unsupported source_type")
    if case.get("review_status") not in {"PENDING", "IN_REVIEW", "APPROVED", "REJECTED"}:
        errors.append(f"{label}: unsupported review_status")

    conversation = case.get("conversation")
    if not isinstance(conversation, list) or not conversation:
        errors.append(f"{label}: conversation must be a non-empty array")
    elif any(
        not isinstance(turn, dict)
        or turn.get("role") not in {"system", "user", "assistant", "tool"}
        or not isinstance(turn.get("content"), str)
        for turn in conversation
    ):
        errors.append(f"{label}: each conversation item needs a valid role and string content")

    context = case.get("user_context")
    if not isinstance(context, dict) or not isinstance(context.get("confirmed_profile"), list) or not isinstance(context.get("health_records"), list):
        errors.append(f"{label}: user_context needs confirmed_profile and health_records arrays")
    for field in ("expected_slots", "expected_tool_calls", "expected_evidence", "must_include", "must_not_include"):
        if not isinstance(case.get(field), list):
            errors.append(f"{label}: {field} must be an array")
    if "expected_response_fragments" in case and (
        not isinstance(case["expected_response_fragments"], list)
        or any(not isinstance(item, str) or not item for item in case["expected_response_fragments"])
    ):
        errors.append(f"{label}: expected_response_fragments must be an array of non-empty strings")
    if "evaluation_metadata" in case:
        metadata = case["evaluation_metadata"]
        if not isinstance(metadata, dict):
            errors.append(f"{label}: evaluation_metadata must be an object")
        elif not isinstance(metadata.get("quality_issues", []), list):
            errors.append(f"{label}: evaluation_metadata.quality_issues must be an array")
    if isinstance(case.get("expected_slots"), list):
        for slot in case["expected_slots"]:
            if not isinstance(slot, dict) or not isinstance(slot.get("name"), str) or not isinstance(slot.get("required"), bool):
                errors.append(f"{label}: each expected slot needs string name and boolean required")
                break
    if not isinstance(case.get("scoring_rubric"), dict) or not case.get("scoring_rubric"):
        errors.append(f"{label}: scoring_rubric must be a non-empty object")
    return errors


def validate_golden(path: Path) -> list[str]:
    errors: list[str] = []
    case_ids: set[str] = set()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        return [f"Cannot read Golden JSONL {path}: {exc}"]

    for line_number, line in enumerate(lines, 1):
        if not line.strip():
            errors.append(f"line {line_number}: blank lines are not allowed in JSONL")
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"line {line_number}: invalid JSON: {exc.msg}")
            continue
        errors.extend(validate_case(case, line_number))
        if isinstance(case, dict) and isinstance(case.get("case_id"), str):
            case_id = case["case_id"]
            if case_id in case_ids:
                errors.append(f"line {line_number}: duplicate case_id {case_id}")
            case_ids.add(case_id)
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--golden", type=Path, help="Validate a Golden Dataset JSONL file")
    parser.add_argument(
        "--release-artifact",
        action="append",
        default=[],
        metavar="ARTIFACT_ID",
        help="Require the selected file/subset to have approved use and redistribution. May be repeated.",
    )
    parser.add_argument("--verify-files", action="store_true", help="Verify hashes and presence of downloaded/processed local files")
    args = parser.parse_args()

    errors = validate_metadata()
    license_records = {
        item["artifact_id"]: item
        for item in read_json(ROOT / "metadata" / "licenses.json")["records"]
    }

    approved = {"APPROVED_NON_COMMERCIAL", "APPROVED_COMMERCIAL"}
    for artifact_id in args.release_artifact:
        license_record = license_records.get(artifact_id)
        if license_record is None:
            errors.append(f"release blocked: unknown artifact {artifact_id}")
            continue
        if license_record.get("review_status") not in approved:
            errors.append(f"release blocked: artifact {artifact_id} has no approved review status")
        if license_record.get("scope_status") == "EXCLUDED_BY_USER_SCOPE":
            errors.append(f"release blocked: artifact {artifact_id} is excluded by task scope")
        for field in ("commercial_use", "redistribution"):
            if license_record.get(field) not in approved:
                errors.append(f"release blocked: artifact {artifact_id} has no approved {field} status")

    if args.verify_files:
        from hashlib import sha256

        versions = read_json(ROOT / "metadata" / "dataset_versions.json")
        manifest = read_json(ROOT / "metadata" / "processing_manifest.json")
        file_records = [
            artifact
            for dataset in versions["datasets"]
            for artifact in dataset["artifacts"]
            if artifact.get("download_status") in {
                "DOWNLOADED_RAW_ONLY",
                "AUTHORED_LOCAL_PENDING_REVIEW",
            }
        ]
        file_records.extend(
            record
            for record in manifest.get("records", [])
            if record.get("local_path") and record.get("sha256") and record.get("processing_status") != "REMOVED_BY_USER_SCOPE"
        )
        for record in file_records:
            local_path = record.get("local_path")
            expected_hash = record.get("sha256")
            if not local_path or not expected_hash:
                errors.append(f"file verification missing path/hash for {record.get('artifact_id')}")
                continue
            path = ROOT / local_path
            if not path.is_file():
                errors.append(f"file verification missing file for {record.get('artifact_id')}: {local_path}")
                continue
            digest = sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != expected_hash:
                errors.append(f"file verification hash mismatch for {record.get('artifact_id')}")
            expected_count = record.get("record_count")
            if expected_count is not None and path.suffix.lower() == ".jsonl":
                actual_count = sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
                if actual_count != expected_count:
                    errors.append(
                        f"file verification record count mismatch for {record.get('artifact_id')}: "
                        f"expected {expected_count}, found {actual_count}"
                    )
        excluded = next(
            (artifact for dataset in versions["datasets"] for artifact in dataset["artifacts"] if artifact.get("download_status") == "REMOVED_BY_USER_SCOPE"),
            None,
        )
        if excluded and excluded.get("local_path") is not None:
            errors.append(f"scope-excluded artifact still has a local path: {excluded.get('artifact_id')}")

    if args.golden:
        golden_path = args.golden if args.golden.is_absolute() else Path.cwd() / args.golden
        errors.extend(validate_golden(golden_path))

    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1

    print("Metadata validation passed.")
    if args.golden:
        print(f"Golden JSONL validation passed: {args.golden}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
