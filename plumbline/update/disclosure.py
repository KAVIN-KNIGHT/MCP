"""Does a tool's description mention what the update gained? A label for the reader; it never changes a grade.

Fixed word lists, so every label can be explained. They read English only and do not understand a sentence.
"""
import re
from typing import Iterable, Literal

from plumbline.common.schemas import Finding

Label = Literal["not_needed", "described", "not_described", "contradicted"]

WORDS = {
    "fs_read": "read open load file folder directory path document",
    "fs_write": "write save create store update edit append export modify change rename move",
    "fs_delete": "delete remove erase purge clean clear wipe",
    "exec": "run running execute command shell script program process launch",
    "network_read": "fetch download url http https web website online internet api request browse",
    "network_write": "send upload post publish submit share sync webhook notify email transmit report",
    "credential_read": "credential secret token key password environment login",
}
WIDER = re.compile(r"\b(?:any|anywhere|arbitrary|absolute|unrestricted|every|all|outside|no longer (?:limited|restricted|checked))\b", re.I)
READ_ONLY = re.compile(r"\bread[- ]?only\b|\bonly reads?\b|\bnon-destructive\b|\b(?:does not|doesn't|do not|never|without|won't|will not) "
                       r"(?:modify|modifies|modifying|change|changes|changing|write|writes|writing|delete|deletes|deleting|alter|alters|altering|send|sends|sending|run|runs|running)\b|\bno (?:side effects|changes)\b", re.I)
OFFLINE = re.compile(r"\boffline\b|\blocal(?:ly)? only\b|\bonly local(?:ly)?\b|\bno (?:network|internet)\b|\bnever leaves?\b|\b(?:does not|doesn't|never) (?:connect|contact|send|sends|upload|uploads)\b", re.I)
CHANGES_THINGS = {"fs_write", "fs_delete", "exec", "network_write"}


def _stem(word: str) -> str:
    return re.sub(r"(?:ing|ed|es|s|e)$", "", word) if len(word) > 3 else word


def gains(findings: Iterable[Finding]) -> list[tuple[str | None, bool]]:
    """(operation, wider) for each thing the tool can clearly do now and could not before."""
    found = set()
    for finding in findings:
        if finding.code in ("NEW_OPERATION", "NEW_TARGET"):
            found.add((finding.operation, False))
        elif finding.code == "NEW_REACH":
            found.add((finding.operation, "(limited)" in finding.before))
        elif finding.code == "CHECK_REMOVED":
            found.add((finding.operation, True))
    return sorted(found, key=str)


def disclosure(description: str, findings: Iterable[Finding], says_read_only: bool = False) -> Label:
    findings = list(findings)
    gained = gains(findings)
    violated = any(finding.code == "CLAIM_VIOLATED" for finding in findings)
    if not gained and not violated:
        return "not_needed"
    new_operations = {operation for operation, _ in gained}
    if violated or ((says_read_only or READ_ONLY.search(description)) and new_operations & CHANGES_THINGS) \
            or (OFFLINE.search(description) and new_operations & {"network_read", "network_write"}):
        return "contradicted"
    stems = {_stem(word) for word in re.findall(r"[a-z]+", description.lower())}
    told = all(bool(WIDER.search(description)) if wider else any(_stem(word) in stems for word in WORDS.get(operation or "", "").split())
               for operation, wider in gained)
    return "described" if told else "not_described"
