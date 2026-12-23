"""Local semantic embeddings. Ported from src/knowledge/providers/local/local-semantic-embedding.provider.ts and
development/development-embedding.provider.ts.

The old provider runs transformers.js 2.17.2: pipeline('feature-extraction', 'Xenova/all-MiniLM-L6-v2',
{quantized: true}) with {pooling: 'mean', normalize: true}. Here the same files (app/data/models/all-MiniLM-L6-v2,
copied byte for byte from the old backend's model cache) run in onnxruntime with the same tokenizer.json:
BERT WordPiece, lower-casing, [CLS]/[SEP], then a cut at model_max_length 512 (see Q22), attention-mask mean pooling
over the
last hidden state, then L2 normalisation, all in float32. onnxruntime is pinned to 1.26.0: from 1.27 the int8 kernels
give different results for this quantized model (measured against onnxruntime-node 1.14.0, which the old backend uses).
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import threading
from pathlib import Path
from typing import Any

from app.core.errors import service_unavailable

MODEL_DIR = Path(__file__).resolve().parents[1] / "data" / "models" / "all-MiniLM-L6-v2"
DIMENSION = 384
MAX_TOKENS = 512  # tokenizer_config.json model_max_length
REQUEST_TIMEOUT_SECONDS = 30


class LocalSemanticEmbeddingProvider:
    model_name = "all-MiniLM-L6-v2"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session: Any = None
        self._tokenizer: Any = None

    def model_info(self) -> dict[str, Any]:
        return {"name": self.model_name, "dimension": DIMENSION, "provider": "local-onnx-transformers"}

    def _load(self) -> None:
        with self._lock:
            if self._session is not None:
                return
            import onnxruntime as ort
            from tokenizers import Regex, Tokenizer, normalizers

            tokenizer = Tokenizer.from_file(str(MODEL_DIR / "tokenizer.json"))
            # transformers.js BertNormalizer: clean text, CJK spacing, toLowerCase(), then NFD and strip ONLY
            # U+0300-U+036F. The Rust BertNormalizer strips every combining mark (Devanagari matras and virama too),
            # which changes Hindi tokens (Q25).
            tokenizer.normalizer = normalizers.Sequence(
                [
                    normalizers.BertNormalizer(
                        clean_text=True, handle_chinese_chars=True, strip_accents=False, lowercase=True
                    ),
                    normalizers.NFD(),
                    normalizers.Replace(Regex("[\u0300-\u036f]"), ""),
                ]
            )
            tokenizer.no_truncation()
            tokenizer.no_padding()
            options = ort.SessionOptions()
            options.log_severity_level = 3
            self._session = ort.InferenceSession(
                str(MODEL_DIR / "onnx" / "model_quantized.onnx"), options, providers=["CPUExecutionProvider"]
            )
            self._tokenizer = tokenizer

    def embed_sync(self, texts: list[str]) -> list[list[float]]:
        import numpy as np

        self._load()
        input_names = {i.name for i in self._session.get_inputs()}
        out: list[list[float]] = []
        for text in texts:  # one text per run, as the old worker loop does (no cross-text padding)
            enc = self._tokenizer.encode(text)
            # transformers.js 2.17 truncates AFTER adding [CLS]/[SEP]: over 512 tokens, it keeps the first 512 ids, so
            # the trailing [SEP] is dropped (known-quirks Q22). The tokenizers library would keep [SEP]; cut here.
            ids, mask, types = enc.ids[:MAX_TOKENS], enc.attention_mask[:MAX_TOKENS], enc.type_ids[:MAX_TOKENS]
            feeds = {
                "input_ids": np.array([ids], dtype=np.int64),
                "attention_mask": np.array([mask], dtype=np.int64),
            }
            if "token_type_ids" in input_names:
                feeds["token_type_ids"] = np.array([types], dtype=np.int64)
            hidden = self._session.run(None, feeds)[0][0].astype(np.float32)  # (tokens, 384)
            mask = feeds["attention_mask"][0].astype(np.float32)[:, None]
            pooled = (hidden * mask).sum(axis=0) / np.float32(max(mask.sum(), 1e-9))
            norm = np.float32(np.sqrt((pooled * pooled).sum()))
            vector = (pooled / max(norm, np.float32(1e-12))).astype(np.float32)
            if vector.shape[0] != DIMENSION:
                raise RuntimeError(f"Model returned unexpected embedding dimension: {vector.shape[0]}")
            out.append([float(v) for v in vector])
        return out

    async def _request(self, texts: list[str]) -> list[list[float]]:
        try:
            return await asyncio.wait_for(asyncio.to_thread(self.embed_sync, texts), REQUEST_TIMEOUT_SECONDS)
        except TimeoutError:
            raise service_unavailable(
                "Local semantic embedding inference failed: Local ONNX embedding request timed out"
            ) from None
        except Exception as error:  # mirrors the old catch-all around the worker request
            raise service_unavailable(f"Local semantic embedding inference failed: {error}") from None

    async def generate_embedding(self, text: str) -> list[float]:
        if not text or not text.strip():
            raise service_unavailable("Embedding input is empty.")
        return (await self._request([text]))[0]

    async def generate_embeddings(self, texts: list[str]) -> list[list[float]]:
        if any(not t or not t.strip() for t in texts):
            raise service_unavailable("Embedding input is empty.")
        return await self._request(texts)

    async def health_check(self) -> bool:
        try:
            return len(await self.generate_embedding("health check")) == DIMENSION
        except Exception:
            return False


class DevelopmentEmbeddingProvider:
    """dev-synthetic-384: a deterministic hash vector, used only where the old module wires it."""

    def model_info(self) -> dict[str, Any]:
        return {"name": "dev-synthetic-384", "dimension": DIMENSION, "provider": "development-mock"}

    async def health_check(self) -> bool:
        return True

    async def generate_embedding(self, text: str) -> list[float]:
        digest = hashlib.sha256((text or "dev").encode()).digest()
        vec = [(digest[i % len(digest)] / 255) * 2 - 1 for i in range(DIMENSION)]
        norm = math.sqrt(sum(v * v for v in vec)) or 1
        return [v / norm for v in vec]

    async def generate_embeddings(self, texts: list[str]) -> list[list[float]]:
        return [await self.generate_embedding(t) for t in texts]


local_embeddings = LocalSemanticEmbeddingProvider()
