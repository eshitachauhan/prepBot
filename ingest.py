import os
import re
import chromadb
from chromadb.utils import embedding_functions
from pypdf import PdfReader

# ---------------------------------------------------------------
# Settings (change these in one place)
# ---------------------------------------------------------------
DATA_DIR = "data"                  # scraped pages (.md), plus any .txt / .pdf you add
DB_PATH = "chroma_db"              # ChromaDB saves its files in this folder
COLLECTION_NAME = "prepbot_docs"
EMBED_MODEL = "all-MiniLM-L6-v2"   # same model your chatbot already uses
CHUNK_SIZE = 800                   # max characters per chunk
CHUNK_OVERLAP = 150                # characters repeated between neighbouring size-based chunks
MIN_SECTION_SIZE = 200             # sections shorter than this get merged into the next one


def get_embedding_function():
    return embedding_functions.SentenceTransformerEmbeddingFunction(
        model_name=EMBED_MODEL
    )


# ---------------------------------------------------------------
# Step 1: LOAD a document into plain text
# ---------------------------------------------------------------
def load_document(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in (".txt", ".md"):
        with open(path, encoding="utf-8") as f:
            return f.read()
    if ext == ".pdf":
        reader = PdfReader(path)
        return "\n\n".join((page.extract_text() or "") for page in reader.pages)
    return None  # unsupported file type, skip it


# ---------------------------------------------------------------
# Step 2a: size-based chunking (used for PDFs/plain text, and for
# sections that are too long). Cuts at word boundaries.
# ---------------------------------------------------------------
def _windows(text, size, overlap):
    """Cut one very long unit into overlapping windows, at word boundaries."""
    out = []
    while len(text) > size:
        cut = text.rfind(" ", 0, size)
        if cut < size // 2:
            cut = size
        out.append(text[:cut].strip())
        start = max(cut - overlap, cut // 2)       # always move forward
        text = text[start:]
        if " " in text[:30]:                       # don't start in the middle of a word
            text = text.split(" ", 1)[1]
    if text.strip():
        out.append(text.strip())
    return out


def chunk_text(text, chunk_size=CHUNK_SIZE, overlap=CHUNK_OVERLAP):
    overlap = min(overlap, chunk_size // 5)
    limit = chunk_size - overlap - 2      # leaves room for the overlap, so chunks never exceed chunk_size

    # 1. break the text into units: paragraphs, or single lines for long bullet lists
    units = []
    for block in text.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        if len(block) > limit and "\n" in block:
            units.extend(ln.strip() for ln in block.split("\n") if ln.strip())
        else:
            units.append(block)

    # 2. pack units into chunks. A single unit too long for a chunk is cut into
    # overlapping windows on its own (so the overlap is never applied twice).
    chunks = []
    current = ""
    for unit in units:
        if len(unit) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(_windows(unit, chunk_size, overlap))
            continue

        bullets = current and unit.startswith("- ") and current.splitlines()[-1].startswith("- ")
        sep = "\n" if bullets else "\n\n"
        if len(current) + len(sep) + len(unit) <= chunk_size:
            current = (current + sep + unit) if current else unit
        else:
            chunks.append(current)
            tail = current[-overlap:]
            if " " in tail:
                tail = tail.split(" ", 1)[1]
            current = (tail + "\n\n" + unit) if tail else unit
    if current:
        chunks.append(current)
    return chunks


# ---------------------------------------------------------------
# Step 2b: heading-aware chunking for markdown (what scrape.py produces).
# One section = one topic, so a topic is never mixed with its neighbour.
# Each chunk starts with its heading path ("Title > Section") so the chunk
# carries its own context into the embedding and into Gemini's prompt.
# ---------------------------------------------------------------
def split_sections(text):
    sections = []      # list of (heading_path, body_text)
    stack = []         # (level, heading) pairs
    body = []
    in_code = False

    def flush():
        content = "\n".join(body).strip()
        if content:
            sections.append((" > ".join(h for _, h in stack), content))
        body.clear()

    for line in text.splitlines():
        if line.strip().startswith("```"):
            in_code = not in_code          # '#' inside code blocks is NOT a heading
        m = None if in_code else re.match(r"^(#{1,6})\s+(.*\S)\s*$", line)
        if m:
            flush()
            level = len(m.group(1))
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, m.group(2)))
        else:
            body.append(line)
    flush()
    return sections


def chunk_markdown(text, chunk_size=CHUNK_SIZE, overlap=CHUNK_OVERLAP,
                   min_size=MIN_SECTION_SIZE):
    chunks = []

    def emit(path, body):
        """Store one chunk (or several, if the section is long), each prefixed with its heading path."""
        prefix = path + "\n\n"
        if len(prefix) + len(body) <= chunk_size:
            chunks.append(prefix + body)
        else:
            room = max(200, chunk_size - len(prefix))
            for piece in chunk_text(body, room, overlap):
                chunks.append(prefix + piece)

    # Sections that are tiny on their own are merged with the section(s) right after
    # them (their own heading is kept as a line inside the chunk), but only while the
    # merged chunk still fits in chunk_size. Normal-sized sections stand alone.
    carry_path, carry = None, ""
    for path, body in split_sections(text):
        leaf = path.split(" > ")[-1]
        piece = f"{leaf}\n{body}"

        if carry:
            if len(carry_path) + 2 + len(carry) + 2 + len(piece) <= chunk_size:
                carry += "\n\n" + piece
                if len(carry) >= min_size:      # big enough now, so store it
                    emit(carry_path, carry)
                    carry_path, carry = None, ""
                continue
            emit(carry_path, carry)             # next section doesn't fit: store what we have
            carry_path, carry = None, ""

        if len(body) < min_size:
            carry_path, carry = path, body      # too small alone: wait for the next section
        else:
            emit(path, body)

    if carry:
        emit(carry_path, carry)
    return chunks


def make_chunks(text):
    has_headings = re.search(r"^#{1,6}\s", text, re.M) is not None
    return chunk_markdown(text) if has_headings else chunk_text(text)


# ---------------------------------------------------------------
# Step 3: EMBED + STORE in ChromaDB
# ---------------------------------------------------------------
def main():
    client = chromadb.PersistentClient(path=DB_PATH)

    # Start fresh every run, so re-running never creates duplicates
    try:
        client.delete_collection(COLLECTION_NAME)
    except Exception:
        pass

    collection = client.create_collection(
        name=COLLECTION_NAME,
        embedding_function=get_embedding_function(),
        metadata={"hnsw:space": "cosine"},  # distance = 1 - cosine similarity (lower = closer)
    )

    if not os.path.isdir(DATA_DIR):
        print(f"Folder '{DATA_DIR}' not found. Run scrape.py or create it and add some files.")
        return

    total_chunks = 0
    for filename in sorted(os.listdir(DATA_DIR)):
        path = os.path.join(DATA_DIR, filename)
        text = load_document(path)
        if not text or not text.strip():
            print(f"Skipped {filename} (unsupported or empty)")
            continue

        # scraped pages carry a "Source: <url>" line; keep it as metadata, not as chunk text
        url = ""
        m = re.search(r"^Source:\s*(\S+)\s*$", text, re.M)
        if m:
            url = m.group(1)
            text = text.replace(m.group(0), "", 1)

        chunks = make_chunks(text)
        if not chunks:
            print(f"Skipped {filename} (no usable text)")
            continue

        collection.add(
            documents=chunks,
            metadatas=[{"source": filename, "chunk": i, "url": url} for i in range(len(chunks))],
            ids=[f"{filename}-{i}" for i in range(len(chunks))],
        )
        total_chunks += len(chunks)
        print(f"{filename}: {len(chunks)} chunks")

    print(f"\nDone. {total_chunks} chunks stored in '{DB_PATH}'.")


if __name__ == "__main__":
    main()