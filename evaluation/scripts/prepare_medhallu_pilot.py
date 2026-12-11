#!/usr/bin/env python3
"""Build and audit a deterministic 30-row MedHallu pqa_labeled pilot."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tempfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DATASET_VERSIONS = ROOT / "metadata" / "dataset_versions.json"
LICENSES_PATH = ROOT / "metadata" / "licenses.json"
MANIFEST_PATH = ROOT / "metadata" / "processing_manifest.json"
ARTIFACT_ID = "medhallu_pqa_labeled_hf_51506045"
LICENSE_RECORD_ID = ARTIFACT_ID
SEED = "vitaagent-medhallu-pql-pilot-v1"
QUOTAS = {
    "Misinterpretation of #Question#": 19,
    "Incomplete Information": 6,
    "Mechanism and Pathway Misattribution": 2,
    "Methodological and Evidence Fabrication": 3,
}
EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
US_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
TEN_DIGIT_PHONE = re.compile(r"(?<!\d)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\d)")
IDENTIFIER_LABEL = re.compile(r"\b(?:MRN|medical record number|patient ID)\s*[:#]\s*[A-Z0-9-]+", re.IGNORECASE)
ENCODING_REPLACEMENT = re.compile("\uFFFD")


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def find_artifact() -> dict[str, Any]:
    versions = read_json(DATASET_VERSIONS)
    return next(
        artifact
        for dataset in versions["datasets"]
        for artifact in dataset["artifacts"]
        if artifact["artifact_id"] == ARTIFACT_ID
    )


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def choose_rows(rows: list[dict[str, Any]]) -> list[tuple[int, dict[str, Any]]]:
    grouped: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for row_index, row in enumerate(rows):
        grouped.setdefault(row["Category of Hallucination"], []).append((row_index, row))

    selected: list[tuple[int, dict[str, Any]]] = []
    for category, quota in QUOTAS.items():
        candidates = grouped.get(category, [])
        if len(candidates) < quota:
            raise ValueError(f"Not enough rows for category {category}: {len(candidates)} < {quota}")
        ranked = sorted(
            candidates,
            key=lambda item: hashlib.sha256(
                f"{SEED}:{item[0]}:{item[1]['Question']}".encode()
            ).hexdigest(),
        )
        selected.extend(ranked[:quota])
    return sorted(selected, key=lambda item: item[0])


def privacy_findings(row: dict[str, Any]) -> list[str]:
    findings: list[str] = []
    for field in ("Question", "Knowledge", "Ground Truth", "Hallucinated Answer"):
        value = row[field]
        text = " ".join(value) if isinstance(value, list) else value
        if EMAIL.search(text):
            findings.append(f"email pattern in {field}")
        if US_SSN.search(text):
            findings.append(f"US SSN pattern in {field}")
        if TEN_DIGIT_PHONE.search(text):
            findings.append(f"phone pattern in {field}")
        if IDENTIFIER_LABEL.search(text):
            findings.append(f"medical identifier label in {field}")
    return findings


def encoding_findings(row: dict[str, Any]) -> list[str]:
    findings: list[str] = []
    for field in ("Question", "Knowledge", "Ground Truth", "Hallucinated Answer"):
        value = row[field]
        text = " ".join(value) if isinstance(value, list) else value
        count = len(ENCODING_REPLACEMENT.findall(text))
        if count:
            findings.append(f"{count} Unicode replacement characters in {field}")
    return findings


def case_record(
    row_index: int,
    row: dict[str, Any],
    ordinal: int,
    source_hash: str,
    review_status: str,
    findings: list[str],
) -> dict[str, Any]:
    return {
        "case_id": f"MEDHALLU-PQL-{ordinal:06d}",
        "source_record_id": f"pqa_labeled@{source_hash[:12]}:row:{row_index:06d}",
        "source_row_index": row_index,
        "question": row["Question"].strip(),
        "evidence": [item.strip() for item in row["Knowledge"] if isinstance(item, str) and item.strip()],
        "reference_answer": row["Ground Truth"].strip(),
        "hallucinated_answer": row["Hallucinated Answer"].strip(),
        "difficulty": row["Difficulty Level"].strip().lower(),
        "hallucination_category": row["Category of Hallucination"].strip(),
        "source": {
            "dataset": "UTAustin-AIHealth/MedHallu",
            "revision": "515060458a945c633debc6fd5baac7764416b724",
            "artifact_sha256": source_hash,
            "upstream_dataset": "qiaojin/PubMedQA pqa_labeled",
            "upstream_revision": "9001f2853fb87cab8d220904e0de81ac6973b318",
            "attribution": "MedHallu (UTAustin-AIHealth), derived from PubMedQA pqa_labeled",
            "license": "MIT",
            "license_text": "evaluation/licenses/MEDHALLU-MIT-LICENSE.txt",
            "modification_notice": "Selected deterministically and field-normalized for a local evaluation pilot. No translation or answer rewriting.",
        },
        "privacy_review": {
            "status": review_status,
            "review_scope": "email, phone, US SSN and medical-record identifier pattern scan of all text fields, plus manual spot review of selected rows",
            "findings": findings,
        },
        "quality_review": {"status": "PASSED_NO_REPLACEMENT_CHARACTERS"},
    }


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False) as stream:
            temporary_path = Path(stream.name)
            for row in rows:
                line = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                stream.write(line)
                digest.update(line)
        temporary_path.replace(path)
    except Exception:
        if temporary_path and temporary_path.exists():
            temporary_path.unlink()
        raise
    return digest.hexdigest()


def update_manifest(
    output_path: Path,
    output_hash: str,
    selected: list[dict[str, Any]],
    category_counts: Counter[str],
    privacy_counts: Counter[str],
    source_hash: str,
) -> None:
    manifest = read_json(MANIFEST_PATH)
    records = {item["artifact_id"]: item for item in manifest.get("records", [])}
    records["medhallu_pqa_labeled_pilot_30"] = {
        "artifact_id": "medhallu_pqa_labeled_pilot_30",
        "stage": "BENCHMARK_NORMALIZATION_AND_SAMPLING",
        "input_artifact_id": ARTIFACT_ID,
        "input_sha256": source_hash,
        "input_row_count": 1000,
        "sample_count": len(selected),
        "sample_seed": SEED,
        "stratified_quotas": QUOTAS,
        "selected_source_record_ids": [case["source_record_id"] for case in selected],
        "category_counts": dict(category_counts),
        "privacy_review": {
            "status": "PENDING_MANUAL_SPOT_CHECK" if not sum(privacy_counts.values()) else "FLAGGED_FOR_REVIEW",
            "pattern_findings": dict(privacy_counts),
            "manual_spot_check": "pending",
            "artificial_subset_decision": "pending_manual_spot_check",
        },
        "local_path": str(output_path.relative_to(ROOT)).replace("\\", "/"),
        "sha256": output_hash,
        "license_record_id": ARTIFACT_ID,
        "upstream_license_record_id": "pubmedqa_labeled_hf_9001f285",
        "license_text_path": "licenses/MEDHALLU-MIT-LICENSE.txt",
        "processing_status": "PILOT_GENERATED_PENDING_MANUAL_SPOT_CHECK",
        "processed_at_utc": datetime.now(UTC).isoformat(),
        "processing_script": "evaluation/scripts/prepare_medhallu_pilot.py",
        "transformations": ["stratified deterministic selection", "source field mapping", "trim surrounding whitespace"],
        "removed_fields": [],
    }
    manifest["schema_version"] = "2.0"
    manifest["records"] = list(records.values())
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "data" / "processed" / "benchmarks" / "medhallu" / "pqa_labeled_pilot.jsonl",
    )
    args = parser.parse_args()

    try:
        from pyarrow import parquet
    except ImportError:
        print("Install the optional pyarrow parser, for example `uv run --with pyarrow python ...`.", file=sys.stderr)
        return 2

    artifact = find_artifact()
    source_path = ROOT / artifact["local_path"]
    source_hash = sha256_file(source_path)
    if source_hash != artifact.get("sha256"):
        raise ValueError("Raw MedHallu file hash does not match dataset_versions.json")
    table = parquet.read_table(source_path)
    if table.num_rows != 1000:
        raise ValueError(f"Expected 1000 pqa_labeled rows, found {table.num_rows}")
    rows = table.to_pylist()
    selected = choose_rows(rows)

    findings_by_index = {index: privacy_findings(row) for index, row in selected}
    has_findings = any(findings_by_index.values())
    encoding_issues = {
        index: encoding_findings(row) for index, row in selected if encoding_findings(row)
    }
    if encoding_issues:
        raise ValueError(f"Selected source rows contain encoding replacement characters: {encoding_issues}")
    privacy_status = "FLAGGED_FOR_REVIEW" if has_findings else "PENDING_MANUAL_SPOT_CHECK"
    cases = [
        case_record(index, row, ordinal, source_hash, privacy_status, findings_by_index[index])
        for ordinal, (index, row) in enumerate(selected, 1)
    ]
    if len({case["source_record_id"] for case in cases}) != len(cases):
        raise ValueError("Duplicate source_record_id in selected pilot rows")

    output_hash = write_jsonl(args.output, cases)
    category_counts = Counter(case["hallucination_category"] for case in cases)
    privacy_counts = Counter(
        finding for findings in findings_by_index.values() for finding in findings
    )
    update_manifest(args.output, output_hash, cases, category_counts, privacy_counts, source_hash)
    output_cases = [json.loads(line) for line in args.output.read_text(encoding="utf-8").splitlines()]
    output_ids = {case["source_record_id"] for case in output_cases}
    expected_ids = {case["source_record_id"] for case in cases}
    manifest = read_json(MANIFEST_PATH)
    manifest_record = next(item for item in manifest["records"] if item["artifact_id"] == "medhallu_pqa_labeled_pilot_30")
    manifest_ids = set(manifest_record["selected_source_record_ids"])
    raw_ids = {f"pqa_labeled@{source_hash[:12]}:row:{index:06d}" for index in range(table.num_rows)}
    if output_ids != expected_ids or output_ids != manifest_ids or not output_ids.issubset(raw_ids):
        raise ValueError("Source row IDs differ between the pinned raw table, processing manifest, and pilot output")
    if len(output_cases) != 30:
        raise ValueError(f"Expected exactly 30 pilot cases, found {len(output_cases)}")
    print(f"Source rows: {table.num_rows}")
    print(f"Pilot rows: {len(cases)}")
    print(f"Category counts: {dict(category_counts)}")
    print(f"Privacy pattern findings: {dict(privacy_counts)}")
    print(f"Pilot SHA-256: {output_hash}")
    print(f"Privacy status: {privacy_status}; manual 3-row spot check required before acceptance")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, KeyError, ValueError, StopIteration) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1)
