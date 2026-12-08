"""Local retrieval over receipt PDFs (no external service, no embeddings API).

Pipeline: extract text from each PDF (pypdf) -> split into sections (a short line with
no colon starts a new section) -> BM25 keyword index -> top passages with their source.

Results are restricted to the receipt of the order asked about, so one customer's
query can never surface another customer's receipt.
"""

import datetime as _dt
import math
import re
import threading
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

RECEIPTS_DIR = Path(__file__).resolve().parent / "receipts"

_STOP = set("a an and are as at be by did do does for from has have i in is it its me my of on or "
            "our so still that the this to under was what when where which will with you your".split())
# Small, explicit query expansion for words customers use that receipts phrase differently.
_SYNONYMS = {
    "expire": ["valid", "until"], "expiry": ["valid", "until"], "expires": ["valid", "until"],
    "expiration": ["valid", "until"], "guarantee": ["warranty"], "serial": ["manufacturing"],
    "mfg": ["manufacturing"], "return": ["returns", "exchange"], "paid": ["payment", "amount"],
    "cost": ["amount", "paid"], "pay": ["payment", "amount", "paid"], "price": ["amount", "paid"], "bought": ["order", "date"],
    "purchased": ["order", "date"],
}


def today() -> _dt.date:
    """Indirection so tests can pin the date."""
    return _dt.date.today()


def tokenize(text: str) -> list[str]:
    out = []
    for tok in re.findall(r"[a-z0-9]+", text.lower()):
        if tok in _STOP:
            continue
        if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
            tok = tok[:-1]
        out.append(tok)
    return out


def expand(tokens: list[str]) -> list[str]:
    extra = [s for t in tokens for s in _SYNONYMS.get(t, [])]
    return tokens + tokenize(" ".join(extra))


@dataclass(frozen=True)
class Chunk:
    doc_id: str      # order id
    source: str      # file name + page, e.g. "ORD-1003.pdf#page=1"
    section: str
    text: str


def _is_heading(line: str) -> bool:
    return ":" not in line and len(line.split()) <= 4 and not line.endswith(".") and len(line) < 40


def chunk_text(doc_id: str, filename: str, page: int, text: str) -> list[Chunk]:
    chunks, section, lines = [], "Header", []

    def flush():
        if lines:
            chunks.append(Chunk(doc_id, f"{filename}#page={page}", section, " ".join(lines)))

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if _is_heading(line) and lines:
            flush()
            section, lines = line, []
        elif _is_heading(line):
            section = line
        else:
            lines.append(line)
    flush()
    return chunks


class BM25Index:
    def __init__(self, chunks: list[Chunk], k1: float = 1.5, b: float = 0.75):
        self.chunks = chunks
        self.k1, self.b = k1, b
        self.docs = [Counter(tokenize(f"{c.section} {c.text}")) for c in chunks]
        self.lengths = [sum(d.values()) for d in self.docs]
        self.avgdl = sum(self.lengths) / len(self.lengths) if chunks else 0.0
        df = Counter(t for d in self.docs for t in d)
        n = len(chunks)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, doc_id: str | None = None, k: int = 3) -> list[tuple[float, Chunk]]:
        q = expand(tokenize(query))
        scored = []
        for i, chunk in enumerate(self.chunks):
            if doc_id is not None and chunk.doc_id != doc_id:
                continue
            d, dl = self.docs[i], self.lengths[i]
            score = 0.0
            for t in q:
                f = d.get(t, 0)
                if f:
                    score += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / self.avgdl))
            if score > 0:
                scored.append((score, chunk))
        scored.sort(key=lambda x: -x[0])
        return scored[:k]

    def has_doc(self, doc_id: str) -> bool:
        return any(c.doc_id == doc_id for c in self.chunks)


def build_index(directory: Path = RECEIPTS_DIR) -> BM25Index:
    from pypdf import PdfReader

    chunks = []
    for pdf in sorted(directory.glob("*.pdf")):
        reader = PdfReader(str(pdf))
        for page_no, page in enumerate(reader.pages, start=1):
            chunks += chunk_text(pdf.stem.upper(), pdf.name, page_no, page.extract_text() or "")
    return BM25Index(chunks)


_INDEX: BM25Index | None = None
_LOCK = threading.Lock()


def get_index() -> BM25Index:
    global _INDEX
    with _LOCK:
        if _INDEX is None:
            _INDEX = build_index()
        return _INDEX
