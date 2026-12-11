#!/usr/bin/env python3
"""Create an independent, privacy-screened five-case MedHallu artificial extension."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from prepare_medhallu_pilot import (
    encoding_findings,
    privacy_findings,
    sha256_file,
    write_jsonl,
)

ROOT = Path(__file__).resolve().parents[1]
VERSIONS_PATH = ROOT / "metadata" / "dataset_versions.json"
LICENSES_PATH = ROOT / "metadata" / "licenses.json"
MANIFEST_PATH = ROOT / "metadata" / "processing_manifest.json"
ARTIFACT_ID = "medhallu_pqa_artificial_hf_51506045"
SEED = "vitaagent-medhallu-pqa-artificial-extension-v1"


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def find_artifact() -> dict[str, Any]:
    return next(
        artifact
        for dataset in read_json(VERSIONS_PATH)["datasets"]
        for artifact in dataset["artifacts"]
        if artifact["artifact_id"] == ARTIFACT_ID
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "data" / "processed" / "benchmarks" / "medhallu" / "pqa_artificial_extension_5.jsonl",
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
        raise ValueError("Raw MedHallu pqa_artificial hash does not match dataset_versions.json")
    table = parquet.read_table(source_path)
    if table.num_rows != 9000:
        raise ValueError(f"Expected 9000 pqa_artificial rows, found {table.num_rows}")
    rows = table.to_pylist()
    ranked = sorted(
        enumerate(rows),
        key=lambda item: hashlib.sha256(
            f"{SEED}:{item[0]}:{item[1]['Question']}".encode()
        ).hexdigest(),
    )
    selected = sorted(ranked[:5], key=lambda item: item[0])

    pql_artifact = next(
        item
        for dataset in read_json(VERSIONS_PATH)["datasets"]
        for item in dataset["artifacts"]
        if item["artifact_id"] == "medhallu_pqa_labeled_hf_51506045"
    )
    pql_table = parquet.read_table(ROOT / pql_artifact["local_path"])
    pql_questions = {question.casefold().strip() for question in pql_table["Question"].to_pylist()}
    findings_by_index = {index: privacy_findings(row) for index, row in selected}
    encoding_issues = {index: encoding_findings(row) for index, row in selected if encoding_findings(row)}
    if any(findings_by_index.values()):
        details = {index: findings for index, findings in findings_by_index.items() if findings}
        raise ValueError(f"Automated privacy screening failed; artificial extension omitted: {details}")
    if encoding_issues:
        raise ValueError(f"Selected artificial rows contain encoding replacement characters: {encoding_issues}")
    overlap = [index for index, row in selected if row["Question"].casefold().strip() in pql_questions]
    if overlap:
        raise ValueError(f"Artificial questions overlap the pqa_labeled split: {overlap}")

    cases: list[dict[str, Any]] = []
    for ordinal, (row_index, row) in enumerate(selected, 1):
        cases.append(
            {
                "case_id": f"MEDHALLU-PQA-ART-{ordinal:06d}",
                "source_record_id": f"pqa_artificial@{source_hash[:12]}:row:{row_index:06d}",
                "source_row_index": row_index,
                "question": row["Question"].strip(),
                "evidence": [item.strip() for item in row["Knowledge"] if isinstance(item, str) and item.strip()],
                "reference_answer": row["Ground Truth"].strip(),
                "hallucinated_answer": row["Hallucinated Answer"].strip(),
                "difficulty": row["Difficulty Level"].strip().lower(),
                "hallucination_category": row["Category of Hallucination"].strip(),
                "source_classification": "SYNTHETIC_BENCHMARK_SAMPLE",
                "source": {
                    "dataset": "UTAustin-AIHealth/MedHallu",
                    "revision": "515060458a945c633debc6fd5baac7764416b724",
                    "artifact_sha256": source_hash,
                    "upstream_dataset": "qiaojin/PubMedQA pqa_artificial",
                    "upstream_revision": "9001f2853fb87cab8d220904e0de81ac6973b318",
                    "attribution": "MedHallu (UTAustin-AIHealth), derived from PubMedQA pqa_artificial",
                    "license": "MIT",
                    "license_text": "evaluation/licenses/MEDHALLU-MIT-LICENSE.txt",
                    "modification_notice": "Selected deterministically as a separate five-row extension; fields were mapped and surrounding whitespace trimmed. No translation or answer rewriting.",
                },
                "privacy_review": {
                    "status": "PENDING_MANUAL_SPOT_CHECK",
                    "review_scope": "email, phone, US SSN and medical-record identifier pattern scan; manual spot review required",
                    "findings": [],
                },
                "quality_review": {"status": "PASSED_NO_REPLACEMENT_CHARACTERS"},
            }
        )

    output_hash = write_jsonl(args.output, cases)
    output_cases = [json.loads(line) for line in args.output.read_text(encoding="utf-8").splitlines()]
    output_ids = {case["source_record_id"] for case in output_cases}
    expected_ids = {case["source_record_id"] for case in cases}
    raw_ids = {f"pqa_artificial@{source_hash[:12]}:row:{index:06d}" for index in range(table.num_rows)}
    if output_ids != expected_ids or not output_ids.issubset(raw_ids) or len(output_cases) != 5:
        raise ValueError("Source row IDs do not reconcile across raw artifact and artificial extension")

    manifest = read_json(MANIFEST_PATH)
    records = {record["artifact_id"]: record for record in manifest.get("records", [])}
    records["medhallu_pqa_artificial_extension_5"] = {
        "artifact_id": "medhallu_pqa_artificial_extension_5",
        "stage": "SYNTHETIC_BENCHMARK_EXTENSION",
        "input_artifact_id": ARTIFACT_ID,
        "input_sha256": source_hash,
        "input_row_count": table.num_rows,
        "sample_count": len(cases),
        "sample_seed": SEED,
        "selected_source_record_ids": [case["source_record_id"] for case in cases],
        "pqa_labeled_question_overlap_count": 0,
        "privacy_review": {
            "status": "PENDING_MANUAL_SPOT_CHECK",
            "pattern_findings": {},
            "manual_spot_check": "pending",
        },
        "local_path": str(args.output.relative_to(ROOT)).replace("\\", "/"),
        "sha256": output_hash,
        "license_record_id": ARTIFACT_ID,
        "upstream_license_record_id": "pubmedqa_pqa_artificial_hf_9001f285",
        "license_text_path": "licenses/MEDHALLU-MIT-LICENSE.txt",
        "processing_status": "EXTENSION_GENERATED_PENDING_MANUAL_SPOT_CHECK",
        "processed_at_utc": datetime.now(UTC).isoformat(),
        "processing_script": "evaluation/scripts/prepare_medhallu_artificial_extension.py",
        "source_classification": "SYNTHETIC_BENCHMARK_SAMPLE",
        "transformations": ["deterministic five-row selection", "source field mapping", "trim surrounding whitespace"],
    }
    manifest["schema_version"] = "2.0"
    manifest["records"] = list(records.values())
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Source rows: {table.num_rows}")
    print(f"Independent artificial extension: {len(cases)} cases")
    print(f"Difficulty counts: {dict(Counter(case['difficulty'] for case in cases))}")
    print(f"Hallucination categories: {dict(Counter(case['hallucination_category'] for case in cases))}")
    print("Privacy pattern findings: none")
    print(f"Extension SHA-256: {output_hash}")
    print("Manual spot check required before accepting extension")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, KeyError, ValueError, StopIteration) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1)
