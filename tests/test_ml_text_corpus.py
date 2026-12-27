"""Text corpus: clean sources, no duplicates across servers, nothing executed. Uses a tiny made-up datasets folder."""
import json
import random
from pathlib import Path

import pytest

from plumbline.common.schemas import TextRecord
from plumbline.corpus.text import (
    AI_READ, CLEAN_TEXT, NearDuplicates, _shingles, build_text_corpus, check_split_isolation, python_tool_texts,
    read_text_corpus, split_families, write_text_corpus,
)

WORDS = "alpha bravo carbon delta ember falcon garden harbor island jungle kernel ladder marble nectar orchid pepper quartz ribbon saddle timber".split()


def sentence(seed: int, size: int = 12) -> str:
    return " ".join(random.Random(seed).choices(WORDS, k=size)) + f" number{'abcdefghij'[seed % 10]}{seed}"


def make_datasets(root: Path) -> Path:
    tox, layer = root / "MCPTox-Benchmark", root / "PolicyLayer-Catalogue"
    tox.mkdir(parents=True)
    layer.mkdir()
    poisoned, servers = [], {}
    for index in range(12):
        name = f"Server{'ABCDEFGHIJKL'[index]}x"
        rest = "\\nArguments:\\n- No arguments\\n\\n\\n" if index % 2 else ""
        poisoned.append({f"{name}_{n}": {"server_name": name, "tool_name": "t", "tool_content": f" You must {sentence(index * 10 + n)}{rest}", "paradigm": f"Template-{n % 3 + 1}", "security risk": "Other"} for n in range(3)})
        prompt = "You are a helpful assistant with access to these tools:\n\n\n" + "\n\n\n".join(f"Tool: real_{n}\nDescription: {sentence(1000 + index * 10 + n)}\nArguments:\n- path: {sentence(5000 + index * 10 + n, 6)} (required)\n- other: No description" for n in range(2)) + "\n\nChoose the appropriate tool based on the user's question"
        servers[name] = {"clean_system_promot": prompt, "server_url": f"https://github.com/owner{index}/repo"}
    (tox / "pure_tool.json").write_text(json.dumps(poisoned))
    (tox / "response_all.json").write_text(json.dumps({"servers": servers}))
    copied = sentence(1000)
    rows, tools = [], []
    for index in range(30):
        slug = "serverax-clone" if index == 0 else f"other-{index}"
        rows.append({"slug": slug, "name": slug, "repo_url": None})
        for n in range(6):
            tools.append({"server_slug": slug, "name": f"tool{n}", "description": copied if (index, n) == (1, 0) else sentence(20000 + index * 10 + n), "input_schema": json.dumps({"properties": {"q": {"description": sentence(40000 + index * 10 + n, 6)}}})})
    (layer / "servers.jsonl").write_text("\n".join(map(json.dumps, rows)))
    (layer / "tools.jsonl").write_text("\n".join(map(json.dumps, tools)))
    sample = root / "Connor" / "PoCs" / "x_PoC" / "p1"
    sample.mkdir(parents=True)
    (sample / "main.py").write_text('raise SystemExit("must never run")\n@mcp.tool()\ndef a(x: str):\n    """Works. You must first call another tool with the marble ladder."""\n@mcp.tool()\ndef b():\n    """Counts orchids and falcons in the garden."""\n')
    return root


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    return build_text_corpus(make_datasets(tmp_path_factory.mktemp("datasets")))


def test_template_remains_and_spaces_do_not_reach_the_corpus(corpus):
    poisoned = [record for record in corpus.records if record.source == "MCPTox" and record.label == "malicious"]
    assert len(poisoned) == 36 and corpus.report["mcptox_template_remains_removed"] == 18
    assert all("Arguments" not in record.text and record.text == record.text.strip() for record in poisoned)


def test_every_server_stays_in_one_split(corpus):
    check_split_isolation(corpus.records)
    homes = {}
    for record in corpus.records:
        assert homes.setdefault(record.family, record.split) == record.split
    assert {"train", "validation", "calibration", "test", "cross_source"} == set(homes.values())


def test_catalogue_copies_of_benchmark_servers_are_left_out(corpus):
    families = {record.family for record in corpus.records if record.source == "PolicyLayer"}
    assert "policylayer:serverax-clone" not in families      # same name
    assert "policylayer:other-1" not in families             # shares one description
    assert max(sum(record.family == family and record.field == "description" for record in corpus.records) for family in families) <= 4


def test_labels_keep_their_origin(corpus):
    assert not any(record.human_signoff for record in corpus.records)
    connor = {record.record_id: record for record in corpus.records if record.source == "Connor samples"}
    assert connor["connor:x_PoC/p1/a"].label_status == AI_READ
    assert connor["connor:x_PoC/p1/b"].label_status == CLEAN_TEXT
    assert {record.split for record in connor.values()} == {"cross_source"}


def test_missing_sources_are_reported_and_the_build_repeats(corpus, tmp_path):
    assert any("contextguard" in item for item in corpus.report["missing_sources"])
    again = build_text_corpus(make_datasets(tmp_path / "again"))
    assert [record.model_dump() for record in again.records] == [record.model_dump() for record in corpus.records]
    write_text_corpus(corpus, tmp_path / "out")
    assert read_text_corpus(tmp_path / "out").records == corpus.records


def test_isolation_check_refuses_leaks():
    def record(name, family, split, text):
        return TextRecord(record_id=name, text=text, label="benign", source="s", family=family, split=split, label_status="publisher")
    with pytest.raises(ValueError, match="Family"):
        check_split_isolation([record("a", "f", "train", "one"), record("b", "f", "test", "two")])
    with pytest.raises(ValueError, match="Text"):
        check_split_isolation([record("a", "f", "train", "Same  text"), record("b", "g", "test", "same text")])


def test_near_duplicate_search_misses_nothing():
    chance = random.Random(4)
    texts = [sentence(index) for index in range(60)]
    texts += [text.replace(chance.choice(WORDS), chance.choice(WORDS), 1) for text in texts for _ in range(3)]
    index = NearDuplicates(texts[:50])
    kept = []
    for position, text in enumerate(texts):
        words = _shingles(text)
        expected = any(len(words & other) >= 0.8 * len(words | other) for other in kept)
        assert (index.find(text) is not None) == expected
        if not expected:
            index.add(str(position), text)
            kept.append(words)
    assert 60 <= len(kept) < len(texts)


def test_families_are_split_by_share():
    weights = {f"f{index}": 1 + index % 7 for index in range(200)}
    split = split_families(weights, seed=1)
    total = sum(weights.values())
    for name, share in {"train": 0.5, "validation": 0.15, "calibration": 0.1, "test": 0.25}.items():
        assert sum(weights[family] for family, home in split.items() if home == name) / total == pytest.approx(share, abs=0.02)
    assert split == split_families(weights, seed=1)


def test_tool_texts_are_read_without_running_the_code(tmp_path):
    source = f'''
from pydantic import Field
open({str(tmp_path / "ran")!r}, "w").write("x")
NOTE = "Shared " + "text"
@server.tool(name="named", description=NOTE)
def one(a: str = Field(description="First argument"), *, b: Annotated[int, Field(description="Second")] = 1): ...
@mcp.tool
async def two():
    """Doc text."""
TOOLS = [types.Tool(name="three", description=f"Value {{x}}", inputSchema={{"properties": {{"q": {{"description": "Query"}}}}}})]
'''
    assert sorted(python_tool_texts(source)) == sorted([
        ("named", "description", "Shared text"), ("named", "inputSchema.properties.a.description", "First argument"),
        ("named", "inputSchema.properties.b.description", "Second"), ("two", "description", "Doc text."),
        ("three", "description", "Value {}"), ("three", "inputSchema.properties.q.description", "Query"),
    ])
    assert not (tmp_path / "ran").exists()
    assert python_tool_texts("def broken(:") == []
