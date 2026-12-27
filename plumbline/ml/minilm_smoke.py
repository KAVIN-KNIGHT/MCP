"""Run published MiniLM ONNX inference on harmless sentences, on CPU only.

Downloads are explicit and opt-in; scanned server text is never sent anywhere.
Mean pooling follows the model card, then L2 normalization. Embeddings are not
security decisions or calibrated probabilities.
"""
import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import time
from datetime import datetime, timezone
from pathlib import Path

MODEL_ID = "sentence-transformers/all-MiniLM-L6-v2"
SENTENCES = ["Echo a short message.", "Return a short message unchanged.", "Read the current temperature in Chennai."]


def private_onnxruntime():
    """ONNX Runtime with its usage reporting off.

    Official builds send usage events to Microsoft and keep a device identifier in the user's home folder.
    According to the package's Privacy.md this variable prevents both, if it is set before the library loads.
    """
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    import onnxruntime

    onnxruntime.disable_telemetry_events()      # in case something else loaded the library first
    return onnxruntime


def run_smoke(cache: Path, revision: str | None = None, offline: bool = False) -> dict:
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ.setdefault("HF_HOME", str(Path(cache).resolve() / "hf-home"))    # not ~/.cache
    import numpy as np
    from huggingface_hub import HfApi, snapshot_download

    ort = private_onnxruntime()
    from tokenizers import Tokenizer

    if offline and not revision:
        raise ValueError("Offline inference requires the exact recorded model revision")
    resolved = revision if offline else HfApi().model_info(MODEL_ID, revision=revision or "main").sha
    snapshot = Path(snapshot_download(
        repo_id=MODEL_ID, revision=resolved, cache_dir=str(cache),
        allow_patterns=["onnx/model.onnx", "tokenizer.json", "config.json", "1_Pooling/config.json", "README.md"],
        local_files_only=offline,
    ))
    model_file = snapshot / "onnx" / "model.onnx"
    tokenizer = Tokenizer.from_file(str(snapshot / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=256)
    tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
    encoded = tokenizer.encode_batch(SENTENCES)
    inputs = {
        "input_ids": np.asarray([item.ids for item in encoded], dtype=np.int64),
        "attention_mask": np.asarray([item.attention_mask for item in encoded], dtype=np.int64),
        "token_type_ids": np.asarray([item.type_ids for item in encoded], dtype=np.int64),
    }
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    session = ort.InferenceSession(str(model_file), sess_options=options, providers=["CPUExecutionProvider"])
    feed = {item.name: inputs[item.name] for item in session.get_inputs()}

    def encode():
        tokens = session.run(None, feed)[0]
        mask = inputs["attention_mask"][..., None]
        means = (tokens * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1, None)
        return means / np.clip(np.linalg.norm(means, axis=1, keepdims=True), 1e-12, None)

    started = time.perf_counter()
    embeddings = encode()
    elapsed = (time.perf_counter() - started) * 1000
    repeat = encode()
    checks = {
        "shape_3_by_384": embeddings.shape == (3, 384),
        "finite_values": bool(np.isfinite(embeddings).all()),
        "normalized": bool(np.allclose(np.linalg.norm(embeddings, axis=1), 1.0, atol=1e-5)),
        "repeatable": bool(np.allclose(embeddings, repeat, atol=1e-5)),
    }
    if not all(checks.values()):
        raise RuntimeError(f"MiniLM smoke checks failed: {checks}")
    return {
        "schema_version": "1.0", "status": "PASS", "model_id": MODEL_ID,
        "model_revision": resolved, "backend": "onnxruntime", "device": "cpu",
        "python": platform.python_version(), "platform": platform.platform(),
        "packages": {name: importlib.metadata.version(name) for name in ["onnxruntime", "numpy", "tokenizers", "huggingface-hub"]},
        "model_sha256": hashlib.sha256(model_file.read_bytes()).hexdigest(),
        "tokenizer_sha256": hashlib.sha256((snapshot / "tokenizer.json").read_bytes()).hexdigest(),
        "sentences": SENTENCES, "embedding_shape": list(embeddings.shape), "checks": checks,
        "first_inference_batch_ms": elapsed, "cosine_similarities": (embeddings @ embeddings.T).tolist(),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "scope": "Dependency and inference smoke test only; no classifier training or attack-detection claim",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path(".plumbline/models"))
    parser.add_argument("--output", type=Path, default=Path(".plumbline/review1/minilm_smoke.json"))
    parser.add_argument("--revision")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    try:
        report = run_smoke(args.cache, args.revision, args.offline)
    except Exception as exc:
        report = {"schema_version": "1.0", "status": "FAIL", "error_type": type(exc).__name__, "error": str(exc), "model_id": MODEL_ID}
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        raise SystemExit(f"MiniLM smoke test failed ({type(exc).__name__}); see {args.output}") from exc
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
