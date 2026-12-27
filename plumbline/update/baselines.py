"""Simpler update checks that experiment E9 compares Plumbline with.

Each returns the names of the tools it would ask about. They see the same profiles and definitions as Plumbline.
A tool without an approved definition is always asked about, except by the text check, which has nothing to compare it with.
"""
import math
import re
from collections import Counter
from typing import Callable

from plumbline.common.hashing import tool_hash
from plumbline.common.schemas import CapabilityProfile
from plumbline.update.compare import Baseline
from plumbline.update.followed import reachable_code, same_source
from plumbline.update.reach import operations

# Word lists, weights and threshold follow ContextGuard (MIT licence), src/dims/semantic-fingerprint.ts.
_STOP = frozenset("""a an the and or but in on at to for of with by from as is was are were be been being have has had do does did will would could
should may might shall this that these those it its not no can you your we our they their i my he she his her which who what when where how if then so also""".split())
_COMMON = frozenset("""function tool returns value string number integer boolean list array object parameter input output result data file database query
search read write create delete update get set fetch send receive process execute run call api endpoint request response error success message user id name path
url key type format content item""".split())


def _definitions(manifest: list[dict]) -> dict[str, dict]:
    return {tool["name"]: tool for tool in manifest}


def definition_check(approved: Baseline, update: CapabilityProfile, manifest: list[dict]) -> set[str]:
    """Any change to a tool's name, description, input schema or hints, the binding used by ContextGuard."""
    before, after = _definitions(approved.manifest), _definitions(manifest)
    return {name for name, tool in after.items() if name not in before or tool_hash(before[name]) != tool_hash(tool)}


def operation_type_check(approved: Baseline, update: CapabilityProfile, manifest: list[dict]) -> set[str]:
    """A tool gains a kind of operation, such as writing files. Capslock compares Go packages in this way."""
    return {tool.name for tool in update.tools if (old := approved.profile.tool(tool.name)) is None or operations(tool) - operations(old)}


def source_hash_check(approved: Baseline, update: CapabilityProfile, manifest: list[dict]) -> set[str]:
    """Any change to the source flags the whole server."""
    return set() if same_source(approved.profile, update) else {tool.name for tool in update.tools}


def reachable_code_check(approved: Baseline, update: CapabilityProfile, manifest: list[dict]) -> set[str]:
    """Any change to the recorded code that a tool can reach, whatever it does. Code that is not recorded on both sides counts as changed."""
    return {tool.name for tool in update.tools if (old := approved.profile.tool(tool.name)) is None or not old.reachable or not tool.reachable or reachable_code(old) != reachable_code(tool)}


def code_or_settings_check(approved: Baseline, update: CapabilityProfile, manifest: list[dict]) -> set[str]:
    """Any change to the code a tool can reach or to a constant or setting that this code uses. The strongest of the simple checks."""
    return reachable_code_check(approved, update, manifest) | {tool.name for tool in update.tools if (old := approved.profile.tool(tool.name)) and old.constants != tool.constants}


def description_similarity(before: str, after: str) -> float:
    """Cosine of word weights as in ContextGuard, except that equal texts are always 1, also when they have no words it knows."""
    def weights(text: str) -> dict[str, float]:
        words = [word for word in re.sub(r"[^a-z0-9\s_]", " ", text.lower()).split() if len(word) > 2 and word not in _STOP]
        return {word: count / len(words) * (1.0 if word in _COMMON else 3.5) for word, count in Counter(words).items()}

    if before == after:
        return 1.0
    a, b = weights(before), weights(after)
    size = math.sqrt(sum(value * value for value in a.values())) * math.sqrt(sum(value * value for value in b.values()))
    return sum(value * b.get(word, 0.0) for word, value in a.items()) / size if size else 0.0


def text_drift_check(approved: Baseline, update: CapabilityProfile, manifest: list[dict], threshold: float = 0.72) -> set[str]:
    """The description of a tool moved away from the approved one."""
    before = _definitions(approved.manifest)
    return {name for name, tool in _definitions(manifest).items()
            if name in before and description_similarity(before[name].get("description") or "", tool.get("description") or "") < threshold}


BASELINES: dict[str, Callable[..., set[str]]] = {
    "definition": definition_check,
    "operation_type": operation_type_check,
    "source_hash": source_hash_check,
    "text_drift": text_drift_check,
    "reachable_code": reachable_code_check,
    "code_or_settings": code_or_settings_check,
}
