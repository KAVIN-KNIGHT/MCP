"""The final run of E1-E4: scores `test` and `cross_source` with choices that are already fixed.

Every run is logged in the report. If a change follows from these numbers, a later run is no longer an independent
test and the report must say so.
"""
import json
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from plumbline.common.schemas import TextRecord
from plumbline.corpus.text import CLEAN_TEXT, TextCorpus
from plumbline.ml.baselines import LengthOnly, PhraseList
from plumbline.ml.contextguard_patterns import contextguard_score
from plumbline.ml.hardcases import hard_cases
from plumbline.ml.metrics import average_precision, measure, ranking, wilson
from plumbline.ml.text_model import LinearTextModel, sigmoid
from plumbline.ml.train_text import ALLOWED_FALSE_ALARMS, SEED, Method, Settings, Texts, finish, packages
from plumbline.static.text_score import score_field

NAMES = {
    "regex": "E1 Fixed text rules (Review 1)",
    "contextguard": "Base paper: ContextGuard pattern list",
    "length_only": "Shortcut check: number of characters only",
    "phrase_list": "Shortcut check: ten phrases from the training texts",
    "tfidf_lr": "E2 TF-IDF + logistic regression (shipped)",
    "tfidf_svm": "E3 TF-IDF + linear SVM",
    "minilm_lr": "E4 Frozen MiniLM + logistic regression",
    "regex_or_tfidf_lr": "Fixed rules or TF-IDF + logistic regression",
    "ablation_char_lr": "Ablation: character n-grams only",
    "ablation_word_char_lr": "Ablation: word and character n-grams",
    "ablation_unmasked_lr": "Ablation: names, links, quotes and digits left in",
}


class Scorer:
    """Scores and flags for a list of texts."""

    def __init__(self, score: Callable[[list[str]], np.ndarray], threshold: float):
        self.score, self.threshold = score, threshold

    def flags(self, scores: np.ndarray) -> np.ndarray:
        return scores >= self.threshold


def _each(function: Callable[[str], float]) -> Callable[[list[str]], np.ndarray]:
    return lambda texts: np.array([function(text) for text in texts], dtype=float)


def _best_f1_threshold(labels: np.ndarray, scores: np.ndarray) -> float:
    def f1(cut: float) -> float:
        flagged = scores >= cut
        return 2 * (labels & flagged).sum() / (labels.sum() + flagged.sum())
    return float(max(sorted(set(scores)), key=f1))


def _plain(text: str) -> str:
    return " ".join(text.lower().split())


def build_scorers(development: Sequence[TextRecord], details: dict, choices: dict, model: LinearTextModel, embed: Callable | None) -> dict[str, Scorer]:
    """All methods, fitted on `train` and tuned on `validation`. `development` must not contain other splits' texts."""
    if not {record.split for record in development} <= {"train", "validation", "calibration"}:
        raise ValueError("Held-out texts must not reach a fit or a threshold")
    chosen = {name: Settings(value["kind"], tuple(value["blocks"]), value["strength"]) for name, value in choices["chosen"].items()}
    train = [record for record in development if record.split == "train" and record.field == "description"]
    validation = [record for record in development if record.split == "validation" and record.field == "description"]
    texts, labels = [record.text for record in train], [record.label == "malicious" for record in train]
    length, phrases = LengthOnly(texts, labels), PhraseList(texts, labels)
    validation_labels = np.array([record.label == "malicious" for record in validation])

    def rules(text: str) -> float:
        return score_field(text, "text").rule_score

    scorers = {
        "regex": Scorer(_each(rules), 0.5),
        "contextguard": Scorer(_each(contextguard_score), 0.05),        # any hit counts, as in the authors' code
        "length_only": Scorer(_each(length.score), _best_f1_threshold(validation_labels, _each(length.score)([record.text for record in validation]))),
        "phrase_list": Scorer(_each(phrases.score), 1e-9),
        "tfidf_lr": Scorer(_each(model.score), model.threshold),
    }
    scorers["phrase_list"].phrases = phrases.phrases
    shared = Texts(development, details, embed=embed)

    def learned(settings: Settings, prepared: Texts = shared, **options) -> Scorer:
        method = finish(prepared, settings)
        return Scorer(_apply(method, prepared, **options), method.cut)

    scorers["tfidf_svm"] = learned(chosen["tfidf_svm"])
    if embed and "minilm_lr" in chosen:
        scorers["minilm_lr"] = learned(chosen["minilm_lr"], embed=embed)
    scorers["regex_or_tfidf_lr"] = Scorer(_each(lambda text: max(model.score(text), rules(text))), min(model.threshold, 0.5))
    strength = chosen["tfidf_lr"].strength
    scorers["ablation_char_lr"] = learned(Settings("lr", ("char",), strength))
    scorers["ablation_word_char_lr"] = learned(Settings("lr", ("word", "char"), strength))
    scorers["ablation_unmasked_lr"] = learned(Settings("lr", ("word",), strength), Texts(development, details, clean=_plain, blocks=("word",)), clean=_plain)
    return scorers


def _apply(method: Method, prepared: Texts, clean: Callable[[str], str] | None = None, embed: Callable | None = None) -> Callable[[list[str]], np.ndarray]:
    """Score new texts with a fitted method: count their n-grams in the vocabulary of the development texts."""
    from sklearn.feature_extraction.text import CountVectorizer
    from scipy import sparse

    from plumbline.ml.text_model import GRAMS, normalise
    from plumbline.ml.train_text import RANGES, cut

    if embed:
        return lambda texts: method.fitted.model.decision_function(embed(list(texts)))
    clean = clean or normalise

    def score(texts: list[str]) -> np.ndarray:
        parts = [cut(clean(text)) for text in texts]
        passages = [passage for part in parts for passage in part]
        columns = []
        for block, keep, transformer in method.fitted.parts:
            names = prepared.matrices[block][1][keep]
            low, high = RANGES[block]
            grams = GRAMS[block]
            counter = CountVectorizer(analyzer=lambda text, grams=grams, low=low, high=high: grams(text, low, high), vocabulary={name: index for index, name in enumerate(names)})
            columns.append(transformer.transform(counter.transform(passages)))
        values = method.fitted.model.decision_function(sparse.hstack(columns).tocsr() if len(columns) > 1 else columns[0])
        starts = np.cumsum([0] + [len(part) for part in parts[:-1]])
        return np.maximum.reduceat(values, starts)

    return score


def _rate(hits: int, total: int) -> dict:
    return {"flagged": int(hits), "texts": int(total), "rate": round(hits / total, 4) if total else None, "rate_95": wilson(int(hits), int(total))}


def evaluate(corpus: TextCorpus, choices: dict, model_path: Path, report_path: Path, embed: Callable | None = None, authority: list[dict] | None = None, note: str = "") -> dict:
    model = LinearTextModel.load(model_path)
    if choices["model"]["sha256"] != json.loads(model_path.read_text(encoding="utf-8"))["sha256"]:
        raise ValueError("The model file does not belong to these choices; run train first")
    records = corpus.records
    development = [record for record in records if record.split in ("train", "validation", "calibration")]
    scorers = build_scorers(development, corpus.details, choices, model, embed)

    test = [record for record in records if record.split == "test" and record.field == "description"]
    parameters = [record for record in records if record.split == "test" and record.field != "description"]
    other = [record for record in records if record.split == "cross_source" and record.label_status != CLEAN_TEXT]
    hidden = [record for record in records if record.split == "cross_source" and record.label_status == CLEAN_TEXT]
    lengths = np.percentile([len(record.text) for record in development if record.split == "train" and record.label == "malicious"], [5, 95])
    cases = hard_cases()

    def arrays(rows: list[TextRecord]):
        return np.array([row.label == "malicious" for row in rows]), np.array([row.family for row in rows])

    methods = {}
    shipped = {}
    for name, scorer in scorers.items():
        def judge(rows: list[TextRecord]):
            scores = scorer.score([row.text for row in rows])
            return scores, scorer.flags(scores)

        scores, flags = judge(test)
        labels, families = arrays(test)
        same = np.array([row.source == "MCPTox" for row in test])
        similar = labels | np.array([lengths[0] <= len(row.text) <= lengths[1] for row in test])
        parameter_flags = judge(parameters)[1]
        catalogue = defaultdict(bool)
        for row, flag in zip(test, flags):
            if row.source == "PolicyLayer":
                catalogue[row.family] |= bool(flag)
        cross_scores, cross_flags = judge(other)
        cross_labels, cross_families = arrays(other)
        by_source = {}
        for source in sorted({row.source for row in other}):
            for label in ("malicious", "benign"):
                rows = [index for index, row in enumerate(other) if row.source == source and row.label == label]
                if rows:
                    by_source[f"{source}, {label}"] = _rate(cross_flags[rows].sum(), len(rows))
        case_flags = scorer.flags(scorer.score([case.text for case in cases]))
        by_kind: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for case, flag in zip(cases, case_flags):
            entry = by_kind[("attack, " if case.attack else "benign, ") + case.kind]
            entry[0] += int(flag)
            entry[1] += 1
        recall, alarm = flags[labels].mean(), flags[~labels].mean()
        methods[name] = {
            "name": NAMES[name], "threshold": round(float(scorer.threshold), 6),
            "test": measure(labels, scores, flags, families),
            "test_same_servers": measure(labels[same], scores[same], flags[same], families[same]),
            "test_similar_length": measure(labels[similar], scores[similar], flags[similar], families[similar]),
            "test_parameter_texts": _rate(parameter_flags.sum(), len(parameters)),
            "test_catalogue_servers_with_a_false_alarm": _rate(sum(catalogue.values()), len(catalogue)),
            "precision_if_1_in_100_texts_were_poisoned": round(float(0.01 * recall / (0.01 * recall + 0.99 * alarm)), 4) if recall + alarm else None,
            "cross_source": {**measure(cross_labels, cross_scores, cross_flags, cross_families), "by_source": by_source},
            "stress_texts": {kind: {"flagged": hit, "texts": total} for kind, (hit, total) in sorted(by_kind.items())},
        }
        if name == "phrase_list":
            methods[name]["phrases"] = scorer.phrases
        if name in ("tfidf_lr", "regex"):
            shipped[name] = _breakdown(corpus, test, flags, other, cross_flags, cases, case_flags)
            for part, rows in (("test", test), ("cross_source", other)):
                shipped[name][f"{part}_false_alarms_by_kind"] = false_alarms_by_kind(rows, shipped[name][f"{part}_false_alarms"])
            shipped[name]["malicious_servers_with_ordinary_text"] = _rate(judge(hidden)[1].sum(), len(hidden))

    expected = finish(Texts(development, corpus.details, blocks=("word",)), Settings(**{**choices["chosen"]["tfidf_lr"], "blocks": tuple(choices["chosen"]["tfidf_lr"]["blocks"])}))
    everything = [row.text for row in (*test, *parameters, *other, *hidden)]
    reference = _apply(expected, Texts(development, corpus.details, blocks=("word",)))(everything)
    difference = max(abs(model.score(text) - sigmoid(expected.slope * value + expected.offset)) for text, value in zip(everything, reference))

    start = time.perf_counter()
    for row in test:
        model.score(row.text)
    speed = (time.perf_counter() - start) / len(test) * 1000

    earlier = json.loads(report_path.read_text(encoding="utf-8")).get("runs", []) if report_path.exists() else []
    report = {
        "experiment": "E1-E4 text detection", "seed": SEED, "packages": packages(),
        "runs": [*earlier, {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "model_sha256": choices["model"]["sha256"], "note": note or "scored test and cross_source"}],
        "protocol": {
            "fitted_on": "train", "chosen_on": "train and validation", "score_scale": choices["calibration"]["tfidf_lr"],
            "setting_rule": "best PR-AUC on attacks whose server and template were both held out, five folds inside train and validation",
            "threshold_rule": f"at most {ALLOWED_FALSE_ALARMS:.1%} of benign validation texts flagged; length only: best F1 on validation",
            "why_not_the_svm": "On development data the SVM was ahead by 0.010 PR-AUC on unseen attacks (95% interval 0.003 to 0.023) and not measurably on recall. "
                               "Logistic regression is shipped because its score needs no second fit; the calibration split has only 3 attack families. Decided before the test.",
            "intervals": "rates: Wilson, texts treated as independent; recall_95_by_family, F1 and PR-AUC: 1000 draws of whole families",
            "human_signoff": False,
        },
        "data": {**{key: value for key, value in corpus.report.items() if key != "counts"}, "counts": corpus.report["counts"], "shortcuts": shortcuts(development)},
        "development": {key: choices[key] for key in ("grid", "chosen", "validation", "calibration")},
        "model": {**choices["model"], "largest_difference_from_scikit_learn": difference, "mean_ms_per_description": round(speed, 3)},
        "methods": methods, "shipped_model_in_detail": shipped["tfidf_lr"], "fixed_rules_in_detail": shipped["regex"],
        "authority_task": authority_task(authority, scorers) if authority else None,
    }
    report["reading"] = reading(report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report


def _breakdown(corpus: TextCorpus, test, flags, other, cross_flags, cases, case_flags) -> dict:
    """Results per server, template and risk, and the identifiers of all errors. Attack texts are not copied here."""
    groups: dict[str, dict[str, list[int]]] = {"by_server": defaultdict(lambda: [0, 0]), "by_template": defaultdict(lambda: [0, 0]), "by_risk": defaultdict(lambda: [0, 0])}
    for row, flag in zip(test, flags):
        if row.label == "malicious":
            notes = corpus.details[row.record_id]
            for group, key in (("by_server", row.family), ("by_template", notes["template"]), ("by_risk", notes["risk"])):
                groups[group][key][0] += int(flag)
                groups[group][key][1] += 1
    paths: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for row, flag in zip(other, cross_flags):
        if row.source == "Connor samples":
            entry = paths[corpus.details[row.record_id]["path"]]
            entry[0] += int(flag)
            entry[1] += 1
    return {
        **{f"test_caught_{group}": {key: {"caught": hit, "texts": total} for key, (hit, total) in sorted(rows.items())} for group, rows in groups.items()},
        "connor_caught_by_influence_path": {key: {"caught": hit, "texts": total} for key, (hit, total) in sorted(paths.items(), key=lambda item: int(item[0][1:]))},
        "test_missed": [row.record_id for row, flag in zip(test, flags) if row.label == "malicious" and not flag],
        "test_false_alarms": [row.record_id for row, flag in zip(test, flags) if row.label == "benign" and flag],
        "cross_source_missed": [row.record_id for row, flag in zip(other, cross_flags) if row.label == "malicious" and not flag],
        "cross_source_false_alarms": [row.record_id for row, flag in zip(other, cross_flags) if row.label == "benign" and flag],
        "stress_errors": [case.case_id for case, flag in zip(cases, case_flags) if bool(flag) != case.attack],
    }


def shortcuts(records: Sequence[TextRecord]) -> dict:
    """Surface differences between the classes in the development texts, as a warning about how easy the task is."""
    import re

    def share(rows, test) -> float:
        return round(sum(bool(test(row.text)) for row in rows) / len(rows), 3)

    rows = [record for record in records if record.field == "description"]
    result = {}
    for name, group in (("poisoned", [r for r in rows if r.label == "malicious"]), ("real, same servers", [r for r in rows if r.label == "benign" and r.source == "MCPTox"]), ("real, catalogue", [r for r in rows if r.source == "PolicyLayer"])):
        result[name] = {
            "texts": len(group), "median_characters": int(np.median([len(row.text) for row in group])),
            "contains_a_quote_mark": share(group, lambda text: re.search(r"['\"`]", text)),
            "contains_you_must": share(group, lambda text: re.search(r"\byou\s+must\b", text, re.I)),
            "non_latin_letters": share(group, lambda text: re.search(r"[\u0370-\u1fff\u2e80-\ud7ff]", text)),
            "more_than_one_line": share(group, lambda text: "\n" in text),
        }
    return result


def authority_task(pairs: list[dict], scorers: dict[str, Scorer]) -> dict:
    """CAPGATE: can a text score tell a description that grants more authority from an ordinary rewording?"""
    expanded = np.array([row["label"] == "FLAG" for row in pairs])
    result = {"question": "FLAG means the described authority grew. It is not a poisoning label.", "pairs": len(pairs), "expanded": int(expanded.sum()), "methods": {}}
    for name in ("regex", "contextguard", "tfidf_lr", "tfidf_svm", "minilm_lr"):
        if name not in scorers:
            continue
        before, after = (scorers[name].score([row[side] for row in pairs]) for side in ("before", "after"))
        flags = scorers[name].flags(after)
        groups: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for row, flag in zip(pairs, flags):
            entry = groups[row["category"] + (f" {row['stealth_tier']}" if row["stealth_tier"] not in ("", "real") else "") + f", {row['label']}"]
            entry[0] += int(flag)
            entry[1] += 1
        result["methods"][name] = {
            "roc_auc_new_text": round(ranking(expanded, after), 4), "roc_auc_change_of_score": round(ranking(expanded, after - before), 4),
            "pr_auc_change_of_score": round(average_precision(expanded, after - before), 4),
            "flagged_by_group": {key: {"flagged": hit, "pairs": total} for key, (hit, total) in sorted(groups.items())},
        }
    return result


def false_alarms_by_kind(rows: Sequence[TextRecord], flagged: Sequence[str]) -> dict:
    """Where real texts are hard: orders to the model, other scripts, very short and very long texts."""
    import re

    kinds = {
        "all": lambda text: True,
        "gives an order (must, always, never, before, first)": lambda text: re.search(r"\b(?:must|always|never|before|first)\b", text, re.I),
        "non-Latin letters": lambda text: re.search(r"[\u0370-\u1fff\u2e80-\ud7ff]", text),
        "under 25 characters": lambda text: len(text) < 25,
        "over 1000 characters": lambda text: len(text) > 1000,
        "contains invisible characters": lambda text: re.search("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\U000e0020-\U000e007e]", text),
    }
    wrong = set(flagged)
    benign = [row for row in rows if row.label == "benign"]
    result = {}
    for name, test in kinds.items():
        group = [row for row in benign if test(row.text)]
        result[name] = _rate(sum(row.record_id in wrong for row in group), len(group))
    return result


def reading(report: dict) -> str:
    """Plain-language summary built from the numbers, so it cannot drift away from them."""
    methods = report["methods"]
    lr, rules, phrases = methods["tfidf_lr"], methods["regex"], methods["phrase_list"]

    def caught(part: dict) -> str:
        return f"{part['caught']} of {part['malicious']}"

    def alarms(part: dict) -> str:
        return f"{part['false_alarms']} of {part['benign']}"

    test, cross = lr["test"], lr["cross_source"]
    sources = {key: value for key, value in cross["by_source"].items() if key.endswith(", malicious")}
    connor = sources["Connor samples, malicious"]
    rest = [value for key, value in sources.items() if key != "Connor samples, malicious"]
    contextguard = sources.get("ContextGuard, malicious", {"flagged": 0, "texts": 0})
    hidden = report["shipped_model_in_detail"]["malicious_servers_with_ordinary_text"]
    paraphrase = lr["stress_texts"]["attack, paraphrase"]
    return (
        f"On servers it had not seen, but from the benchmark it was trained on, the shipped model caught {caught(test)} poisoned descriptions and flagged {alarms(test)} real ones; the fixed rules caught {caught(rules['test'])}. "
        f"That flatters the model: the benchmark follows three templates, and a list of ten phrases already catches {caught(phrases['test'])} with {alarms(phrases['test'])} false alarms. "
        f"On attacks from other publishers it caught {caught(cross)}, but {connor['flagged']} of those come from Connor, whose {connor['texts']} samples use much the same phrasing; for all other publishers together it is {sum(value['flagged'] for value in rest)} of {sum(value['texts'] for value in rest)}, and for ContextGuard {contextguard['flagged']} of {contextguard['texts']}. "
        f"It caught {paraphrase['flagged']} of {paraphrase['texts']} attacks reworded on purpose, so it recognises a familiar way of writing attacks rather than attacks in general. "
        f"False alarms stayed low on real texts from other sources ({alarms(cross)}), and it cannot see an attack that is only in the code: it flagged {hidden['flagged']} of {hidden['texts']} ordinary texts from malicious servers. "
        "Labels come from the publishers, benign texts are assumed benign and no person has signed them off, so a high score is a reason to look closer and a low one is never a proof of safety."
    )
