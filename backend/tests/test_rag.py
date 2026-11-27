import pytest

from app.rag import Retriever, load_chunks, stem


@pytest.fixture(scope="module")
def retriever():
    from app.config import Settings
    s = Settings(embeddings_enabled=False)
    return Retriever(s, load_chunks(s.kb_dir))


def test_chunking(retriever):
    assert len(retriever.chunks) >= 30
    assert all(c.body and c.section for c in retriever.chunks)
    assert len({c.id for c in retriever.chunks}) == len(retriever.chunks)


def test_stemmer():
    assert stem("cancelled") == stem("cancel") == stem("cancellation")
    assert stem("refunds") == stem("refunded") == "refund"
    assert stem("shipping") == stem("shipped") == "ship"


@pytest.mark.parametrize("query,expected_doc", [
    ("what is the return window for electronics", "returns-and-refunds"),
    ("how long do refunds take to show on my card", "returns-and-refunds"),
    ("can I cancel an order that already shipped", "cancellations"),
    ("my package hasn't moved in a week, is it lost", "shipping"),
    ("do you ship to canada", "international"),
    ("how do i reset my password", "account-and-security"),
    ("the vase arrived broken", "damaged-items"),
    ("how many rewards points do i earn per dollar", "lumen-rewards"),
    ("the price dropped after I bought it", "payments"),
    ("is the sofa covered by warranty", "warranty"),
    ("what are your support hours", "contact-and-hours"),
])
def test_bm25_finds_right_article(retriever, query, expected_doc):
    hits = retriever.search(query, k=3)
    assert hits, f"no hits for {query!r}"
    assert expected_doc in [h.chunk.doc_id for h in hits[:2]], [h.chunk.id for h in hits]


@pytest.mark.parametrize("query", ["who won the world cup", "write me a poem about cats", "hello", ""])
def test_off_topic_returns_nothing(retriever, query):
    assert retriever.search(query) == []


def test_hybrid_mode_with_local_embeddings():
    """Exercises the real embedding endpoint when available (skipped otherwise)."""
    from app.config import Settings
    from app import db
    import tempfile, pathlib
    s = Settings(db_path=pathlib.Path(tempfile.mkdtemp()) / "e.db")
    db.configure(s.db_path)
    r = Retriever(s, load_chunks(s.kb_dir))
    r.build_embeddings()
    if r.mode != "hybrid":
        pytest.skip(f"embeddings unavailable: {r.embedding_error}")
    hits = r.search("I want my money back for a gadget", k=3)
    assert hits and hits[0].chunk.doc_id == "returns-and-refunds"
    assert r.search("what is the capital of france") == []
