#!/usr/bin/env python3
"""Record a completed manual spot check for the MedHallu 30-row pilot."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = ROOT / "metadata/processing_manifest.json"
DATASETS = {
    "labeled": {
        "path": ROOT / "data/processed/benchmarks/medhallu/pqa_labeled_pilot.jsonl",
        "record_id": "medhallu_pqa_labeled_pilot_30",
        "expected_count": 30,
    },
    "artificial": {
        "path": ROOT / "data/processed/benchmarks/medhallu/pqa_artificial_extension_5.jsonl",
        "record_id": "medhallu_pqa_artificial_extension_5",
        "expected_count": 5,
    },
}


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=DATASETS, default="labeled")
    parser.add_argument("--reviewer", required=True)
    parser.add_argument("--case-id", action="append", required=True, help="Manually inspected case ID. Provide exactly three.")
    parser.add_argument("--finding", action="append", default=[], help="Manual review finding. May be repeated.")
    args = parser.parse_args()

    if len(args.case_id) != 3 or len(set(args.case_id)) != 3:
        parser.error("provide exactly three distinct --case-id values")
    dataset = DATASETS[args.dataset]
    pilot_path = dataset["path"]
    payload = pilot_path.read_bytes()
    cases = [json.loads(line) for line in payload.decode("utf-8").splitlines()]
    by_id = {case["case_id"]: case for case in cases}
    unknown = sorted(set(args.case_id) - by_id.keys())
    if unknown:
        parser.error(f"unknown case ID(s): {', '.join(unknown)}")
    if len(cases) != dataset["expected_count"]:
        parser.error(f"expected {dataset['expected_count']} cases, found {len(cases)}")
    if any(case["privacy_review"]["findings"] for case in cases):
        parser.error("automated privacy scan has findings; resolve them before recording a pass")
    if any(case.get("quality_review", {}).get("status") != "PASSED_NO_REPLACEMENT_CHARACTERS" for case in cases):
        parser.error("encoding/normalization quality check is incomplete")

    for case in cases:
        case["privacy_review"]["status"] = "PASSED_SCREEN_AND_SPOT_CHECK"
        case["privacy_review"]["reviewer"] = args.reviewer
        case["privacy_review"]["reviewed_case_ids"] = args.case_id
        case["privacy_review"]["manual_findings"] = args.finding

    new_payload = b"".join(
        (json.dumps(case, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        for case in cases
    )
    pilot_path.write_bytes(new_payload)
    output_hash = sha256_bytes(new_payload)
    manifest = read_json(MANIFEST_PATH)
    record = next(item for item in manifest["records"] if item["artifact_id"] == dataset["record_id"])
    review_updates = {
        "sha256": output_hash,
        "processing_status": "PILOT_REVIEWED_READY_FOR_LOCAL_BENCHMARK_USE",
        "privacy_review": {
            "status": "PASSED_SCREEN_AND_SPOT_CHECK",
            "pattern_findings": {},
            "manual_spot_check": "passed",
            "reviewer": args.reviewer,
            "reviewed_case_ids": args.case_id,
            "reviewed_at_utc": datetime.now(UTC).isoformat(),
            "checks": [
                "source row IDs and source revision match the pinned Parquet",
                "question, evidence, reference answer and challenge answer match source fields after surrounding-whitespace trimming",
                "checked records contain published research summaries and no direct personal identifiers",
                "selected records contain no Unicode replacement characters",
            ],
            "manual_findings": args.finding,
        },
    }
    if args.dataset == "labeled":
        review_updates["artificial_subset_decision"] = "APPROVED_FOR_SEPARATE_FIVE_CASE_PRIVACY_SCREEN"
    record.update(review_updates)
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Manual review passed for {args.dataset} cases {', '.join(args.case_id)}")
    print(f"Updated dataset sha256:{output_hash}")
    if args.dataset == "labeled":
        print("Separate artificial-subset privacy screening is approved to proceed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
