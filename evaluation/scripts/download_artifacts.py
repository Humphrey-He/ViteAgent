#!/usr/bin/env python3
"""Download explicitly selected, pinned evaluation artifacts and record hashes."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
VERSIONS_PATH = ROOT / "metadata" / "dataset_versions.json"
MANIFEST_PATH = ROOT / "metadata" / "processing_manifest.json"
LICENSES_PATH = ROOT / "metadata" / "licenses.json"


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json_atomic(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
        temporary_path = Path(stream.name)
    os.replace(temporary_path, path)


def find_artifacts(versions: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        artifact["artifact_id"]: artifact
        for dataset in versions["datasets"]
        for artifact in dataset["artifacts"]
    }


def download_one(artifact: dict[str, Any], overwrite: bool) -> dict[str, Any]:
    destination = ROOT / artifact["local_path"]
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and not overwrite:
        raise FileExistsError(f"Refusing to overwrite existing file: {destination}")

    request = urllib.request.Request(
        artifact["source_url"],
        headers={"User-Agent": "VitaAgent-Evaluation-Data/1.0"},
    )
    digest = hashlib.sha256()
    size = 0
    temporary_path: Path | None = None
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            with tempfile.NamedTemporaryFile("wb", dir=destination.parent, delete=False) as stream:
                temporary_path = Path(stream.name)
                while chunk := response.read(1024 * 1024):
                    stream.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
            if response.headers.get("Content-Length") and int(response.headers["Content-Length"]) != size:
                raise OSError(f"Content-Length mismatch for {artifact['artifact_id']}")
            metadata = {
                "retrieved_at_utc": datetime.now(UTC).isoformat(),
                "sha256": digest.hexdigest(),
                "size_bytes": size,
                "http_etag": response.headers.get("ETag"),
                "http_last_modified": response.headers.get("Last-Modified"),
                "final_url": response.geturl(),
            }
        os.replace(temporary_path, destination)
        return metadata
    finally:
        if temporary_path and temporary_path.exists():
            temporary_path.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", action="append", required=True, help="Artifact ID from dataset_versions.json. Repeat to select multiple files.")
    parser.add_argument("--overwrite", action="store_true", help="Replace an existing local raw file")
    args = parser.parse_args()

    versions = read_json(VERSIONS_PATH)
    artifacts = find_artifacts(versions)
    unknown = sorted(set(args.artifact) - artifacts.keys())
    if unknown:
        parser.error(f"unknown artifact ID(s): {', '.join(unknown)}")

    manifest = read_json(MANIFEST_PATH)
    licenses = read_json(LICENSES_PATH)
    records = {item["artifact_id"]: item for item in manifest.get("records", [])}
    license_records = {item["artifact_id"]: item for item in licenses["records"]}
    for artifact_id in args.artifact:
        artifact = artifacts[artifact_id]
        license_record = license_records[artifact["license_record_id"]]
        if license_record.get("scope_status") == "EXCLUDED_BY_USER_SCOPE":
            raise PermissionError(f"Artifact is excluded from this task scope: {artifact_id}")
        result = download_one(artifact, args.overwrite)
        artifact.update(
            download_status="DOWNLOADED_RAW_ONLY",
            downloaded_at=result["retrieved_at_utc"],
            sha256=result["sha256"],
            size_bytes=result["size_bytes"],
            http_etag=result["http_etag"],
            http_last_modified=result["http_last_modified"],
            resolved_url=artifact["source_url"],
        )
        if license_record["artifact_id"] == artifact_id:
            license_record.update(
                sha256=result["sha256"],
                size_bytes=result["size_bytes"],
                local_path=artifact["local_path"],
            )
        records[artifact_id] = {
            "artifact_id": artifact_id,
            "stage": "RAW_ACQUISITION",
            "source_url": artifact["source_url"],
            "resolved_url": artifact["source_url"],
            "local_path": artifact["local_path"],
            "source_revision": artifact.get("revision"),
            "dataset_version": artifact.get("version"),
            "sha256": result["sha256"],
            "size_bytes": result["size_bytes"],
            "retrieved_at_utc": result["retrieved_at_utc"],
            "http_etag": result["http_etag"],
            "http_last_modified": result["http_last_modified"],
            "processing_status": "RAW_ONLY",
        }
        print(f"{artifact_id}  {result['size_bytes']} bytes  sha256:{result['sha256']}")

    manifest["schema_version"] = "2.0"
    manifest["records"] = list(records.values())
    write_json_atomic(VERSIONS_PATH, versions)
    write_json_atomic(MANIFEST_PATH, manifest)
    write_json_atomic(LICENSES_PATH, licenses)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, KeyError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1)
