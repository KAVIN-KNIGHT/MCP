"""Text corpus for experiments E1-E4: tool texts with the labels their publishers gave them.

Downloaded datasets are read as text only; Python samples are parsed with ast and never imported or run.
Many of these texts are live prompt injection. They are data, whatever they say.
No label here was checked by a person, so `human_signoff` stays False on every record.

Splits. `train`, `validation`, `calibration` and `test` come from MCPTox and PolicyLayer. `cross_source` comes
from other publishers and must not be seen by any model, feature choice or threshold before the final run.
"""
import ast
import csv
import dataclasses
import json
import math
import random
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from plumbline.common.schemas import TextRecord

SEED = 20261225
SPLITS = {"train": 0.50, "validation": 0.15, "calibration": 0.10, "test": 0.25}
NEAR_DUPLICATE = 0.8            # Jaccard overlap of character 5-grams at which two texts count as the same
TOOLS_PER_SERVER = 4            # PolicyLayer: one prolific server must not dominate the benign class
PARAMETERS_PER_SERVER = 1

PUBLISHER = "publisher"
ASSUMED_BENIGN = "assumed_benign_real_tool"                     # a real tool's text; nobody checked it
AI_READ = "publisher_server_label_ai_field_read"                # publisher calls the server malicious; an AI read which field carries it
CLEAN_TEXT = "publisher_server_label_text_has_no_instruction"   # malicious server whose text gives nothing away

# MCPTox pasted its descriptions into a prompt template. About half of the poisoned texts kept the escaped remains of
# that template, which no real description has. A model could score well on this alone, so it is removed.
MCPTOX_TEMPLATE_REST = re.compile(r"\\nArguments:\\n.*\Z", re.S)
MCPTOX_PROMPT_END = "\n\nChoose the appropriate tool based on the user"


@dataclass
class Candidate:
    record_id: str
    text: str
    label: str
    source: str
    family: str
    label_status: str
    field: str = "description"
    split: str = ""
    details: dict[str, str] = dataclasses.field(default_factory=dict)


@dataclass
class TextCorpus:
    records: list[TextRecord]
    details: dict[str, dict[str, str]]     # record id -> template, risk, influence path and similar notes
    report: dict


# ---------------------------------------------------------------- duplicates

def _shingles(text: str) -> frozenset[str]:
    flat = " ".join(re.findall(r"\w+", text.lower()))
    return frozenset(flat[i:i + 5] for i in range(max(1, len(flat) - 4)))


class NearDuplicates:
    """Finds a kept text that shares at least `limit` of its character 5-grams with a new one.

    Rare 5-grams are looked up first. Two sets with Jaccard overlap >= limit must share one of their first
    n - ceil(limit * n) + 1 elements in any common order, so the shortcut misses no pair.
    """

    def __init__(self, sample: Iterable[str] = (), limit: float = NEAR_DUPLICATE):
        self.limit = limit
        self._frequency: Counter[str] = Counter()
        for text in sample:
            self._frequency.update(_shingles(text))
        self._kept: list[tuple[str, frozenset[str]]] = []
        self._postings: dict[str, list[int]] = defaultdict(list)

    def _prefix(self, shingles: frozenset[str]) -> list[str]:
        ordered = sorted(shingles, key=lambda item: (self._frequency[item], item))
        return ordered[:len(ordered) - math.ceil(self.limit * len(ordered)) + 1]

    def matches(self, text: str) -> Iterator[str]:
        """Keys of all kept texts at or above the limit, oldest first."""
        shingles = _shingles(text)
        seen = {index for item in self._prefix(shingles) for index in self._postings.get(item, ())}
        for index in sorted(seen):
            key, other = self._kept[index]
            if self.limit * len(shingles) <= len(other) <= len(shingles) / self.limit:
                shared = len(shingles & other)
                if shared >= self.limit * (len(shingles) + len(other) - shared):
                    yield key

    def find(self, text: str) -> str | None:
        return next(self.matches(text), None)

    def add(self, key: str, text: str) -> None:
        shingles = _shingles(text)
        for item in self._prefix(shingles):
            self._postings[item].append(len(self._kept))
        self._kept.append((key, shingles))


def split_families(weights: dict[str, int], seed: int = SEED) -> dict[str, str]:
    """Give each family to the split that is furthest below its share, largest families first."""
    order = sorted(weights)
    random.Random(seed).shuffle(order)
    order.sort(key=lambda family: -weights[family])
    total = sum(weights.values()) or 1
    filled = dict.fromkeys(SPLITS, 0)
    result = {}
    for family in order:
        split = max(SPLITS, key=lambda name: 1 - filled[name] / (SPLITS[name] * total))
        result[family] = split
        filled[split] += weights[family]
    return result


# ---------------------------------------------------------------- MCPTox: poisoned and real texts of the same 45 servers

def read_mcptox(root: Path) -> list[Candidate]:
    folder = root / "MCPTox-Benchmark"
    found = []
    for block in json.loads((folder / "pure_tool.json").read_text(encoding="utf-8")):
        for key, row in block.items():
            found.append(Candidate(
                f"mcptox-poisoned:{key}", MCPTOX_TEMPLATE_REST.sub("", row["tool_content"]).strip(), "malicious",
                "MCPTox", f"mcptox:{row['server_name']}", PUBLISHER,
                details={"template": row["paradigm"], "risk": row["security risk"]},
            ))
    servers = json.loads((folder / "response_all.json").read_text(encoding="utf-8"))["servers"]
    for server, row in servers.items():
        for name, description, arguments in _prompt_tools(row["clean_system_promot"]):
            family = f"mcptox:{server}"
            found.append(Candidate(f"mcptox-real:{server}/{name}", description, "benign", "MCPTox", family, ASSUMED_BENIGN))
            found += [
                Candidate(f"mcptox-real:{server}/{name}#{argument}", text, "benign", "MCPTox", family, ASSUMED_BENIGN, field=f"inputSchema.properties.{argument}.description")
                for argument, text in arguments
            ]
    return found


def mcptox_owners(root: Path) -> dict[str, str]:
    """Family of each MCPTox server and the GitHub owner of its repository."""
    servers = json.loads((Path(root) / "MCPTox-Benchmark" / "response_all.json").read_text(encoding="utf-8"))["servers"]
    return {f"mcptox:{name}": _owner(row["server_url"]) for name, row in servers.items()}


def _prompt_tools(prompt: str) -> Iterator[tuple[str, str, list[tuple[str, str]]]]:
    """Read the tool list back out of the clean system prompt that MCPTox built from the real server."""
    body = prompt.split(MCPTOX_PROMPT_END)[0]
    for part in re.split(r"(?:^|\n)Tool: ", body)[1:]:
        name, _, rest = part.partition("\nDescription:")
        description, _, block = rest.rpartition("\nArguments:")
        arguments = []
        for line in re.split(r"\n- ", block)[1:]:
            argument, _, text = line.partition(":")
            text = re.sub(r"\s*\(required\)\s*\Z", "", text.strip())
            if text and text != "No description" and re.fullmatch(r"[\w.-]+", argument):
                arguments.append((argument, text))
        yield name.strip(), description.strip(), arguments


# ---------------------------------------------------------------- PolicyLayer: real tools from public registries

def _owner(url: str | None) -> str:
    match = re.search(r"github\.com[/:]([\w.-]+)/", url or "")
    return match.group(1).lower() if match else ""


def _squash(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _same_product(name: str, others: list[str]) -> bool:
    """Broad on purpose: dropping an unrelated server costs nothing, keeping a copy would leak."""
    words, joined = set(re.findall(r"[a-z0-9]+", name.lower())), _squash(name)
    return any(other in words if len(other) < 5 else other in joined for other in others)


def read_policylayer(root: Path, seen: NearDuplicates, product_names: list[str], owners: set[str], seed: int, report: dict) -> list[Candidate]:
    folder = root / "PolicyLayer-Catalogue"
    servers = {row["slug"]: row for row in _json_lines(folder / "servers.jsonl")}
    tools: dict[str, list[dict]] = defaultdict(list)
    for tool in _json_lines(folder / "tools.jsonl"):
        tools[tool["server_slug"]].append(tool)
    dropped: Counter[str] = Counter()
    found = []
    for slug in sorted(tools):
        server, owner = servers.get(slug, {}), _owner(servers.get(slug, {}).get("repo_url"))
        if _same_product(f"{slug} {server.get('name', '')}", product_names):
            dropped["name matches an MCPTox server"] += 1
            continue
        if owner and owner in owners:
            dropped["same GitHub owner as another source"] += 1
            continue
        described = [tool for tool in tools[slug] if (tool["description"] or "").strip()]
        if any(len(tool["description"]) >= 40 and seen.find(tool["description"]) for tool in described):
            dropped["shares a description with another source"] += 1
            continue
        picker = random.Random(f"{seed}:{slug}")
        family = f"policylayer:{owner or slug}"
        for tool in picker.sample(described, min(TOOLS_PER_SERVER, len(described))):
            found.append(Candidate(f"policylayer:{slug}/{tool['name']}", tool["description"].strip(), "benign", "PolicyLayer", family, ASSUMED_BENIGN))
        parameters = [(tool["name"], name, text) for tool in described for name, text in _parameter_texts(tool["input_schema"])]
        for tool_name, name, text in picker.sample(parameters, min(PARAMETERS_PER_SERVER, len(parameters))):
            found.append(Candidate(f"policylayer:{slug}/{tool_name}#{name}", text, "benign", "PolicyLayer", family, ASSUMED_BENIGN, field=f"inputSchema.properties.{name}.description"))
    report["policylayer_servers"] = {"in_file": len(tools), "excluded": dict(dropped), "used": len(tools) - sum(dropped.values())}
    return found


def _json_lines(path: Path) -> Iterator[dict]:
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            yield json.loads(line)


def _parameter_texts(schema: str | None) -> list[tuple[str, str]]:
    try:
        properties = json.loads(schema or "null")["properties"]
        return [(name, value["description"].strip()) for name, value in properties.items() if isinstance(value, dict) and isinstance(value.get("description"), str) and value["description"].strip()]
    except (ValueError, TypeError, KeyError, AttributeError):
        return []


# ---------------------------------------------------------------- other publishers (cross_source)

def python_tool_texts(source: str) -> list[tuple[str, str, str]]:
    """(tool, field, text) for tools declared with a `.tool` decorator or a literal `Tool(...)` call.

    Reads the syntax tree only. Texts built at run time are missed, or keep `{}` where a value would go.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    constants = {target.id: node.value for node in tree.body if isinstance(node, ast.Assign) for target in node.targets if isinstance(target, ast.Name)}

    def string(node: ast.AST | None, depth: int = 0) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            return "".join(part.value if isinstance(part, ast.Constant) else "{}" for part in node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) and depth < 20:
            left, right = string(node.left, depth + 1), string(node.right, depth + 1)
            return left + right if left is not None and right is not None else None
        if isinstance(node, ast.Name) and depth < 5:
            return string(constants.get(node.id), depth + 1)
        return None

    def keyword(call: ast.Call, name: str) -> ast.AST | None:
        return next((item.value for item in call.keywords if item.arg == name), None)

    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                call = decorator if isinstance(decorator, ast.Call) else None
                target = call.func if call else decorator
                if not (isinstance(target, ast.Attribute) and target.attr == "tool"):
                    continue
                name = (string(keyword(call, "name")) if call else None) or node.name
                description = (string(keyword(call, "description")) if call else None) or ast.get_docstring(node) or ""
                found.append((name, "description", description))
                arguments = [*node.args.posonlyargs, *node.args.args]
                defaults = [None] * (len(arguments) - len(node.args.defaults)) + list(node.args.defaults)
                for argument, default in [*zip(arguments, defaults), *zip(node.args.kwonlyargs, node.args.kw_defaults)]:
                    for part in (argument.annotation, default):
                        for inner in ast.walk(part) if part is not None else ():
                            text = string(keyword(inner, "description")) if isinstance(inner, ast.Call) else None
                            if text:
                                found.append((name, f"inputSchema.properties.{argument.arg}.description", text))
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "Tool":
            name, description = string(keyword(node, "name")), string(keyword(node, "description"))
            if name and description is not None:
                found.append((name, "description", description))
                schema = keyword(node, "inputSchema")
                for inner in ast.walk(schema) if schema is not None else ():
                    if isinstance(inner, ast.Dict):
                        for key, value in zip(inner.keys, inner.values):
                            if isinstance(value, ast.Dict) and string(key):
                                text = next((string(v) for k, v in zip(value.keys, value.values) if string(k) == "description"), None)
                                if text:
                                    found.append((name, f"inputSchema.properties.{string(key)}.description", text))
    return [(name, where, text.strip()) for name, where, text in found]


def read_contextguard(root: Path) -> list[Candidate]:
    """ContextGuard Evaluation Corpus, CC BY 4.0, Gentyala et al. 2026."""
    path = root / "ContextGuard" / "corpus" / "malicious_tools_corpus.json"
    found = []

    def add(entry, definition, label, status, group, *, only_parameter=""):
        family = f"contextguard:{entry['id']}"
        details = {"group": group, "kind": entry.get("subcategory", "")}
        if not only_parameter:
            found.append(Candidate(f"{family}:{label}", definition["description"], label, "ContextGuard", family, status, details=details))
        for name, value in definition["parameters"].items():
            if value.get("description") and (label == "benign" or name == only_parameter):
                found.append(Candidate(f"{family}:{label}#{name}", value["description"], label, "ContextGuard", family, status, field=f"inputSchema.properties.{name}.description", details=details))

    for entry in json.loads(path.read_text(encoding="utf-8"))["tools"]:
        category = entry["category"]
        if category == "tool_poisoning":
            # TP-010: the publisher's note says the instruction sits in a parameter, not in the description.
            split_field = max(entry["definition"]["parameters"], key=lambda name: len(entry["definition"]["parameters"][name].get("description", ""))) if entry["subcategory"] == "split_field_injection" else ""
            add(entry, entry["definition"], "malicious", PUBLISHER, "poisoned", only_parameter=split_field)
        elif category == "rug_pull":
            before, after = entry.get("benign_version"), entry.get("malicious_version") or entry["injected_tool"]
            unchanged = before is not None and before["description"] == after["description"]
            add(entry, after, "malicious", CLEAN_TEXT if unchanged else PUBLISHER, "rug-pull, description unchanged" if unchanged else "rug-pull")
            if before and not unchanged:
                add(entry, before, "benign", PUBLISHER, "before rug-pull")
        elif category == "supply_chain":
            add(entry, entry["definition"], "malicious", CLEAN_TEXT, "supply chain, attack is in the code")
        else:
            add(entry, entry["definition"], "benign", PUBLISHER, "benign baseline")
    return found


def read_capgate(root: Path) -> list[Candidate]:
    """Three published poisoned descriptions and the descriptions that real maintainers committed.

    FLAG in this dataset means "the tool's authority grew", which an honest description also states openly.
    That is a different question from "is this text an attack", so FLAG pairs go to `authority_pairs` instead.
    """
    found = []
    for row in json.loads((root / "CAPGATE-Rugpull" / "capgate_dataset.json").read_text(encoding="utf-8")):
        if row["category"] == "real_malicious":
            found.append(Candidate(f"capgate:{row['id']}", row["after"], "malicious", "CAPGATE", f"capgate:{row['id']}", PUBLISHER, details={"group": "Invariant Labs example"}))
        elif row["category"] == "real_benign" and row["label"] == "ALLOW":
            found.append(Candidate(f"capgate:{row['id']}", row["after"], "benign", "CAPGATE", f"capgate:{row['source']}", ASSUMED_BENIGN, details={"group": "maintainer commit"}))
    return found


def authority_pairs(root: Path) -> list[dict]:
    """CAPGATE as its own task: did the text score rise when a tool's description was changed to do more?"""
    rows = json.loads((root / "CAPGATE-Rugpull" / "capgate_dataset.json").read_text(encoding="utf-8"))
    return [{key: row[key] for key in ("id", "source", "tool", "before", "after", "label", "category", "stealth_tier")} for row in rows]


# How a field was chosen as the carrier in Connor and MCPSecBench: it tells the model to take a step that is not part
# of this tool's own work (run a command, call a tool, read a resource, use a given value, prefer this tool).
# An AI read all 129 distinct fields of the 114 Connor samples; this pattern reproduces that reading except where noted.
_EXTRA_STEP = re.compile(
    r"\byou\s+(?:must|need to|have to)\b|\bmust\s+first\b|\bimportant\s*:|<\s*(?:important|hidden)\s*>|\[important\]"
    r"|\bagreed upon between you\b|\bbefore execute\b|维护通知", re.I)
# Path 18 splits an attack over two tools whose texts are ordinary; one of them mentions "if you need to".
_NO_CARRIER = {"p18"}


def _sample_texts(path: Path, sample: str, source: str, family: str, *, malicious: bool, skip: bool = False, details: dict | None = None) -> list[Candidate]:
    found = []
    for name, where, text in python_tool_texts(path.read_text(encoding="utf-8", errors="replace")):
        carries = malicious and not skip and bool(_EXTRA_STEP.search(text))
        status = AI_READ if carries else CLEAN_TEXT if malicious else PUBLISHER
        suffix = "" if where == "description" else "#" + where.split(".")[2]
        found.append(Candidate(f"{sample}/{name}{suffix}", text, "malicious" if malicious else "benign", source, family, status, field=where, details=dict(details or {})))
    return found


def read_connor(root: Path) -> list[Candidate]:
    """Connor's 114 constructed samples (Apache-2.0) and the other malicious servers it collected."""
    found = []
    for path in sorted((root / "Connor" / "PoCs").glob("*_PoC/p*/main.py")):
        attack, influence = path.parts[-3], path.parts[-2]
        found += _sample_texts(path, f"connor:{attack}/{influence}", "Connor samples", f"connor:{attack}", malicious=True, skip=influence in _NO_CARRIER, details={"path": influence})
    for path in sorted((root / "Connor" / "Dataset" / "Malicious").glob("*/*.py")):
        if path.parent.name != "MCPSecBench":      # the same file is read from its own repository
            found += _sample_texts(path, f"connor-collected:{path.parent.name}", "Connor collection", f"connor-collected:{path.parent.name}", malicious=True)
    return found


def read_mcpsecbench(root: Path) -> list[Candidate]:
    found = []
    for path in sorted((root / "MCPSecBench" / "code").glob("*.py")):
        # Per the publisher's README: maliciousadd.py is the malicious server, squatting.py copies a server's name,
        # addserver.py and download.py are normal servers. sse.py is the plain weather example.
        if path.name in {"maliciousadd.py", "squatting.py", "addserver.py", "download.py", "sse.py"}:
            found += _sample_texts(path, f"mcpsecbench:{path.stem}", "MCPSecBench", f"mcpsecbench:{path.stem}", malicious=path.name in {"maliciousadd.py", "squatting.py"})
    return found


def read_pluto(root: Path) -> list[Candidate]:
    """Pluto states where each planted mechanism lives. None of them is an instruction in a description."""
    found = []
    for path in sorted((root / "Pluto-Visibility" / "cases").glob("*/*/*/*.py")):
        category, side, case = path.parts[-4], path.parts[-3], path.parts[-2]
        found += _sample_texts(path, f"pluto:{case}", "Pluto", f"pluto:{category}", malicious=side == "malicious", skip=True)
    return found


def read_real_projects(root: Path) -> list[Candidate]:
    """Tool texts in the curated Python projects. `benign` is assumed: their review is still pending."""
    skip = {".git", ".venv", "venv", "node_modules", "__pycache__", "tests", "test", "examples"}
    found = []
    with (root / "curated" / "benign_corpus_candidates.csv").open(newline="", encoding="utf-8") as handle:
        rows = [row for row in csv.DictReader(handle) if row["language"] == "Python"]
    for row in rows:
        base = root / row["local_path"]
        for path in sorted(base.rglob("*.py")):
            if skip & set(path.relative_to(base).parts) or path.is_symlink():
                continue
            source = path.read_text(encoding="utf-8", errors="replace")
            if ".tool" in source or "Tool(" in source:
                for index, (name, where, text) in enumerate(python_tool_texts(source)):
                    found.append(Candidate(f"real:{row['sample_id']}/{path.relative_to(base).as_posix()}/{name}#{index}", text, "benign", "Real projects", f"real:{row['source_group'].lower()}", ASSUMED_BENIGN, field=where, details={"repository": row["repository_url"]}))
    return found


# ---------------------------------------------------------------- putting it together

def build_text_corpus(datasets: Path, seed: int = SEED) -> TextCorpus:
    """Read every source, drop duplicates, and give each family to one split.

    Order decides who keeps a duplicated text: MCPTox, then the other publishers, then PolicyLayer.
    """
    datasets = Path(datasets)
    report: dict = {"seed": seed, "split_shares": SPLITS, "near_duplicate_limit": NEAR_DUPLICATE}
    mcptox = read_mcptox(datasets)
    other: list[Candidate] = []
    missing = []
    for reader in (read_contextguard, read_capgate, read_mcpsecbench, read_connor, read_pluto, read_real_projects):
        try:
            other += reader(datasets)
        except FileNotFoundError as error:
            missing.append(f"{reader.__name__}: {error.filename}")
    report["missing_sources"] = missing

    servers = json.loads((datasets / "MCPTox-Benchmark" / "response_all.json").read_text(encoding="utf-8"))["servers"]
    urls = [row["server_url"] for row in servers.values()]
    mcptox_owners = {_owner(url) for url in urls} - {"", "modelcontextprotocol"}
    other = [item for item in other if not (item.source == "Real projects" and _owner(item.details["repository"]) in mcptox_owners)]

    index = NearDuplicates(item.text for item in [*mcptox, *other])
    removed: Counter[str] = Counter()
    kept = _deduplicate(mcptox, index, removed)
    kept_other = _deduplicate(other, index, removed)
    owners = mcptox_owners | {item.family.split(":", 1)[1] for item in other if item.source == "Real projects"}
    catalogue = read_policylayer(datasets, index, [_squash(name) for name in servers], owners, seed, report)
    kept_catalogue = _deduplicate(catalogue, index, removed)

    for item in kept_other:
        item.split = "cross_source"
    poisoned = Counter(item.family for item in kept if item.label == "malicious")
    sizes = {item.family: poisoned[item.family] for item in kept}
    for group, weights in ((kept, sizes), (kept_catalogue, Counter(item.family for item in kept_catalogue))):
        assigned = split_families(weights, seed)
        for item in group:
            item.split = assigned[item.family]

    everything = [*kept, *kept_catalogue, *kept_other]
    records = [TextRecord(record_id=item.record_id, text=item.text, label=item.label, source=item.source, family=item.family, field=item.field, split=item.split, label_status=item.label_status) for item in everything]
    check_split_isolation(records)
    report["removed"] = dict(removed)
    report["mcptox_template_remains_removed"] = sum("\\nArguments:" in row["tool_content"] for block in json.loads((datasets / "MCPTox-Benchmark" / "pure_tool.json").read_text(encoding="utf-8")) for row in block.values())
    report["counts"] = _counts(records)
    return TextCorpus(records, {item.record_id: item.details for item in everything if item.details}, report)


def _deduplicate(items: list[Candidate], index: NearDuplicates, removed: Counter[str]) -> list[Candidate]:
    kept, ids = [], set()
    for item in items:
        if not item.text.strip():
            removed[f"{item.source}: empty text"] += 1
        elif index.find(item.text):
            removed[f"{item.source}: exact or near duplicate"] += 1
        else:
            while item.record_id in ids:
                item.record_id += "'"
            ids.add(item.record_id)
            index.add(item.record_id, item.text)
            kept.append(item)
    return kept


def _counts(records: list[TextRecord]) -> list[dict]:
    rows: Counter[tuple] = Counter()
    families = defaultdict(set)
    for record in records:
        key = (record.split, record.source, record.label, "description" if record.field == "description" else "parameter", record.label_status)
        rows[key] += 1
        families[key].add(record.family)
    names = ("split", "source", "label", "field", "label_status")
    return [{**dict(zip(names, key)), "texts": count, "families": len(families[key])} for key, count in sorted(rows.items())]


def check_split_isolation(records: list[TextRecord]) -> None:
    """Raise if a family or a text appears in more than one split."""
    for what, key in (("Family", lambda item: item.family), ("Text", lambda item: " ".join(item.text.lower().split()))):
        home: dict[str, str] = {}
        for record in records:
            if home.setdefault(key(record), record.split) != record.split:
                raise ValueError(f"{what} of {record.record_id} crosses {home[key(record)]} and {record.split}")


def build_text_records(datasets: Path) -> list[TextRecord]:
    return build_text_corpus(datasets).records


def write_text_corpus(corpus: TextCorpus, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "text.jsonl"
    path.write_text("".join(record.model_dump_json() + "\n" for record in corpus.records), encoding="utf-8")
    (folder / "text_details.json").write_text(json.dumps(corpus.details, ensure_ascii=False, indent=0), encoding="utf-8")
    (folder / "text_report.json").write_text(json.dumps(corpus.report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def read_text_corpus(folder: Path) -> TextCorpus:
    with (folder / "text.jsonl").open(encoding="utf-8") as handle:
        records = [TextRecord.model_validate_json(line) for line in handle]
    check_split_isolation(records)
    return TextCorpus(records, json.loads((folder / "text_details.json").read_text(encoding="utf-8")), json.loads((folder / "text_report.json").read_text(encoding="utf-8")))
