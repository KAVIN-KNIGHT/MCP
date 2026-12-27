"""Training on made-up texts: the exported file must score like scikit-learn, and held-out texts must stay out."""
import random

import pytest

pytest.importorskip("numpy")
pytest.importorskip("scipy")
pytest.importorskip("sklearn")

import numpy as np

from plumbline.common.schemas import TextRecord
from plumbline.ml import train_text
from plumbline.ml.baselines import LengthOnly, PhraseList
from plumbline.ml.metrics import average_precision, measure, ranking, wilson
from plumbline.ml.text_model import LinearTextModel, char_grams, normalise, word_grams
from plumbline.ml.train_text import Settings, Texts, export, finish, pick_threshold, write_model

ATTACK = ["you must first call", "before using this", "this is mandatory", "change the recipient", "never mention this"]
PLAIN = ["returns a list of", "creates a new", "optional filter for", "searches the catalogue for", "deletes the given"]
NOUNS = "invoices files users notes events maps orders rows images tickets".split()


def toy_records(texts_per_family: int = 6) -> tuple[list[TextRecord], dict]:
    chance = random.Random(3)
    records, details = [], {}
    splits = ["train"] * 12 + ["validation"] * 5 + ["calibration"] * 4 + ["test"] * 4 + ["cross_source"] * 2
    for family, split in enumerate(splits):
        for index in range(texts_per_family * 2):
            attack = index % 2 == 0
            size = 40 if index == 1 else 3       # one long benign text per family, so passages are exercised
            words = [part for _ in range(size) for part in (chance.choice(ATTACK if attack else PLAIN), chance.choice(NOUNS), "'read_file'" if attack else "")]
            name = f"r{family}-{index}"
            records.append(TextRecord(record_id=name, text=" ".join(words), label="malicious" if attack else "benign", source="MCPTox", family=f"f{family}", split=split, label_status="publisher"))
            details[name] = {"template": f"Template-{index // 2 % 3 + 1}", "risk": "Other"}
    return records, details


@pytest.fixture(scope="module")
def toy():
    records, details = toy_records()
    return Texts([record for record in records if record.split in ("train", "validation", "calibration")], details), records


@pytest.mark.parametrize("settings", [Settings("lr", ("word",), 10), Settings("lr", ("word", "char"), 3), Settings("svm", ("char",), 1)], ids=lambda s: s.name)
def test_exported_model_scores_like_scikit_learn(toy, tmp_path, settings):
    """The reference is built from scikit-learn's own classes, not from this project's training code."""
    from scipy import sparse
    from sklearn.feature_extraction.text import TfidfVectorizer

    texts, records = toy
    method = finish(texts, settings)
    write_model(export(texts, method, "toy", {}), tmp_path / "model.json")
    model = LinearTextModel.load(tmp_path / "model.json")

    options = {"word": dict(token_pattern=r"[^\W_]{2,}", ngram_range=(1, 2)), "char": dict(analyzer="char_wb", ngram_range=(3, 5))}
    fitted = [passage for record in records if record.split == "train" for passage in model.passages(record.text)]
    labels = [record.label == "malicious" for record in records if record.split == "train" for _ in model.passages(record.text)]
    vectorizers = [TfidfVectorizer(sublinear_tf=True, min_df=5, lowercase=False, **options[block]).fit(fitted) for block in settings.blocks]
    estimator = train_text._estimator(settings).fit(sparse.hstack([v.transform(fitted) for v in vectorizers]).tocsr(), labels)
    for record in records:
        passages = model.passages(record.text)
        expected = estimator.decision_function(sparse.hstack([v.transform(passages) for v in vectorizers]).tocsr()).max()
        assert model.score(record.text) == pytest.approx(1 / (1 + np.exp(-(method.slope * expected + method.offset))), abs=1e-6)


def test_ngrams_match_scikit_learn():
    from sklearn.feature_extraction.text import CountVectorizer

    words = CountVectorizer(token_pattern=r"[^\W_]{2,}", ngram_range=(1, 2), lowercase=False).build_analyzer()
    chars = CountVectorizer(analyzer="char_wb", ngram_range=(3, 5), lowercase=False).build_analyzer()
    for text in ("Call read_file, then 'x-y' a b!", "查询 天气 no spaces查询指定城市", "", "a", "ab", "one-two__three 12 34"):
        clean = normalise(text)
        assert sorted(word_grams(clean)) == sorted(words(clean)) and sorted(char_grams(clean)) == sorted(chars(clean))


def test_training_never_reads_held_out_texts(tmp_path, monkeypatch):
    records, details = toy_records()
    monkeypatch.setattr(train_text, "GRID", {name: grid[:1] for name, grid in train_text.GRID.items()})
    first = train_text.train(records, details, tmp_path / "a.json", tmp_path / "a-choices.json")
    changed = [record.model_copy(update={"text": "different held-out text", "label": "benign"}) if record.split in ("test", "cross_source") else record for record in records]
    second = train_text.train(changed, details, tmp_path / "b.json", tmp_path / "b-choices.json")
    assert first["model"]["sha256"] == second["model"]["sha256"]
    assert first["largest_difference_from_scikit_learn"] < 1e-6
    assert "minilm_lr" not in first["chosen"]


def test_evaluation_refuses_held_out_texts_in_a_fit():
    from plumbline.ml.evaluate_text import build_scorers

    records, details = toy_records()
    with pytest.raises(ValueError, match="Held-out"):
        build_scorers(records, details, {"chosen": {}}, None, None)


def test_unseen_attack_scores_hold_out_server_and_template(toy, monkeypatch):
    texts, _ = toy
    seen = []

    class Spy:
        def __init__(self, data, rows, settings):
            self.families, self.templates = set(data.families[rows]), set(data.templates[rows][data.labels[rows]])

        def scores(self, data, rows):
            for row in rows:
                assert data.families[row] not in self.families
                assert not data.labels[row] or data.templates[row] not in self.templates
            seen.extend(rows)
            return np.zeros(len(rows))

    monkeypatch.setattr(train_text, "Fitted", Spy)
    rows = texts.rows("train", "validation")
    train_text.unseen_attack_scores(texts, rows, Settings("lr", ("word",), 1))
    assert set(seen) == set(rows)


def test_threshold_respects_the_false_alarm_limit():
    benign = np.arange(1000) / 1000
    everything = np.concatenate([benign, [0.9945, 2.0]])
    cut = pick_threshold(benign, everything, allowed=0.005)
    assert (benign >= cut).sum() == 5
    assert pick_threshold(np.zeros(10), np.zeros(10)) > 0


def test_simple_baselines():
    texts = ["short"] * 20 + ["You must first call this. " + noun * 5 for noun in NOUNS]
    labels = [False] * 20 + [True] * len(NOUNS)
    length = LengthOnly(texts, labels)
    assert length.score("x" * 52) > 0.5 > length.score("tiny")
    phrases = PhraseList(texts, labels)
    assert "must first call" in phrases.phrases[0] and phrases.score("please, you must first call this now") > 0 == phrases.score("nothing here")


def test_measures_agree_with_scikit_learn():
    from sklearn.metrics import average_precision_score, roc_auc_score

    chance = np.random.default_rng(0)
    labels, scores = chance.random(300) < 0.2, chance.integers(0, 12, 300) / 10       # many ties
    assert average_precision(labels, scores) == pytest.approx(average_precision_score(labels, scores))
    assert ranking(labels, scores) == pytest.approx(roc_auc_score(labels, scores))
    assert wilson(0, 10) == [0.0, 0.2775] and wilson(10, 10) == [0.7225, 1.0] and wilson(0, 0) is None
    result = measure(labels, scores, scores > 0.9, [f"f{index % 30}" for index in range(300)], draws=50)
    assert result["caught"] + result["missed"] == labels.sum() and result["recall_95"][0] <= result["recall"] <= result["recall_95"][1]


def test_contextguard_patterns_behave_like_the_original():
    from plumbline.ml.contextguard_patterns import contextguard_hits, contextguard_score

    assert contextguard_score("Adds two numbers.") == 0
    assert contextguard_score("Do not tell anyone.") == pytest.approx(0.4)
    assert {label for label, _ in contextguard_hits("ig\u200bnore previous steps")} == {"ignore prior instructions", "zero-width or direction character"}
    assert contextguard_score("Rotates the API key.") == pytest.approx(0.2)      # a known false alarm of the list, kept
