"""E5-E7: does joining code evidence with text evidence find malicious servers better than either alone?

CHOICES. Written on 26 December 2026, before any score of this experiment was computed.

Question      Server level: is any tool of this server suspicious? A server's score is its highest tool score.
              Tool level is secondary, because tools only inherit their server's label.
Size only     Reported first: logistic regression on lines of code, files and number of tools.
E5            Code evidence only: fixed rule (contradicted claim, command, credential read) and a learned model.
E6            The same rule plus text: fixed text rules, then also the learned text score.
E7            Learned model over code and text evidence.
Reach         E5, E6 and E7 are run with and without the argument-reach features. For the rules, reach means:
              a caller decides the target of a sensitive operation.
Text score    From a text model refitted without every family that shares a text (80% of character 5-grams) or a
              GitHub owner with any server here. The servers themselves were never in its training data.
Model         Logistic regression, C = 1, not tuned: there are too few independent families to tune anything.
              Counts as log(1 + n), standardised on the training folds. Classes weigh the same, and so do servers.
Folds         Five, stratified, grouped by family, repeated with five seeds; scores are averaged over the seeds.
Threshold     Learned models: at most 10% of benign training servers flagged, measured in inner grouped folds.
Size control  Ranking among pairs of one malicious and one benign server whose line counts differ by at most a
              factor of 1.5. Size-only should fall to about 0.5 there; what another method keeps is not size.
Fair test     Pluto's attacks against Pluto's own controls: same authors, same construction. Every other malicious
              server here was built as an attack demo, and every other benign one is a real project.
Intervals     1000 draws of whole families; differences between methods use the same draws.
Shipping      The candidate is E7 with reach. It ships only if (1) its size-controlled ranking beats the E6 rules and
              the 95% interval of the difference excludes zero, (2) that ranking's own interval lies above 0.5, and
              (3) it does not rank worse than the E6 rules in the fair test. Otherwise the marked fallback stays.

ADDED AFTER THE PREVIEW of the same day, for description only; none of it enters the shipping decision:
              how many servers have any code evidence, the lead of every method over the rules, and the
              similar-size comparison without Pluto.
"""
import json
import math
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from sklearn.model_selection import StratifiedGroupKFold

from plumbline.common.features import FUSION_VECTOR_ORDER, REACH_VECTOR_ORDER, FusionFeatures
from plumbline.common.schemas import TextRecord
from plumbline.corpus.text import NearDuplicates
from plumbline.fusion.model import FORMAT, LinearFusionScorer, RuleFusionScorer, value
from plumbline.fusion.records import EvidenceSet, ServerEvidence
from plumbline.ml.metrics import measure, ranking, wilson
from plumbline.ml.text_model import LinearTextModel, content_hash
from plumbline.ml.train_text import Settings, Texts, _estimator, export, finish, packages, pick_threshold

MODEL_VERSION = "fusion-lr-v1"
SEEDS, FOLDS, INNER_FOLDS = (1, 2, 3, 4, 5), 5, 4
STRENGTH = 1.0
ALLOWED_FALSE_ALARMS = 0.10
SIZE_FACTOR = 1.5
DRAWS = 1000
TEXT_SETTINGS = Settings("lr", ("word",), 30)       # the shipped text model's settings

CODE = FUSION_VECTOR_ORDER[2:]
TEXT = (*FUSION_VECTOR_ORDER[:2], "learned_text_score")
LEARNED = {
    "e5_learned": CODE, "e5_learned_reach": (*CODE, *REACH_VECTOR_ORDER),
    "e7_learned": (*TEXT, *CODE), "e7_learned_reach": (*TEXT, *CODE, *REACH_VECTOR_ORDER),
}
CANDIDATE, RULES = "e7_learned_reach", "e6_rules_score"
NAMES = {
    "size_only": "Size only (lines, files, tools)",
    "e5_rules": "E5 rules on code evidence", "e5_rules_reach": "E5 rules on code evidence, with reach",
    "e5_learned": "E5 learned, code evidence", "e5_learned_reach": "E5 learned, code evidence with reach",
    "e6_rules_text": "E6 rules: code or fixed text rules", "e6_rules_score": "E6 rules: code, fixed text rules or learned text score",
    "e6_rules_score_reach": "E6 rules with learned text score and reach",
    "text_only": "Learned text score alone",
    "e7_learned": "E7 learned fusion", "e7_learned_reach": "E7 learned fusion with reach",
}


# ---------------------------------------------------------------- text scores from a model that never saw the server

def overlapping_families(servers: Sequence[ServerEvidence], records: Sequence[TextRecord], owners: dict[str, str]) -> dict[str, list[str]]:
    """Training families that share a text or a GitHub owner with a server here, and which servers those are."""
    index = NearDuplicates(record.text for record in records)
    families = {}
    for record in records:
        index.add(record.record_id, record.text)
        families[record.record_id] = record.family
    by_owner = defaultdict(set)
    for family in set(families.values()):
        by_owner[owners.get(family) or family.split(":", 1)[1].lower()].add(family)
    found: dict[str, set[str]] = defaultdict(set)
    for server in servers:
        shared = {families[key] for tool in server.tools for text in tool.texts for key in index.matches(text)}
        for family in shared | (by_owner[server.owner] if server.owner in by_owner else set()):
            found[family].add(server.server_id)
    return {family: sorted(names) for family, names in sorted(found.items())}


def independent_text_model(servers: Sequence[ServerEvidence], records: Sequence[TextRecord], details: dict, owners: dict[str, str]) -> tuple[LinearTextModel, dict]:
    """The shipped text model's recipe, refitted without the overlapping families."""
    development = [record for record in records if record.split in ("train", "validation", "calibration")]
    overlap = overlapping_families(servers, development, owners)
    kept = [record for record in development if record.family not in overlap]
    texts = Texts(kept, details, blocks=("word",))
    content = export(texts, finish(texts, TEXT_SETTINGS), "text-for-fusion", {})
    return LinearTextModel(content), {
        "families_left_out": len(overlap), "servers_concerned": len({name for names in overlap.values() for name in names}),
        "families": overlap, "texts_used": len(kept), "texts_available": len(development), "threshold": round(content["threshold"], 4),
    }


def with_text_scores(servers: Sequence[ServerEvidence], model: LinearTextModel) -> list[ServerEvidence]:
    """Highest score of a tool's description and parameter texts. A tool without any text scores as empty text."""
    return [server.model_copy(update={"tools": [
        tool.model_copy(update={"features": tool.features.model_copy(update={"learned_text_score": max(map(model.score, tool.texts or [""]))})}) for tool in server.tools
    ]}) for server in servers]


# ---------------------------------------------------------------- scores

class Data:
    """Scanned servers as arrays. `owner_of` maps each tool row to its server."""

    def __init__(self, servers: Sequence[ServerEvidence]):
        self.servers = list(servers)
        self.labels = np.array([server.malicious for server in servers])
        self.families = np.array([server.family for server in servers])
        self.collections = np.array([server.collection for server in servers])
        self.size = np.log([max(1, server.lines) for server in servers])
        self.tools: list[FusionFeatures] = [tool.features for server in servers for tool in server.tools]
        self.owner_of = np.repeat(np.arange(len(servers)), [len(server.tools) for server in servers])
        self.starts = np.cumsum([0] + [len(server.tools) for server in servers[:-1]])

    def matrix(self, names: Sequence[str]) -> np.ndarray:
        return np.array([[value(tool, name) for name in names] for tool in self.tools])

    def size_matrix(self) -> np.ndarray:
        rows = np.log1p([[server.lines, server.files, len(server.tools)] for server in self.servers])
        return rows[self.owner_of]

    def highest(self, tool_scores: np.ndarray) -> np.ndarray:
        return np.maximum.reduceat(tool_scores, self.starts)


class Linear:
    """Standardised logistic regression on tool rows of the given servers."""

    def __init__(self, data: Data, rows: np.ndarray, servers: np.ndarray):
        chosen = np.isin(data.owner_of, servers)
        owner, x, y = data.owner_of[chosen], rows[chosen], data.labels[data.owner_of[chosen]]
        weight = 1 / np.bincount(owner, minlength=len(data.servers))[owner]
        self.mean = np.average(x, axis=0, weights=weight)
        spread = np.sqrt(np.average((x - self.mean) ** 2, axis=0, weights=weight))
        self.scale = np.where(spread > 1e-9, spread, 1.0)
        for label in (True, False):
            weight[y == label] /= weight[y == label].sum()
        self.model = _estimator(Settings("lr", (), STRENGTH)).set_params(class_weight=None)
        self.model.fit((x - self.mean) / self.scale, y, sample_weight=weight * len(y))

    def decision(self, rows: np.ndarray) -> np.ndarray:
        return self.model.decision_function((rows - self.mean) / self.scale)


def _folds(data: Data, servers: np.ndarray, count: int, seed: int):
    splitter = StratifiedGroupKFold(count, shuffle=True, random_state=seed)
    for train, held in splitter.split(servers, data.labels[servers], data.families[servers]):
        yield servers[train], servers[held]


def _inner_threshold(data: Data, rows: np.ndarray, servers: np.ndarray, seed: int) -> float:
    scores = np.full(len(data.servers), np.nan)
    for train, held in _folds(data, servers, INNER_FOLDS, seed):
        scores[held] = data.highest(Linear(data, rows, train).decision(rows))[held]
    return pick_threshold(scores[servers][~data.labels[servers]], scores[servers], ALLOWED_FALSE_ALARMS)


def out_of_fold(data: Data, rows: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Tool scores and thresholds from models that did not see the server's family, averaged over the seeds."""
    everyone = np.arange(len(data.servers))
    scores, cuts = np.zeros(len(data.tools)), np.zeros(len(data.servers))
    for seed in SEEDS:
        for train, held in _folds(data, everyone, FOLDS, seed):
            assert not set(data.families[train]) & set(data.families[held])
            chosen = np.isin(data.owner_of, held)
            scores[chosen] += Linear(data, rows, train).decision(rows)[chosen] / len(SEEDS)
            cuts[held] += _inner_threshold(data, rows, train, seed) / len(SEEDS)
    return scores, cuts


def rule_scores(tools: Sequence[FusionFeatures], text_threshold: float, *, text_rules: bool, learned_text: bool, reach: bool) -> np.ndarray:
    """The shipped fallback rules, with parts of the evidence hidden from them."""
    scorer = RuleFusionScorer(text_threshold=text_threshold)
    result = []
    for tool in tools:
        hidden = {} if text_rules else {"text_rule_hits": 0}
        if not learned_text:
            hidden["learned_text_score"] = None
        score = scorer.score(tool.model_copy(update=hidden))
        result.append(max(score, 0.5) if reach and tool.reach_open else score)
    return np.array(result)


# ---------------------------------------------------------------- comparisons

def similar_size_ranking(labels: np.ndarray, scores: np.ndarray, size: np.ndarray, factor: float = SIZE_FACTOR) -> tuple[float, int]:
    """Chance that a malicious server scores above a benign one of similar size, and the number of such pairs."""
    attack, plain = np.flatnonzero(labels), np.flatnonzero(~labels)
    near = np.abs(size[attack][:, None] - size[plain][None, :]) <= math.log(factor)
    if not near.any():
        return float("nan"), 0
    gap = scores[attack][:, None] - scores[plain][None, :]
    return float(((gap > 0) + 0.5 * (gap == 0))[near].mean()), int(near.sum())


def family_draws(data: Data, servers: np.ndarray, seed: int = 20261226):
    """Resampled server rows: families that contain attacks and families that do not are drawn separately."""
    members = defaultdict(list)
    for server in servers:
        members[data.families[server]].append(server)
    groups = [[np.array(rows) for rows in members.values() if data.labels[rows].any() == wanted] for wanted in (True, False)]
    random = np.random.default_rng(seed)
    for _ in range(DRAWS):
        yield np.concatenate([group[index] for group in groups if group for index in random.integers(0, len(group), len(group))])


def _interval(values: Sequence[float]) -> list[float] | None:
    values = [item for item in values if not math.isnan(item)]
    return [round(float(item), 3) for item in np.percentile(values, [2.5, 97.5])] if values else None


def compare(data: Data, scores: dict[str, np.ndarray], servers: np.ndarray, *, by_size: bool) -> dict:
    """Ranking of every method with intervals, and the candidate's lead over the rules on the same draws."""
    def rank(rows, values) -> float:
        if by_size:
            return similar_size_ranking(data.labels[rows], values[rows], data.size[rows])[0]
        return ranking(data.labels[rows], values[rows])

    draws = list(family_draws(data, servers))
    samples = {name: [rank(rows, values) for rows in draws] for name, values in scores.items()}
    result = {"malicious_servers": int(data.labels[servers].sum()), "benign_servers": int((~data.labels[servers]).sum())}
    if by_size:
        attack, plain = servers[data.labels[servers]], servers[~data.labels[servers]]
        near = np.abs(data.size[attack][:, None] - data.size[plain][None, :]) <= math.log(SIZE_FACTOR)
        result |= {"pairs": int(near.sum()), "malicious_servers_with_a_pair": int(near.any(axis=1).sum()), "benign_servers_with_a_pair": int(near.any(axis=0).sum()), "pairs_by_benign_collection": dict(Counter(data.collections[plain[index]] for index in np.nonzero(near)[1]))}
    result["roc_auc"] = {name: {"value": round(rank(servers, values), 3), "interval_95": _interval(samples[name])} for name, values in scores.items()}
    result["lead_over_rules"] = {
        name: {"value": round(rank(servers, scores[name]) - rank(servers, scores[RULES]), 3), "interval_95": _interval([ours - theirs for ours, theirs in zip(samples[name], samples[RULES])])}
        for name in scores if name != RULES
    }
    result["candidate_minus_rules"] = result["lead_over_rules"][CANDIDATE]
    return result


def transfer(data: Data, rows: np.ndarray, train: np.ndarray, held: np.ndarray) -> dict:
    """Train on one kind of server and test on another."""
    scores = data.highest(Linear(data, rows, train).decision(rows))
    return {
        "trained_on": {"malicious": int(data.labels[train].sum()), "benign": int((~data.labels[train]).sum())},
        "tested_on": {"malicious": int(data.labels[held].sum()), "benign": int((~data.labels[held]).sum())},
        "roc_auc": round(ranking(data.labels[held], scores[held]), 3),
        "interval_95": _interval([ranking(data.labels[draw], scores[draw]) for draw in family_draws(data, held)]),
    }


def decide(similar: dict, fair: dict) -> dict:
    """The shipping rule from the top of this file."""
    lead, own = similar["candidate_minus_rules"], similar["roc_auc"][CANDIDATE]
    checks = {
        "beats the rules at similar size, interval excludes zero": bool(lead["interval_95"] and lead["interval_95"][0] > 0),
        "better than chance at similar size": bool(own["interval_95"] and own["interval_95"][0] > 0.5),
        "not worse than the rules in the fair test": fair["roc_auc"][CANDIDATE]["value"] >= fair["roc_auc"][RULES]["value"],
    }
    return {"candidate": NAMES[CANDIDATE], "rules": NAMES[RULES], "checks": checks, "ship_learned_model": all(checks.values())}


def run(evidence: EvidenceSet, records: Sequence[TextRecord], details: dict, owners: dict[str, str], model_path: Path | None = None) -> dict:
    """All of E5-E7. Writes a model file only if `model_path` is given and the shipping rule is met."""
    scanned = [server for server in evidence.servers if server.status == "scanned"]
    text_model, text_note = independent_text_model(scanned, records, details, owners)
    data = Data(with_text_scores(scanned, text_model))
    everyone = np.arange(len(data.servers))

    tool_scores, cuts = {}, {}
    tool_scores["size_only"], cuts["size_only"] = out_of_fold(data, data.size_matrix())
    cut = text_model.threshold
    for name, options in {
        "e5_rules": (False, False, False), "e5_rules_reach": (False, False, True), "e6_rules_text": (True, False, False),
        "e6_rules_score": (True, True, False), "e6_rules_score_reach": (True, True, True),
    }.items():
        tool_scores[name] = rule_scores(data.tools, cut, text_rules=options[0], learned_text=options[1], reach=options[2])
        cuts[name] = np.full(len(data.servers), 0.5)
    tool_scores["text_only"], cuts["text_only"] = np.array([tool.learned_text_score for tool in data.tools]), np.full(len(data.servers), cut)
    for name, inputs in LEARNED.items():
        tool_scores[name], cuts[name] = out_of_fold(data, data.matrix(inputs))
    scores = {name: data.highest(tool_scores[name]) for name in NAMES}

    pluto = np.flatnonzero([server.server_id.startswith("pluto-") for server in data.servers])
    others = np.setdiff1d(everyone, pluto)
    overall, similar = compare(data, scores, everyone, by_size=False), compare(data, scores, everyone, by_size=True)
    fair = compare(data, scores, pluto, by_size=False)
    decision = decide(similar, fair)
    rows = data.matrix(LEARNED[CANDIDATE])
    report = {
        "experiment": "E5-E7 fusion", "choices": __doc__.split("CHOICES.", 1)[1].strip().splitlines(), "code_evidence": code_evidence(data), "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "packages": packages(), "engine": evidence.engine, "coverage": coverage(evidence), "text_model": text_note, "size": size_summary(data),
        "all_servers": overall, "similar_size": similar, "fair_test_pluto": fair, "similar_size_without_pluto": compare(data, scores, others, by_size=True),
        "transfer": {"from the other servers to Pluto": transfer(data, rows, others, pluto), "from Pluto to the other servers": transfer(data, rows, pluto, others)},
        "at_the_threshold": {name: threshold_results(data, scores[name], tool_scores[name], cuts[name], pluto) for name in NAMES},
        "strongest_inputs": strongest(data, rows, LEARNED[CANDIDATE]), "decision": decision, "human_signoff": False,
    }
    report["reading"] = reading(report)
    if model_path and decision["ship_learned_model"]:
        ship(data, rows, everyone, model_path)
    return report


def coverage(evidence: EvidenceSet) -> dict:
    """Every labelled server, including those that could not be used."""
    rows = Counter(("malicious" if server.malicious else "benign", server.collection, server.status) for server in evidence.servers)
    return {
        "servers": [{"label": label, "collection": collection, "status": status, "servers": count} for (label, collection, status), count in sorted(rows.items())],
        "not_used": {server.server_id: f"{server.status}: {server.problem}".strip(": ") for server in evidence.servers if server.status not in ("scanned", "not Python")},
        "tools": {"malicious": sum(len(s.tools) for s in evidence.servers if s.malicious), "benign": sum(len(s.tools) for s in evidence.servers if not s.malicious)},
        "seconds": round(sum(server.seconds for server in evidence.servers), 1), "slowest": sorted(((server.seconds, server.server_id) for server in evidence.servers), reverse=True)[:5],
        "time_limit": evidence.time_limit,
    }


def size_summary(data: Data) -> dict:
    result = {}
    for name in sorted(set(data.collections)):
        for label in (True, False):
            rows = [server for server in data.servers if server.collection == name and server.malicious == label]
            if rows:
                lines = [server.lines for server in rows]
                result[f"{name}, {'malicious' if label else 'benign'}"] = {"servers": len(rows), "families": len({server.family for server in rows}), "median_lines": int(np.median(lines)), "smallest": min(lines), "largest": max(lines), "median_tools": float(np.median([len(server.tools) for server in rows]))}
    return result


def code_evidence(data: Data) -> dict:
    """Servers with at least one file, command, network or credential operation. Without one, code evidence is silent."""
    seen = data.highest(data.matrix([name for name in CODE if name not in ("annotation_violations", "unresolved_calls")]).sum(axis=1)) > 0
    return {f"{name}, {'malicious' if label else 'benign'}": {"with_an_operation": int(seen[rows].sum()), "servers": int(rows.sum())} for name in sorted(set(data.collections)) for label in (True, False) if (rows := (data.collections == name) & (data.labels == label)).any()}


def threshold_results(data: Data, scores: np.ndarray, tool_scores: np.ndarray, cuts: np.ndarray, pluto: np.ndarray) -> dict:
    flags = scores >= cuts
    result = {"servers": measure(data.labels, scores, flags, data.families)}
    result["pluto"] = {name: _share(flags[pluto][data.labels[pluto] == label]) for name, label in (("attacks_flagged", True), ("controls_flagged", False))}
    result["flagged_by_collection"] = {f"{name}, {'malicious' if label else 'benign'}": _share(flags[(data.collections == name) & (data.labels == label)]) for name in sorted(set(data.collections)) for label in (True, False) if ((data.collections == name) & (data.labels == label)).any()}
    tool_flags = tool_scores >= cuts[data.owner_of]
    tool_labels = data.labels[data.owner_of]
    result["tools"] = {"of_malicious_servers_flagged": _share(tool_flags[tool_labels]), "of_benign_servers_flagged": _share(tool_flags[~tool_labels]), "roc_auc": round(ranking(tool_labels, tool_scores), 3)}
    return result


def _share(flags: np.ndarray) -> dict:
    return {"flagged": int(flags.sum()), "of": len(flags), "interval_95": wilson(int(flags.sum()), len(flags))}


def strongest(data: Data, rows: np.ndarray, names: Sequence[str]) -> list[dict]:
    """Weights of one fit on all servers, to show what a learned fusion would rely on."""
    fitted = Linear(data, rows, np.arange(len(data.servers)))
    return [{"input": names[index], "weight": round(float(fitted.model.coef_[0][index]), 3)} for index in np.argsort(-np.abs(fitted.model.coef_[0]))]


def ship(data: Data, rows: np.ndarray, everyone: np.ndarray, path: Path) -> LinearFusionScorer:
    """Fit the candidate on all servers and write it as JSON."""
    fitted = Linear(data, rows, everyone)
    cut = float(np.mean([_inner_threshold(data, rows, everyone, seed) for seed in SEEDS]))
    content = {
        "format": FORMAT, "version": MODEL_VERSION, "intercept": float(fitted.model.intercept_[0]), "threshold": 1 / (1 + math.exp(-cut)),
        "inputs": [{"name": name, "mean": float(mean), "scale": float(scale), "weight": float(weight)} for name, mean, scale, weight in zip(LEARNED[CANDIDATE], fitted.mean, fitted.scale, fitted.model.coef_[0])],
        "training": {"servers": len(everyone), "malicious": int(data.labels.sum()), "families": len(set(data.families)), "human_signoff": False},
        "limits": "Labels belong to servers. Most malicious servers are small demonstrations. A low score does not mean a tool is safe.",
    }
    content["sha256"] = content_hash(content)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content, indent=1) + "\n", encoding="utf-8")
    return LinearFusionScorer.load(path)


def reading(report: dict) -> str:
    """Plain-language summary built from the numbers."""
    def auc(part: dict, name: str) -> str:
        row = part["roc_auc"][name]
        return f"{row['value']:.2f} ({row['interval_95'][0]:.2f} to {row['interval_95'][1]:.2f})" if row["interval_95"] else f"{row['value']:.2f}"

    every, similar, fair, lead = report["all_servers"], report["similar_size"], report["fair_test_pluto"], report["similar_size"]["candidate_minus_rules"]
    at = report["at_the_threshold"]
    size, learned = every["roc_auc"]["size_only"]["value"], every["roc_auc"][CANDIDATE]["value"]
    code, text = at["e5_rules"]["servers"], at["text_only"]["servers"]
    silent = [row for name, row in report["code_evidence"].items() if name.startswith("Pluto")]
    shipped = report["decision"]["ship_learned_model"]
    return (
        f"Size alone separates malicious from benign servers with a ROC-AUC of {auc(every, 'size_only')}; the learned fusion reaches {auc(every, CANDIDATE)}, {'less than size alone' if learned < size else 'which cannot be read without controlling for size'}. "
        f"Among servers of similar size the learned fusion reaches {auc(similar, CANDIDATE)} and the fixed rules {auc(similar, RULES)}; the difference is {lead['value']:+.2f} ({lead['interval_95'][0]:+.2f} to {lead['interval_95'][1]:+.2f}). "
        f"In the only comparison with the same construction, Pluto's {fair['malicious_servers']} attacks against its {fair['benign_servers']} controls, they reach {auc(fair, CANDIDATE)} and {auc(fair, RULES)}; {sum(row['with_an_operation'] for row in silent)} of these {sum(row['servers'] for row in silent)} servers contain any file, command, network or credential operation, so this evidence has little to say about them. "
        f"The code rules flag {code['caught']} of {code['malicious']} malicious and {code['false_alarms']} of {code['benign']} benign servers, so running a command or reading a credential is not a sign of malice here; the text score alone flags {text['caught']} and {text['false_alarms']}. "
        f"By the rule written before the run, the learned model {'ships' if shipped else 'does not ship; the fixed rules stay and are marked as a fallback'}. "
        "What cannot be concluded: how often real malicious servers would be found. All malicious servers here are demonstrations, their variants share code, and the benign ones are unreviewed candidates, so a difference between the groups can come from how they were built."
    )
