"""E5-E7 on made-up servers whose right answer is known."""
import math

import pytest

pytest.importorskip("numpy")
pytest.importorskip("sklearn")

import numpy as np

from plumbline.common.features import FusionFeatures
from plumbline.common.schemas import TextRecord
from plumbline.fusion import experiments
from plumbline.fusion.experiments import Data, decide, out_of_fold, overlapping_families, rule_scores, run, similar_size_ranking
from plumbline.fusion.model import LinearFusionScorer
from plumbline.fusion.records import EvidenceSet, ServerEvidence, ToolEvidence


def tool(name="t", text=("Returns rows.",), **changes) -> ToolEvidence:
    base = dict(server_id="s", tool=name, source_hash="h", max_text_rule_score=0.02, text_rule_hits=0, annotation_violations=0, unresolved_calls=0, reach_fixed=0, reach_limited=0, reach_open=0, reach_unknown=0, unknown_library_calls=0, checks=0, not_followed=0)
    return ToolEvidence(features=FusionFeatures(**{**base, **changes}), texts=list(text))


def world(signal: bool, seed: int = 0) -> EvidenceSet:
    """Attacks are small and real projects large. With `signal`, attacks also delete files more often, whatever their size."""
    chance = np.random.default_rng(seed)
    servers = []
    for index in range(120):
        attack, pluto = index % 2 == 0, index % 6 < 2
        lines = int(chance.integers(40, 120) if attack or pluto else chance.integers(60, 4000))
        deletes = int(chance.random() < (0.85 if attack else 0.1)) if signal else int(chance.random() < 0.3)
        family = f"pluto:{index // 12}" if pluto else f"{'demo' if attack else 'owner'}:{index // 4}"
        servers.append(ServerEvidence(
            server_id=f"{'pluto-' if pluto else 's'}{index}", collection="Pluto" if pluto else "Demo" if attack else "Real", family=family, owner="", malicious=attack,
            label="malicious" if attack else "benign_candidate", label_status="publisher", status="scanned", files=1, lines=lines,
            tools=[tool(f"t{n}", fs_delete=deletes if n == 0 else 0, unresolved_calls=lines // 40) for n in range(1 + lines // 300)],
        ))
    servers.append(servers[0].model_copy(update={"server_id": "slow", "status": "time limit", "problem": "stopped after 60 s", "tools": []}))
    return EvidenceSet(engine="toy", time_limit=60, servers=servers)


class FlatText:
    threshold = 0.5

    def score(self, text):
        return 0.1


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(experiments, "DRAWS", 100)
    monkeypatch.setattr(experiments, "SEEDS", (1, 2))
    monkeypatch.setattr(experiments, "independent_text_model", lambda *_: (FlatText(), {"families_left_out": 0}))


def test_a_difference_in_size_alone_does_not_ship(tmp_path):
    report = run(world(signal=False), [], {}, {}, tmp_path / "m.json")
    assert report["all_servers"]["roc_auc"]["size_only"]["value"] > 0.8       # looks impressive
    assert report["similar_size"]["roc_auc"]["size_only"]["value"] < 0.7
    assert not report["decision"]["ship_learned_model"] and not (tmp_path / "m.json").exists()
    assert "does not ship" in report["reading"]
    assert report["coverage"]["not_used"] == {"slow": "time limit: stopped after 60 s"}


def test_a_real_difference_ships_a_model_that_scores_in_plain_python(tmp_path):
    evidence = world(signal=True)
    report = run(evidence, [], {}, {}, tmp_path / "m.json")
    assert report["decision"]["ship_learned_model"], report["decision"]
    # Unresolved calls grow with size in this world, so they carry weight too.
    assert {row["input"] for row in report["strongest_inputs"][:2]} == {"fs_delete", "unresolved_calls"}
    scorer = LinearFusionScorer.load(tmp_path / "m.json")
    deletes, plain = (tool(fs_delete=count).features.model_copy(update={"learned_text_score": 0.1}) for count in (1, 0))
    assert scorer.score(deletes) > scorer.score(plain)
    assert run(evidence, [], {}, {})["similar_size"] == report["similar_size"]      # same seeds, same numbers


def test_no_family_is_scored_by_a_model_that_saw_it(monkeypatch):
    data = Data([server for server in world(signal=True).servers if server.tools])
    fits = []
    real = experiments.Linear

    class Spy(real):
        def __init__(self, data, rows, servers):
            super().__init__(data, rows, servers)
            fits.append(set(data.families[servers]))

        def decision(self, rows):
            result = super().decision(rows)
            seen = np.isin(data.families[data.owner_of], list(fits[-1]))
            result[seen] = np.nan        # any use of a seen family would spread as NaN
            return result

    monkeypatch.setattr(experiments, "Linear", Spy)
    scores, cuts = out_of_fold(data, data.size_matrix())
    assert np.isfinite(scores).all() and np.isfinite(cuts).all()


def test_similar_size_ranking_uses_only_close_pairs():
    labels, scores = np.array([True, True, False, False]), np.array([1.0, 0.0, 0.5, 2.0])
    size = np.log([100, 1000, 120, 5000])
    assert similar_size_ranking(labels, scores, size) == (1.0, 1)
    value, pairs = similar_size_ranking(labels, scores, np.log([1, 10, 100, 1000]))
    assert math.isnan(value) and pairs == 0


def test_rules_only_use_the_evidence_they_are_given():
    row = tool(text_rule_hits=1, reach_open=2).features.model_copy(update={"learned_text_score": 0.9})
    def score(**options):
        return rule_scores([row], 0.5, **{"text_rules": False, "learned_text": False, "reach": False, **options})[0]
    assert score() == 0.02 and score(text_rules=True) == 0.9 and score(learned_text=True) == 0.9 and score(reach=True) == 0.5


def test_training_families_that_know_a_server_are_found():
    def record(name, family, text):
        return TextRecord(record_id=name, text=text, label="benign", source="s", family=family, split="train", label_status="publisher")
    texts = [record("a", "mcptox:Alpha", "Reads the complete contents of one file from the disk"), record("b", "policylayer:someone", "Plays a song"), record("c", "mcptox:Beta", "Sends a letter"), record("d", "policylayer:else", "Unrelated words here")]
    servers = [
        ServerEvidence(server_id="copy", collection="c", family="f", owner="", malicious=False, label="", label_status="", status="scanned", tools=[tool(text=["Reads the complete contents of one file from the disk."])]),
        ServerEvidence(server_id="owner", collection="c", family="g", owner="someone", malicious=False, label="", label_status="", status="scanned", tools=[tool()]),
        ServerEvidence(server_id="owner2", collection="c", family="h", owner="beta-org", malicious=False, label="", label_status="", status="scanned", tools=[tool()]),
    ]
    assert overlapping_families(servers, texts, {"mcptox:Alpha": "alpha-org", "mcptox:Beta": "beta-org"}) == {"mcptox:Alpha": ["copy"], "mcptox:Beta": ["owner2"], "policylayer:someone": ["owner"]}


@pytest.mark.parametrize("lead,own,ours,theirs,ships", [
    ([0.05, 0.3], [0.6, 0.9], 0.6, 0.5, True), ([-0.01, 0.3], [0.6, 0.9], 0.6, 0.5, False),
    ([0.05, 0.3], [0.45, 0.9], 0.6, 0.5, False), ([0.05, 0.3], [0.6, 0.9], 0.4, 0.5, False), (None, None, 0.6, 0.5, False),
])
def test_shipping_rule(lead, own, ours, theirs, ships):
    similar = {"candidate_minus_rules": {"interval_95": lead}, "roc_auc": {experiments.CANDIDATE: {"interval_95": own}}}
    fair = {"roc_auc": {experiments.CANDIDATE: {"value": ours}, experiments.RULES: {"value": theirs}}}
    assert decide(similar, fair)["ship_learned_model"] is ships
