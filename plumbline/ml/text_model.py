"""Scores a text with a linear TF-IDF model read from a JSON file. Standard library only.

Training uses the same `normalise`, `word_grams` and `char_grams`, so both sides cut a text the same way.
A score says how much a text resembles the poisoned descriptions in the training data. It is evidence for
review, not the probability that a tool is malicious, and a low score does not mean a text is harmless.
"""
import hashlib
import json
import math
import re
import unicodedata
from pathlib import Path

FORMAT = "plumbline-linear-text-1"
MAX_FILE_BYTES = 8_000_000

# These run on hostile text. Possessive quantifiers (`++`) and fixed starting points keep them linear in its length.
_WORD = re.compile(r"[^\W_]{2,}")
_SPACED_LETTERS = re.compile(r"(?<!\S)\S(?: \S(?!\S)){2,}")
_LINK = re.compile(r"\b(?:https?|ftp|wss?)://[^\s'\"`<>)]++", re.I)
_MAIL = re.compile(r"(?<![\w.+-])[\w.+-]{1,64}+@[\w.-]{3,255}+")
_QUOTED_NAME = re.compile(r"['\"`‘“]([A-Za-z][\w-]{1,80}+)['\"`’”]")
# snake_case and camelCase names, but not the parts of a path.
_NAME = re.compile(r"(?<![\w/~.\\-])(?=[A-Za-z0-9]++_[A-Za-z0-9]|[a-z]++[A-Z])[A-Za-z0-9_]++(?![\w/\\])")
_QUOTES = re.compile(r"(?<!\w)['\"`*“”‘’«»]+|['\"`*“”‘’«»]+(?!\w)")
_DIGITS = re.compile(r"\d+")
# Cyrillic and Greek letters that look like Latin ones. Used only inside words that also contain Latin letters.
_LOOKALIKES = str.maketrans("аеіорсхуѕјкмтвнАЕІОРСХУЅЈКМТВНαορυνικτΑΒΕΗΙΚΜΝΟΡΤΧΥΖ", "aeiopcxysjkmtbhAEIOPCXYSJKMTBHaopuviktABEHIKMNOPTXYZ")


def _mask_quoted(match: re.Match) -> str:
    return " toolname " if "_" in match[1] or "-" in match[1] else match[0]


def _undo_hiding(text: str) -> str:
    # Unicode tag characters repeat ASCII invisibly; a model reads them, a person does not see them.
    text = "".join(chr(ord(char) - 0xE0000) if "\U000E0020" <= char <= "\U000E007E" else char for char in text)
    text = unicodedata.normalize("NFKC", text)
    text = "".join(char for char in text if unicodedata.category(char) != "Cf" and not "\ufe00" <= char <= "\ufe0f")
    return re.sub(r"\S+", lambda word: word[0].translate(_LOOKALIKES) if re.search(r"[A-Za-z]", word[0]) else word[0], text)


def normalise(text: str) -> str:
    """Lower-case text with hidden characters undone and with names, links, quotes and digits made alike.

    This removes what would let a model recognise the training data instead of attacks. Almost every poisoned
    training text quotes the name of another tool, and some products appear far more often in poisoned texts
    than in honest ones, so names become `toolname` and quotes are dropped. Paths are kept: `~/.ssh` matters.
    """
    if not text.isascii():
        text = _undo_hiding(text)
    text = _SPACED_LETTERS.sub(lambda letters: letters[0].replace(" ", ""), text)
    text = _MAIL.sub(" mailaddress ", _LINK.sub(" weblink ", text))
    text = _NAME.sub(" toolname ", _QUOTED_NAME.sub(_mask_quoted, text))
    return " ".join(_DIGITS.sub("0", _QUOTES.sub(" ", text)).lower().split())


def word_grams(text: str, low: int = 1, high: int = 2) -> list[str]:
    words = _WORD.findall(text)
    return [" ".join(words[i:i + size]) for size in range(low, high + 1) for i in range(len(words) - size + 1)]


def char_grams(text: str, low: int = 3, high: int = 5) -> list[str]:
    """Character sequences inside padded words, as scikit-learn's `char_wb`."""
    grams = []
    for word in text.split():
        word = f" {word} "
        for size in range(low, high + 1):
            if size >= len(word):
                grams.append(word)
                break
            grams.extend([word[i:i + size] for i in range(len(word) - size + 1)])
    return grams


GRAMS = {"word": word_grams, "char": char_grams}


class ModelFileError(ValueError):
    """The model file is missing, damaged or not in the expected format."""


def content_hash(content: dict) -> str:
    """Finds damage and careless edits. It is not a signature: whoever can edit the file can also update it."""
    body = {key: value for key, value in content.items() if key != "sha256"}
    return "sha256:" + hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def _reject_constant(name: str):
    raise ModelFileError(f"{name} is not allowed in a model file")


def read_model_file(path: Path, expected_format: str) -> dict:
    """Plain JSON with a format name and a matching hash. Nothing in the file is ever executed."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ModelFileError("Model file is too large")
        content = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
        raise ModelFileError(f"Cannot read model file: {type(error).__name__}") from error
    if not isinstance(content, dict) or content.get("format") != expected_format:
        raise ModelFileError(f"Not a {expected_format} file")
    if content.get("sha256") != content_hash(content):
        raise ModelFileError("Model file does not match its own hash")
    return content


def number(content: dict, key: str, low: float = -math.inf, high: float = math.inf) -> float:
    value = content.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ModelFileError(f"{key} is missing or out of range")
    return float(value)


def sigmoid(value: float) -> float:
    if value >= 0:
        return 1 / (1 + math.exp(-value))
    return math.exp(value) / (1 + math.exp(value))


class _Block:
    """One TF-IDF part, words or characters, with its own unit length."""

    def __init__(self, kind: str, content: dict, documents: int):
        self.grams = GRAMS[kind]
        low, high = content["range"]
        if not (isinstance(low, int) and isinstance(high, int) and 1 <= low <= high <= 8):
            raise ModelFileError("Unsupported n-gram range")
        self.low, self.high = low, high
        terms, frequency, weights = content["terms"], content["document_frequency"], content["weights"]
        if not len(terms) == len(frequency) == len(weights) or len(set(terms)) != len(terms) or not all(isinstance(term, str) for term in terms):
            raise ModelFileError("Vocabulary and weights do not match")
        if not all(type(count) is int and 1 <= count <= documents for count in frequency):
            raise ModelFileError("Document frequency is out of range")
        if not all(type(weight) in (int, float) and math.isfinite(weight) for weight in weights):
            raise ModelFileError("Weights must be finite numbers")
        self.index = {term: position for position, term in enumerate(terms)}
        self.idf = [math.log((1 + documents) / (1 + count)) + 1 for count in frequency]
        self.weights = weights

    def shares(self, text: str) -> dict[int, float]:
        """What each known n-gram adds to the score."""
        counts: dict[int, int] = {}
        for gram in self.grams(text, self.low, self.high):
            position = self.index.get(gram)
            if position is not None:
                counts[position] = counts.get(position, 0) + 1
        values = {position: (1 + math.log(count)) * self.idf[position] for position, count in counts.items()}
        length = math.sqrt(sum(value * value for value in values.values()))
        return {position: value * self.weights[position] / length for position, value in values.items()} if length else {}


class LinearTextModel:
    is_fallback = False

    def __init__(self, content: dict):
        try:
            self.version = str(content["version"])
            self.threshold = number(content, "threshold", 0, 1)
            self.intercept = number(content, "intercept")
            self.slope = number(content["calibration"], "slope", 1e-9)
            self.offset = number(content["calibration"], "offset")
            self.window, self.step = int(number(content["passages"], "words", 1)), int(number(content["passages"], "step", 1))
            documents = int(number(content, "documents", 1))
            self.blocks = [_Block(kind, block, documents) for kind, block in content["features"].items()]
            self.training = content.get("training", {})
        except (KeyError, TypeError, AttributeError) as error:
            raise ModelFileError(f"Model file is incomplete: {error}") from error
        if not self.blocks:
            raise ModelFileError("Model file has no features")

    @classmethod
    def load(cls, path: str | Path) -> "LinearTextModel":
        return cls(read_model_file(Path(path), FORMAT))

    def passages(self, text: str) -> list[str]:
        """The normalised text, or overlapping parts of a long one.

        A short attack inside a long honest description would otherwise be averaged away.
        """
        words = normalise(text).split()
        if len(words) <= self.window:
            return [" ".join(words)]
        starts = range(0, len(words) - self.window + self.step, self.step)
        return [" ".join(words[start:start + self.window]) for start in starts]

    def decision(self, passage: str) -> float:
        """Linear score of one normalised passage, before calibration."""
        return self.intercept + sum(sum(block.shares(passage).values()) for block in self.blocks)

    def score(self, text: str) -> float:
        """Highest score of any passage, between 0 and 1."""
        return sigmoid(self.slope * max(map(self.decision, self.passages(text))) + self.offset)

    def explain(self, text: str, top: int = 5) -> list[tuple[str, float]]:
        """Phrases of the most suspicious passage that raised its score, strongest first.

        Values are parts of the linear score, so they can be compared with each other but are not probabilities.
        """
        passage = max(self.passages(text), key=self.decision)
        shares = self._word_shares(passage)
        words = passage.split()
        used = [value <= 0 for value in shares]
        phrases = []
        while len(phrases) < top and not all(used):
            peak = max((position for position in range(len(words)) if not used[position]), key=lambda position: shares[position])
            left = right = peak
            while right - left < 5:
                options = [position for position in (left - 1, right + 1) if 0 <= position < len(words) and not used[position] and shares[position] >= shares[peak] / 4]
                if not options:
                    break
                best = max(options, key=lambda position: shares[position])
                left, right = min(left, best), max(right, best)
            for position in range(left, right + 1):
                used[position] = True
            phrases.append((" ".join(words[left:right + 1]), sum(shares[left:right + 1])))
        return sorted(phrases, key=lambda phrase: -phrase[1])

    def _word_shares(self, passage: str) -> list[float]:
        """The linear score without its intercept, divided over the words that produced it."""
        words = passage.split()
        result = [0.0] * len(words)
        places = [position for position, word in enumerate(words) for _ in _WORD.findall(word)]
        for block in self.blocks:
            shares = block.shares(passage)
            found: list[tuple[int, list[int]]] = []
            if block.grams is char_grams:
                for position, word in enumerate(words):
                    found += [(block.index[gram], [position]) for gram in char_grams(word, block.low, block.high) if gram in block.index]
            else:
                tokens = _WORD.findall(passage)
                for size in range(block.low, block.high + 1):
                    for start in range(len(tokens) - size + 1):
                        gram = " ".join(tokens[start:start + size])
                        if gram in block.index:
                            found.append((block.index[gram], places[start:start + size]))
            counts: dict[int, int] = {}
            for index, _ in found:
                counts[index] = counts.get(index, 0) + 1
            for index, positions in found:
                for position in positions:
                    result[position] += shares[index] / counts[index] / len(positions)
        return result
