#!/usr/bin/env python3
"""Extract licensed English MedlinePlus summaries and selected Medical Test content."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tempfile
import zipfile
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
VERSIONS_PATH = ROOT / "metadata" / "dataset_versions.json"
MANIFEST_PATH = ROOT / "metadata" / "processing_manifest.json"
WHITESPACE = re.compile(r"\s+")
BLOCK_TAGS = {"h1", "h2", "h3", "p", "li"}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_jsonl(path: Path, records: list[dict[str, Any]]) -> tuple[str, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    count = 0
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False) as stream:
            temporary_path = Path(stream.name)
            for record in records:
                line = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                stream.write(line)
                digest.update(line)
                count += 1
        temporary_path.replace(path)
    except Exception:
        if temporary_path and temporary_path.exists():
            temporary_path.unlink()
        raise
    return digest.hexdigest(), count


def normalized_text(value: str) -> str:
    return WHITESPACE.sub(" ", value).strip()


class MedicalTestArticleParser(HTMLParser):
    """Collect article headings and body blocks while excluding the bibliography."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.article_depth = 0
        self.references_depth = 0
        self.references_started = False
        self.title: str | None = None
        self.blocks: list[dict[str, str]] = []
        self.active_tag: str | None = None
        self.active_text: list[str] = []

    def _finish_block(self) -> None:
        if self.active_tag is None:
            return
        text = normalized_text("".join(self.active_text))
        if text:
            if self.active_tag == "h1" and self.title is None:
                self.title = text
            elif self.active_tag == "h2" and text.casefold() == "references":
                self.references_started = True
            elif self.active_tag in BLOCK_TAGS and not self.references_started:
                self.blocks.append({"type": self.active_tag, "text": text})
        self.active_tag = None
        self.active_text = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        if tag == "article":
            self.article_depth += 1
            return
        if self.article_depth == 0:
            return
        if tag == "section" and "mp-refs" in classes:
            self._finish_block()
            self.references_depth += 1
            return
        if self.references_depth or (self.references_started and tag != "article"):
            return
        if tag in BLOCK_TAGS:
            if self.active_tag is not None:
                self._finish_block()
            self.active_tag = tag

    def handle_endtag(self, tag: str) -> None:
        if self.article_depth == 0:
            return
        if tag == "section" and self.references_depth:
            self.references_depth -= 1
            return
        if self.references_depth or (self.references_started and tag != "article"):
            return
        if tag == self.active_tag:
            self._finish_block()
        if tag == "article":
            self._finish_block()
            self.article_depth -= 1

    def handle_data(self, data: str) -> None:
        if self.article_depth and not self.references_depth and self.active_tag:
            self.active_text.append(data)


def load_artifacts() -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    versions = json.loads(VERSIONS_PATH.read_text(encoding="utf-8"))
    artifacts = {
        artifact["artifact_id"]: artifact
        for dataset in versions["datasets"]
        for artifact in dataset["artifacts"]
    }
    return artifacts, versions


def verify_input(artifact: dict[str, Any]) -> Path:
    path = ROOT / artifact["local_path"]
    if not path.is_file():
        raise FileNotFoundError(f"Expected downloaded raw file: {path}")
    actual_hash = sha256_file(path)
    if actual_hash != artifact.get("sha256"):
        raise ValueError(f"SHA-256 mismatch for {artifact['artifact_id']}")
    return path


def normalize_topics(artifact: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    archive_path = verify_input(artifact)
    with zipfile.ZipFile(archive_path) as archive:
        xml_names = [name for name in archive.namelist() if name.endswith(".xml")]
        if len(xml_names) != 1:
            raise ValueError(f"Expected one MedlinePlus XML file, found {len(xml_names)}")
        root = ElementTree.fromstring(archive.read(xml_names[0]))

    generated_at = root.attrib.get("date-generated", artifact["version"])
    snapshot_date = artifact["version"]
    topics: list[dict[str, Any]] = []
    for topic in root.findall("health-topic"):
        if topic.attrib.get("language") != "English":
            continue
        summary = topic.find("full-summary")
        if summary is None:
            continue
        content = normalized_text(" ".join(summary.itertext()))
        if not content:
            continue
        topic_id = topic.attrib.get("id")
        topics.append(
            {
                "record_id": f"medlineplus-topic-{topic_id}",
                "title": topic.attrib.get("title", "").strip(),
                "content_type": "health_topic_full_summary",
                "language": "en",
                "content": content,
                "source": {
                    "publisher": "MedlinePlus, U.S. National Library of Medicine",
                    "url": topic.attrib.get("url"),
                    "snapshot_date": snapshot_date,
                    "source_generated_at": generated_at,
                    "source_id": "medlineplus",
                    "license_scope": "MedlinePlus-authored Health Topics full summaries",
                    "attribution": "Source: MedlinePlus.gov, National Library of Medicine",
                },
            }
        )
    return topics, snapshot_date


def normalize_medical_tests(
    artifacts: list[dict[str, Any]], license_ids: dict[str, str]
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for artifact in artifacts:
        html_path = verify_input(artifact)
        parser = MedicalTestArticleParser()
        parser.feed(html_path.read_text(encoding="utf-8", errors="replace"))
        parser.close()
        if not parser.title or not parser.blocks:
            raise ValueError(f"No article text extracted from {artifact['artifact_id']}")
        records.append(
            {
                "record_id": artifact["artifact_id"],
                "title": parser.title,
                "content_type": "medical_test_article",
                "language": "en",
                "sections": parser.blocks,
                "source": {
                    "publisher": "MedlinePlus, U.S. National Library of Medicine",
                    "url": artifact["source_url"],
                    "snapshot_date": artifact["version"],
                    "source_id": "medlineplus",
                    "license_scope": "MedlinePlus Medical Test article content",
                    "license_record_id": license_ids[artifact["artifact_id"]],
                    "attribution": "Source: MedlinePlus.gov, National Library of Medicine",
                },
            }
        )
    return records


def update_manifest(records: list[dict[str, Any]]) -> None:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    by_id = {record["artifact_id"]: record for record in manifest.get("records", [])}
    by_id.update({record["artifact_id"]: record for record in records})
    manifest["schema_version"] = "2.0"
    manifest["records"] = list(by_id.values())
    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "data" / "processed" / "knowledge" / "medlineplus",
    )
    args = parser.parse_args()

    artifacts, _ = load_artifacts()
    topic_artifact = artifacts["medlineplus_topics_xml_20261210"]
    topics, snapshot_date = normalize_topics(topic_artifact)
    topics_output = args.output_dir / f"health_topics_en_{snapshot_date}.jsonl"
    topics_hash, topics_count = write_jsonl(topics_output, topics)

    test_artifacts = [
        artifacts[item]
        for item in (
            "medlineplus_test_blood_glucose",
            "medlineplus_test_hba1c",
            "medlineplus_test_cholesterol_levels",
            "medlineplus_test_measuring_blood_pressure",
            "medlineplus_test_sleep_study",
        )
    ]
    licenses = json.loads((ROOT / "metadata" / "licenses.json").read_text(encoding="utf-8"))
    licensed_ids = {item["artifact_id"] for item in licenses["records"]}
    for artifact in test_artifacts:
        if artifact.get("license_record_id") not in licensed_ids:
            raise ValueError(f"No file-level license record for {artifact['artifact_id']}")
    test_records = normalize_medical_tests(test_artifacts, {item["artifact_id"]: item["license_record_id"] for item in test_artifacts})
    tests_hash, tests_count = write_jsonl(args.output_dir / "medical_tests_en.jsonl", test_records)

    now = datetime.now(UTC).isoformat()
    manifest_records = [
        {
            "artifact_id": "medlineplus_health_topics_en_processed_20261210",
            "stage": "NORMALIZATION",
            "input_artifact_id": topic_artifact["artifact_id"],
            "input_sha256": topic_artifact["sha256"],
            "local_path": str(topics_output.relative_to(ROOT)).replace("\\", "/"),
            "sha256": topics_hash,
            "record_count": topics_count,
            "language_filter": "English",
            "content_filter": "non-empty full-summary only",
            "excluded_content": ["Spanish records", "topic descriptions", "third-party site links", "other fields outside the approved summary scope"],
            "license_record_id": "medlineplus_public_domain_summaries_subset",
            "processing_status": "PROCESSED_LICENSED_FIELDS_ONLY",
            "processed_at_utc": now,
            "processing_script": "evaluation/scripts/normalize_medlineplus.py",
        },
        {
            "artifact_id": "medlineplus_medical_tests_en_processed_20261211",
            "stage": "NORMALIZATION",
            "input_artifact_ids": [item["artifact_id"] for item in test_artifacts],
            "input_sha256": {item["artifact_id"]: item["sha256"] for item in test_artifacts},
            "local_path": str((args.output_dir / "medical_tests_en.jsonl").relative_to(ROOT)).replace("\\", "/"),
            "sha256": tests_hash,
            "record_count": tests_count,
            "content_filter": "article headings, paragraphs and list items; references bibliography excluded",
            "license_record_ids": [item["license_record_id"] for item in test_artifacts],
            "processing_status": "PROCESSED_LICENSED_FIELDS_ONLY",
            "processed_at_utc": now,
            "processing_script": "evaluation/scripts/normalize_medlineplus.py",
        },
    ]
    update_manifest(manifest_records)
    print(f"Health Topics: {topics_count} English summaries, sha256:{topics_hash}")
    print(f"Medical Tests: {tests_count} pages, sha256:{tests_hash}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, ElementTree.ParseError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(1)
