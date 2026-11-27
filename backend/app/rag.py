"""Hybrid retrieval over the markdown help center.

- Chunking: one chunk per `##` section (sections are short, self-contained answers).
- Lexical: BM25 with a light stemmer + a few support-domain synonyms.
- Semantic: embeddings from an OpenAI-compatible endpoint (nomic-embed-text by default), cached in SQLite by content hash.
- Fusion: reciprocal rank fusion, then a relevance gate so off-topic questions get *no* context rather than noise.
If the embedding endpoint is unavailable the retriever degrades to BM25-only and reports it via /api/health.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from openai import OpenAI

from . import db
from .config import Settings

log = logging.getLogger(__name__)

STOPWORDS = set("""a an and are as at be been but by can could did do does for from had has have how i if in into is it its
me my no not of on or our please so than that the their them then there these they this to too us was we were what when where
which who why will with would you your yours i'm im want need get got just about any also""".split())

SYNONYMS = {
    "money": ["refund"], "reimburse": ["refund"], "reimbursement": ["refund"], "repay": ["refund"],
    "send": ["return"], "exchange": ["return"],
    "track": ["tracking"], "package": ["shipping", "delivery"], "parcel": ["shipping", "delivery"],
    "arrive": ["delivery"], "late": ["delayed"], "lost": ["delayed", "lost"], "missing": ["lost"],
    "broken": ["damaged"], "cracked": ["damaged"], "defect": ["defective"], "faulty": ["defective"],
    "guarantee": ["warranty"], "password": ["password", "reset"], "login": ["account", "password"],
    "points": ["rewards"], "loyalty": ["rewards"], "abroad": ["international"], "overseas": ["international"],
    "customs": ["duties"], "tax": ["duties", "taxes"], "human": ["human", "support"], "person": ["human"],
    "cost": ["costs"], "fee": ["costs"], "price": ["price", "pricing"], "card": ["payment"],
}


def stem(token: str) -> str:
    t = token
    for suf in ("ations", "ation", "ings", "ing", "ies", "ed", "es", "s"):
        if len(t) > len(suf) + 2 and t.endswith(suf):
            t = t[: -len(suf)] + ("y" if suf == "ies" else "")
            break
    if len(t) > 3 and t[-1] == t[-2] and t[-1] not in "aeiou":  # cancell -> cancel, shipp -> ship
        t = t[:-1]
    return t


def tokenize(text: str, expand: bool = False) -> list[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    out: list[str] = []
    for w in words:
        if w in STOPWORDS:
            continue
        out.append(stem(w))
        if expand and w in SYNONYMS:
            out.extend(stem(s) for s in SYNONYMS[w])
    return out


@dataclass(frozen=True)
class Chunk:
    id: str
    doc_id: str
    doc_title: str
    section: str
    body: str

    @property
    def text(self) -> str:
        return f"{self.doc_title} > {self.section}\n{self.body}"

    @property
    def hash(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()[:32]


def load_chunks(kb_dir: Path) -> list[Chunk]:
    chunks: list[Chunk] = []
    for path in sorted(Path(kb_dir).glob("*.md")):
        doc_id = path.stem
        title, section, body = doc_id, None, []

        def flush():
            if section and "".join(body).strip():
                chunks.append(Chunk(id=f"{doc_id}#{_slug(section)}", doc_id=doc_id, doc_title=title,
                                    section=section, body="\n".join(body).strip()))

        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
            elif line.startswith("## "):
                flush()
                section, body = line[3:].strip(), []
            else:
                body.append(line)
        flush()
    return chunks


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


class BM25:
    def __init__(self, docs: Sequence[list[str]], k1: float = 1.4, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs = [Counter(d) for d in docs]
        self.lens = [len(d) for d in docs]
        self.avg = sum(self.lens) / max(len(docs), 1)
        df: Counter[str] = Counter()
        for d in docs:
            df.update(set(d))
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query: list[str]) -> list[float]:
        out = []
        for tf, ln in zip(self.docs, self.lens):
            s = 0.0
            for t in set(query):
                if t in tf:
                    f = tf[t]
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * ln / self.avg))
            out.append(s)
        return out


@dataclass
class Hit:
    chunk: Chunk
    score: float          # fused score
    bm25: float
    cosine: float | None

    def to_source(self, ref: int) -> dict:
        return {"ref": ref, "id": self.chunk.id, "doc_id": self.chunk.doc_id, "title": self.chunk.doc_title,
                "section": self.chunk.section, "snippet": _plain(self.chunk.body)[:280]}


def _plain(md: str) -> str:
    """Snippets are shown as plain text in the UI: drop markdown emphasis and list markers."""
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", md)
    text = re.sub(r"^\s*[-*]\s+", "", text, flags=re.MULTILINE)
    return re.sub(r"\s*\n\s*", " ", text).strip()


def _cos(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class Retriever:
    # Relevance gate, calibrated on 17 probe queries (see ENGINEERING_LOG): off-topic queries peak at
    # cosine 0.51 / BM25 0.0; relevant top hits are >= 0.61 / >= 3.7. Keep a hit if either signal is on-topic.
    MIN_COSINE = 0.60
    MIN_BM25 = 3.0

    def __init__(self, settings: Settings, chunks: list[Chunk]):
        self.settings = settings
        self.chunks = chunks
        self.bm25 = BM25([tokenize(c.text) for c in chunks])
        self.vectors: list[list[float]] | None = None
        self.embedding_error: str | None = None
        self._client: OpenAI | None = None

    # ---- embeddings -------------------------------------------------------------------------
    def _embed(self, texts: list[str]) -> list[list[float]]:
        if self._client is None:
            self._client = OpenAI(base_url=self.settings.llm_base_url, api_key=self.settings.llm_api_key,
                                  timeout=30, max_retries=1)
        r = self._client.embeddings.create(model=self.settings.embed_model, input=texts)
        return [d.embedding for d in r.data]

    def build_embeddings(self) -> None:
        if not self.settings.embeddings_enabled:
            self.embedding_error = "disabled by configuration"
            return
        model = self.settings.embed_model
        try:
            with db.connect() as conn:
                cached = {r["content_hash"]: json.loads(r["vector"]) for r in
                          conn.execute("SELECT content_hash, vector FROM kb_embeddings WHERE model=?", (model,))}
                missing = [c for c in self.chunks if c.hash not in cached]
                if missing:
                    vecs = self._embed([self.settings.embed_doc_prefix + c.text for c in missing])
                    for c, v in zip(missing, vecs):
                        cached[c.hash] = v
                        conn.execute("INSERT OR REPLACE INTO kb_embeddings (content_hash, model, vector) VALUES (?,?,?)",
                                     (c.hash, model, json.dumps(v)))
            self.vectors = [cached[c.hash] for c in self.chunks]
            self.embedding_error = None
            log.info("Embeddings ready for %d chunks (%d newly computed)", len(self.chunks), len(missing))
        except Exception as e:  # degrade gracefully to BM25-only
            self.vectors = None
            self.embedding_error = f"{type(e).__name__}: {e}"[:200]
            log.warning("Embeddings unavailable, using BM25 only: %s", self.embedding_error)

    @property
    def mode(self) -> str:
        return "hybrid" if self.vectors is not None else "bm25"

    # ---- search -----------------------------------------------------------------------------
    def search(self, query: str, k: int = 4) -> list[Hit]:
        query = (query or "").strip()[:1000]
        if not query:
            return []
        bm = self.bm25.scores(tokenize(query, expand=True))
        cos: list[float] | None = None
        if self.vectors is not None:
            try:
                qv = self._embed([self.settings.embed_query_prefix + query])[0]
                cos = [_cos(qv, v) for v in self.vectors]
            except Exception as e:
                log.warning("Query embedding failed, BM25 only for this query: %s", e)
        n = len(self.chunks)
        bm_rank = {i: r for r, i in enumerate(sorted(range(n), key=lambda i: -bm[i]))}
        fused = [1 / (60 + bm_rank[i]) if bm[i] > 0 else 0.0 for i in range(n)]
        if cos is not None:
            cos_rank = {i: r for r, i in enumerate(sorted(range(n), key=lambda i: -cos[i]))}
            fused = [fused[i] + 1 / (60 + cos_rank[i]) for i in range(n)]
        order = sorted(range(n), key=lambda i: -fused[i])
        hits: list[Hit] = []
        for i in order:
            relevant = bm[i] >= self.MIN_BM25 or (cos is not None and cos[i] >= self.MIN_COSINE)
            if relevant:
                hits.append(Hit(self.chunks[i], fused[i], bm[i], cos[i] if cos else None))
            if len(hits) >= k:
                break
        return hits
