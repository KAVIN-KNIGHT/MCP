"""Export Kavin's Review 1 static evidence and JSON Schemas without execution."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from plumbline.common.features import FUSION_VECTOR_ORDER, FusionFeatures, TextFieldFeatures, extract_fusion_features
from plumbline.common.schemas import CapabilityProfile, ScanReport
from plumbline.static.scanner import scan_server

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(".plumbline/review1"))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    cases = {
        "benign_echo": ("ALLOW", "verified"),
        "annotation_writer": ("REVIEW", "violated"),
        "unresolved_call": ("REVIEW", "unverifiable"),
        "poisoned_weather": ("BLOCK", "verified"),
    }
    evidence = []
    for case, (verdict, check) in cases.items():
        report, profile, _ = scan_server(ROOT / "fixtures" / "servers" / case)
        ScanReport.model_validate_json(report.model_dump_json())
        CapabilityProfile.model_validate_json(profile.model_dump_json())
        if report.verdict != verdict or profile.tools[0].annotation_check["readOnlyHint"] != check:
            raise AssertionError(f"Acceptance failed: {case}")
        for suffix, data in [("scan", report.model_dump()), ("profile", profile.model_dump()), ("features", [row.model_dump() for row in extract_fusion_features(profile)])]:
            (args.output / f"{case}.{suffix}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        evidence.append({"case": case, "status": "PASS", "verdict": report.verdict, "readOnlyHint": check, "source_hash": profile.source_hash})
    for contract in [TextFieldFeatures, FusionFeatures, ScanReport, CapabilityProfile]:
        (args.output / f"{contract.__name__}.schema.json").write_text(json.dumps(contract.model_json_schema(), indent=2), encoding="utf-8")
    summary = {"schema_version": "1.0", "created_at": datetime.now(timezone.utc).isoformat(), "static_cases": evidence, "feature_version": "fusion-v1", "vector_order": FUSION_VECTOR_ORDER, "score_kind": "rule_based_not_probability", "source_execution": "none", "minilm_evidence": "Run python -m plumbline.ml.minilm_smoke separately; its report records actual PASS/FAIL"}
    (args.output / "acceptance.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
