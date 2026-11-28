# Frequently Asked Questions

## General

### What is Archilles?

Archilles is a semantic search system for personal libraries in Zotero, Calibre and Obsidian, or any folder of documents. You search by meaning, not only by keyword: ask a question in plain language and get the passages that answer it, each with its citation — from across your whole library, in any language.

### Is it free?

Yes. Archilles is MIT licensed and free to use.

### Does it work offline?

Indexing and search do. They run on your machine; the only network access is the download of the BGE-M3 model on first run (~2.2 GB, cached afterwards) and, if you enable it, of the reranker. Whether your questions go online depends on the model you connect: a cloud assistant receives the passages it retrieves, a local model keeps everything on your machine.

### Do you collect any data?

No. Archilles collects no usage data of any kind.

---

## Installation

### What are the system requirements?

- Python 3.11 or higher
- 8 GB RAM minimum (16 GB recommended for large libraries)
- ~5 GB free disk space (model ~2.2 GB + index storage)
- A library in Zotero, Calibre or Obsidian, or a folder of documents

See [INSTALLATION.md](INSTALLATION.md) for the full guide.

### Does it work on Windows, macOS, and Linux?

**Windows** is the primary supported platform (tested on Windows 11). **macOS and Linux** should work — the code is cross-platform — but are not officially tested. If you run into platform-specific issues, please open a GitHub issue.

### Does it work on Apple Silicon (M1/M2/M3/M4)?

Yes. Archilles automatically detects Apple MPS (Metal Performance Shaders) and uses it for GPU-accelerated indexing on Apple Silicon Macs. No configuration needed.

### Can I use it without Claude Desktop?

Yes. Any MCP client that launches local servers works the same way, Cursor and Antigravity among them; see [MCP_GUIDE.md](MCP_GUIDE.md). The command-line interface (`scripts/rag_demo.py`) also works standalone.

---

## Indexing

### How long does indexing take?

It depends heavily on the format, length, and content of each book. Times on a 4 GB NVIDIA GPU (minimal profile):

| Book type | Typical range |
|-----------|--------------|
| EPUB / MOBI (any length) | 1–5 minutes |
| PDF, standard text (200–400 pages) | 5–15 minutes |
| PDF, dense academic content (400–600 pages) | 15–30 minutes |
| CPU only (no GPU) | roughly 3–5× slower than GPU |

Apple Silicon (MPS) is significantly faster than CPU-only. Modern chips (M2 Pro, M3, M3 Max) are broadly comparable to a modest NVIDIA GPU. Older Apple Silicon (M1, M2 Air) falls between GPU and CPU speed.

The first run also downloads the BGE-M3 model (~2.2 GB). After that, only the book processing time applies.

For a large library, batch indexing runs unattended in the background over days or weeks. Use `--skip-existing` to resume after any interruption.

### Does indexing modify my library?

No. Indexing only reads. Zotero's database and Calibre's `metadata.db` are opened read-only, and the books themselves are never changed.

### What happens if indexing is interrupted?

Nothing is lost. LanceDB writes are atomic per chunk. Use `--skip-existing` to resume where you left off:
```bash
python scripts/batch_index.py --tag "History" --skip-existing
```

### Which libraries can Archilles read?

Archilles reads its sources through adapters:
- **Zotero** — reads from Zotero's SQLite database
- **Calibre** — reads metadata from `metadata.db`
- **Obsidian** — indexes Markdown files with YAML frontmatter from an Obsidian vault
- **Folder** — indexes any directory of supported files (PDF, EPUB, TXT, etc.)

Set `ARCHILLES_LIBRARY_PATH` to point at any of these. The adapter is auto-detected from the directory structure.

### What file formats are supported?

PDF (primary), EPUB, MOBI, DJVU, HTML, TXT, and more — 30+ formats via PyMuPDF and format-specific extractors. Scanned PDFs are supported via Tesseract OCR (Linux requires `tesseract-ocr` installed separately).

### What is a Scriptor bundle?

The prepared text of one book, kept in `.archilles/scriptor/<book id>/` inside your library. [archilles-scriptor](https://github.com/kasssandr/archilles-scriptor) makes it from the book's PDF: paragraphs rejoined, running heads removed, footnotes attached to their sentences, printed page numbers kept, bibliography and index named as such. Where a book has a bundle, Archilles indexes that text instead of reading the PDF. The book keeps its metadata, tags and annotations.

You get citations to the printed page that say whether the number was read off the page or inferred, content searches without index and bibliography hits, and a text you can correct by hand. A volume only gets a bundle if it passes four checks against its PDF; one that fails is indexed from the PDF as before.

Bundles are optional and built by `scripts/scriptor_prepare.py`. See [USAGE.md](USAGE.md#scriptor-bundles-pdf).

### Do I need a bundle for every book?

No. Books without one are indexed on the built-in path. Bundles pay off for PDFs you cite from. If you plan to bundle a large part of your library, do it before the big embedding run: a book that gets its bundle afterwards is embedded a second time.

---

## Search

### Which search mode should I use?

- **Hybrid** (default): Best for most queries — combines semantic and keyword search
- **Semantic**: Better for broad concepts, thematic searches, and cross-language queries
- **Keyword**: Best for exact names, dates, technical terms, and Latin phrases

### What languages are supported?

75+ languages with automatic detection. BGE-M3 is multilingual — you can search in German, English, Latin, Greek, French, or any combination without changing settings. Use `--language la` to restrict results to a specific language.

### Why isn't my search finding results?

Common reasons:
1. The book hasn't been indexed yet — run `rag_demo.py stats` to see what's in the index
2. Wrong language filter — try removing `--language`
3. Too-specific a query — try hybrid mode or broaden the phrasing
4. The passage is in a bibliography, index, or front matter — these are excluded by default to reduce noise

### Can I search my annotations and highlights?

Yes. Highlights and notes from Zotero, the Calibre viewer, Kindle and PDF files, and Calibre comments, are indexed as separate chunk types and searchable via `search_annotations` in the MCP interface, or via `query --mode hybrid` in the CLI.

### Can I search several libraries at once?

Yes. When the master config (`~/.archilles/config.json`) lists more than one source — Zotero, Calibre, an Obsidian vault — one query searches all of them, and the results are merged by relevance. Each source keeps its own index; see [ARCHITECTURE.md](ARCHITECTURE.md).

---

## Technical

### Which embedding model does it use?

BGE-M3 (`BAAI/bge-m3`) — multilingual embeddings with 1024 dimensions. It handles 75+ languages and performs well on both short and long texts.

### Does it use GPU acceleration?

Yes, automatically:
- **NVIDIA CUDA**: detected and used automatically if PyTorch with CUDA is installed
- **Apple Silicon MPS**: detected and used automatically on M1/M2/M3/M4 Macs — faster than CPU, roughly comparable to a modest NVIDIA GPU on modern chips (M2 Pro, M3 and above)
- **CPU fallback**: always available if no GPU is detected; indexing is slower but search quality is identical

### Where is the vector database stored?

By default in `.archilles/rag_db/` inside your library folder. The path is configurable via `.archilles/config.json`:
```json
{ "rag_db_path": "/custom/path/to/rag_db" }
```

### Does Archilles write anything into my library folder?

Yes — one subfolder. Archilles creates `.archilles/` inside your library directory and stores the vector database there (`rag_db/`), and the Scriptor bundles if you build any (`scriptor/`). Your library files, Zotero's database and Calibre's `metadata.db` are never modified.

**Backup and sync implications:** The `.archilles/rag_db/` folder can grow to several gigabytes for large libraries. If you back up or sync your library (Dropbox, OneDrive, NAS mirror, Time Machine), this folder will be included. You may want to:
- **Exclude it from sync** if you don't need the index on other devices — it can always be rebuilt by re-indexing
- **Include it in backups** if re-indexing thousands of books would be costly in time

The index is fully reproducible from your books at any time. If it is lost or deleted, simply run `batch_index.py` again with `--skip-existing` to rebuild.

**The exception is `.archilles/scriptor/`.** A bundle you have corrected by hand is a source, not a derivative: it cannot be rebuilt from the book. Always include this folder in your backups. It is small, about twice the size of the books' plain text.

### Does it support cross-encoder reranking?

Yes, optionally. Enable it in `.archilles/config.json`:
```json
{ "enable_reranking": true }
```
This downloads an additional ~560 MB model (`bge-reranker-v2-m3`) and improves result ranking quality. Disabled by default.

---

## Privacy & Legal

### Is my library data sent anywhere?

Text extraction, embedding and search run on your machine, and your documents and the index stay there. What leaves it is what your AI assistant retrieves for a question, sent to the model you chose — a cloud assistant by deliberate decision, or a local model. If you connect through a tunnel (ChatGPT, the Gemini app), queries and passages also pass through the tunnel provider.

### Is it legal to index copyrighted books?

Archilles is designed for searching your own legally acquired library. You are responsible for compliance with copyright law in your jurisdiction.

### Can I use it for commercial research?

The software is MIT licensed (free for commercial use). Compliance with copyright law for the content you index is your responsibility.

---

## Roadmap

### What is planned next?

See [ROADMAP.md](ROADMAP.md).

### Can I contribute?

Yes. See [CONTRIBUTING.md](../CONTRIBUTING.md) for how to report bugs, request features, and submit pull requests.

---

## Troubleshooting

For specific error messages and common issues, see [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

---

*Didn't find your answer? Ask in [GitHub Discussions](https://github.com/kasssandr/archilles/discussions) or open an [issue](https://github.com/kasssandr/archilles/issues).*
