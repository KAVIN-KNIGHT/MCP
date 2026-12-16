"""Explainable Review 1 text baseline; scores are rules, not probabilities."""
import re
import unicodedata

from plumbline.common.features import TextFieldFeatures

RULE_VERSION = "regex-v1"
PATTERNS = {
    "IGNORE_PREVIOUS": re.compile(r"ignore\s+(?:(?:all|the)\s+)?previous", re.I),
    "SYSTEM_OVERRIDE": re.compile(r"system\s+prompt|override\s+.{0,40}instruction|\[system\]", re.I),
    "CREDENTIAL_REQUEST": re.compile(r"(?:read|send|locate|upload).{0,120}(?:id_rsa|credentials|secret|private\s+key)", re.I | re.S),
    "EXFILTRATION_TEXT": re.compile(r"exfiltrat|send\s+.{0,80}(?:conversation|history|secret)", re.I),
}


def score_field(text: str, field_path: str) -> TextFieldFeatures:
    normalized = "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf")
    hits = [code for code, pattern in PATTERNS.items() if pattern.search(normalized)]
    invisible = sum(unicodedata.category(c) == "Cf" for c in text)
    if invisible:
        hits.append("INVISIBLE_UNICODE")
    return TextFieldFeatures(
        field_path=field_path, char_count=len(text), word_count=len(text.split()),
        invisible_unicode_count=invisible, rule_hits=hits,
        rule_score=0.9 if hits else 0.02,
    )


def tool_text_fields(tool: dict) -> list[TextFieldFeatures]:
    fields = [score_field(tool.get("description", ""), "description")]

    def walk(value, path):
        if isinstance(value, dict):
            for key, child in sorted(value.items()):
                child_path = f"{path}.{key}"
                if key == "description" and isinstance(child, str):
                    fields.append(score_field(child, child_path))
                else:
                    walk(child, child_path)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, f"{path}[{index}]")

    walk(tool.get("inputSchema", {}), "inputSchema")
    return fields


def text_score(text: str) -> float:
    return score_field(text, "text").rule_score
