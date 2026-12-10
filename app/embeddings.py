"""BGE-M3 embeddings. Passages and questions are embedded the same way (same model, same normalisation)."""
from . import config
from .util import log, normalize_text

_model = None


def get_model():
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer
        log.info("[embed] loading %s", config.EMBEDDING_MODEL)
        _model = SentenceTransformer(config.EMBEDDING_MODEL)
        _model.max_seq_length = config.MAX_SEQ_LENGTH
    return _model


def embed_passages(texts: list[str]):
    return get_model().encode(texts, batch_size=config.EMBED_BATCH_SIZE, normalize_embeddings=True,
                              show_progress_bar=False)


def embed_query(text: str):
    return get_model().encode([normalize_text(text)], normalize_embeddings=True)[0]
