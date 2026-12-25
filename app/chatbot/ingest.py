"""
Builds the FAISS vector index used by the ByeLaw AI Chatbot.

Run via:  flask build-byelaw-index
(scans every *.pdf in app.config["BYELAWS_DIR"] — by default data/byelaws/ —
so it picks up both the seed Model_Byelaws_2014.pdf and anything a
committee member later uploads via the chatbot's "Add Society Document"
feature.)

Uses a lightweight, dependency-minimal stack (pypdf + sentence-transformers
+ raw faiss), rather than the langchain wrappers used in an earlier version
of this file — same end result, fewer/heavier dependencies to install.

Each chunk is tagged with the Bye-law number it most likely belongs to
(detected via a regex over "Bye-law <n>" / "Byelaw <n>" headers), plus its
source filename and page, so the chatbot can cite "Bye-law 68, Page 41".
"""
import os
import re
import glob
import pickle
from flask import current_app

BYELAW_HEADER_RE = re.compile(r"bye[-\s]?law\s+(\d+)", re.IGNORECASE)

INDEX_FILENAME = "index.faiss"
METADATA_FILENAME = "metadata.pkl"


def _detect_byelaw_no(text: str, fallback=None):
    match = BYELAW_HEADER_RE.search(text)
    return match.group(1) if match else fallback


def _extract_chunks_from_pdf(pdf_path, chunk_size=900, overlap=150):
    """Splits one PDF into overlapping character chunks, tagging each with
    its source filename, 1-indexed page number, and best-guess Bye-law
    number (carried forward from the last page/chunk where one was seen,
    so chunks that fall between headers still get a citation)."""
    from pypdf import PdfReader

    reader = PdfReader(pdf_path)
    filename = os.path.basename(pdf_path)
    chunks = []
    current_byelaw = None

    for page_num, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        text = " ".join(text.split())
        if not text:
            continue

        current_byelaw = _detect_byelaw_no(text, fallback=current_byelaw)

        start = 0
        while start < len(text):
            end = start + chunk_size
            chunk_text = text[start:end]
            chunk_byelaw = _detect_byelaw_no(chunk_text, fallback=current_byelaw)
            chunks.append({
                "source": filename,
                "page": page_num,
                "byelaw_no": chunk_byelaw,
                "text": chunk_text,
            })
            start += max(chunk_size - overlap, 1)

    return chunks


def build_index(byelaws_dir: str = None, index_dir: str = None):
    """Scans every PDF in `byelaws_dir`, embeds all chunks, and writes a
    fresh FAISS index + metadata file to `index_dir`. Returns the number of
    chunks indexed. Raises FileNotFoundError if no PDFs are present."""
    # Imported lazily: these are heavy ML libraries only needed when
    # actually (re)building the index, not on every app boot.
    import faiss
    from sentence_transformers import SentenceTransformer

    byelaws_dir = byelaws_dir or current_app.config["BYELAWS_DIR"]
    index_dir = index_dir or current_app.config["FAISS_INDEX_DIR"]

    os.makedirs(byelaws_dir, exist_ok=True)
    os.makedirs(index_dir, exist_ok=True)

    pdf_files = sorted(glob.glob(os.path.join(byelaws_dir, "*.pdf")))
    if not pdf_files:
        raise FileNotFoundError(
            f"No PDF files found in {byelaws_dir}. Upload 'Model_Byelaws_2014.pdf' "
            "(or any society bye-law document) there first."
        )

    all_chunks = []
    for pdf_path in pdf_files:
        all_chunks.extend(_extract_chunks_from_pdf(pdf_path))

    if not all_chunks:
        raise ValueError("No text could be extracted from the PDF(s). Are they scanned images without OCR text?")

    embedder = SentenceTransformer(current_app.config["EMBEDDING_MODEL"])
    texts = [c["text"] for c in all_chunks]
    embeddings = embedder.encode(texts, show_progress_bar=False, convert_to_numpy=True)

    dimension = embeddings.shape[1]
    index = faiss.IndexFlatL2(dimension)
    index.add(embeddings)

    faiss.write_index(index, os.path.join(index_dir, INDEX_FILENAME))
    with open(os.path.join(index_dir, METADATA_FILENAME), "wb") as f:
        pickle.dump(all_chunks, f)

    # A running app process may have an older index cached in memory
    # (see app/chatbot/rag.py) — drop it so the next question uses this
    # freshly rebuilt index instead of stale data.
    from app.chatbot.rag import invalidate_cache
    invalidate_cache()

    return len(all_chunks)
