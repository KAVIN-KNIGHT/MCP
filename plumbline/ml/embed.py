"""Frozen MiniLM sentence embeddings on CPU, read from the local model folder. Nothing is downloaded or sent.

Same steps as `minilm_smoke`: mean over the tokens, then unit length. Texts are cut after 256 tokens.
"""
import hashlib
from collections.abc import Sequence
from pathlib import Path

from plumbline.ml.minilm_smoke import MODEL_ID, private_onnxruntime

REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
MODEL_CACHE = Path(".plumbline/models")
# Files of this revision, as recorded by the smoke test. Anything else is not loaded.
FILES = {
    "onnx/model.onnx": "6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452",
    "tokenizer.json": "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037",
}


class MiniLM:
    def __init__(self, cache: Path = MODEL_CACHE):
        folder = Path(cache) / ("models--" + MODEL_ID.replace("/", "--")) / "snapshots" / REVISION
        for name, expected in FILES.items():
            path = folder / name
            if not path.is_file():
                raise FileNotFoundError(f"MiniLM is not in {cache}; run python -m plumbline.ml.minilm_smoke --revision {REVISION}")
            if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError(f"{name} is not the recorded MiniLM file")
        runtime = private_onnxruntime()
        from tokenizers import Tokenizer

        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=256)
        self.tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
        self.session = runtime.InferenceSession(str(folder / "onnx" / "model.onnx"), providers=["CPUExecutionProvider"])
        self.inputs = [item.name for item in self.session.get_inputs()]

    def encode(self, texts: Sequence[str], batch: int = 32):
        import numpy as np

        result = np.zeros((len(texts), 384), dtype=np.float32)
        # Texts of similar length share a batch, which avoids most of the padding.
        order = sorted(range(len(texts)), key=lambda index: len(texts[index]))
        for start in range(0, len(order), batch):
            rows = order[start:start + batch]
            encoded = self.tokenizer.encode_batch([texts[index] for index in rows])
            values = {
                "input_ids": np.array([item.ids for item in encoded], dtype=np.int64),
                "attention_mask": np.array([item.attention_mask for item in encoded], dtype=np.int64),
                "token_type_ids": np.array([item.type_ids for item in encoded], dtype=np.int64),
            }
            tokens = self.session.run(None, {name: values[name] for name in self.inputs})[0]
            mask = values["attention_mask"][..., None]
            mean = (tokens * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1, None)
            result[rows] = mean / np.clip(np.linalg.norm(mean, axis=1, keepdims=True), 1e-12, None)
        return result


def cached_embeddings(texts: Sequence[str], store: Path, cache: Path = MODEL_CACHE):
    """Embeddings for these texts, computed once and kept in a plain numeric file."""
    import numpy as np

    keys = [hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest() for text in texts]
    known: dict[str, object] = {}
    if store.exists():
        with np.load(store, allow_pickle=False) as saved:
            if str(saved["revision"]) == REVISION:
                known = dict(zip(saved["keys"].tolist(), saved["vectors"]))
    missing = {key: text for key, text in zip(keys, texts) if key not in known}
    if missing:
        known.update(zip(missing, MiniLM(cache).encode(list(missing.values()))))
        store.parent.mkdir(parents=True, exist_ok=True)
        np.savez(store, revision=np.array(REVISION), keys=np.array(list(known)), vectors=np.array(list(known.values()), dtype=np.float32))
    return np.array([known[key] for key in keys], dtype=np.float64)
