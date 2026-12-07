# ARCHILLES

**Ask your library. Get cited answers.**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.11–3.12](https://img.shields.io/badge/python-3.11--3.12-blue.svg)](https://www.python.org/downloads/)
[![MCP Compatible](https://img.shields.io/badge/MCP-Compatible-green.svg)](https://modelcontextprotocol.io/)

---

**[Why Archilles?](docs/WHY.md)** • **[Quick Start](#quick-start)** • **[Features](#key-features)** • **[Documentation](#documentation)** • **[Roadmap](docs/ROADMAP.md)** • **[archilles.org](https://archilles.org)**

---

## What Archilles does

Archilles reads a scholar's library as it stands — the Zotero collections, the Calibre shelves, the Obsidian vault, or any folder of documents — and makes all of them searchable with one query. It indexes not only the texts but the order around them: tags and collections, comments, highlights and margin notes, and within each book its chapters and headings. Close reading takes every word seriously; close indexing does the same for every passage of a whole library.

A question in plain language finds the passages that answer it, even where they use other words or another language; names, technical terms and exact phrases are found exactly. Indexes and bibliographies step back by default, so the search lands in the argument itself. Every passage found carries its provenance — book, chapter, page — and can be checked against the book on your own disk.

The library is only ever read. Its arrangement, its tags and its annotations remain the scholar's own. Your own writing has a place of its own: an Obsidian vault for drafts, notes and exported AI conversations, indexed beside the sources and never mixed with them.

Your documents and the index stay on your machine; indexing and search run locally. The reasoning goes to the model you choose — a cloud assistant by deliberate decision, or a local model. Archilles runs natively with MCP clients that launch local servers, such as Claude Desktop, Claude Code, Cursor and Antigravity. The ChatGPT and Gemini apps connect by a remote URL, which has to be reachable from the internet, usually through a tunnel; the MCP guide describes the setup.

Why it is built this way: **[Why Archilles →](docs/WHY.md)**

---

## Key Features

### 📚 **One index, all sources**
Zotero, Calibre and Obsidian — or any folder of documents — are searched together with one query. Each source keeps its own metadata: authors, titles, tags, collections, comments and custom fields.

### 🧠 **Search by meaning**
Ask in plain language and find the passages that answer, even where they never use your words.

### ⚡ **Words beside meaning**
A word index runs alongside the semantic search (BGE-M3 embeddings plus BM25), so names, Latin phrases and technical terms are found exactly.

### 💬 **Your annotations, searchable**
Highlights and notes from Zotero, the Calibre viewer, Kindle and PDF files are indexed as objects in their own right. A query can return not only what a source says, but what you thought of it.

### 📑 **Citable PDF text** *(Scriptor bundles)*
For a PDF that has a *Scriptor bundle*, Archilles indexes the text that [archilles-scriptor](https://github.com/kasssandr/archilles-scriptor) prepared from it: paragraphs rejoined, running heads removed, every footnote attached to its sentence. A hit cites the page number as printed and says whether that number stood on the page or was inferred. The bundle is a Markdown file you can correct by hand, and the corrected text is what gets indexed. [More ↓](#scriptor-bundles)

### 🔗 **MCP-native**
Your AI assistant searches your library directly. Clients that launch local servers start Archilles themselves; clients that expect a URL reach it over Streamable HTTP, or behind a public address for the ChatGPT and Gemini apps. See [MCP Integration Guide →](docs/MCP_GUIDE.md)

### 🌍 **Multilingual**
Search across 75+ languages — German, English, Latin, Greek, French — or all at once. A question in English finds its answer in a German or French source.

### 🎯 **A second reading** *(optional)*
A cross-encoder (BAAI/bge-reranker-v2-m3) reads the strongest candidates again, each weighed directly against the question.

### 🔖 **Research interests**
Register the keywords of a project once and they lift the matching passages in every later search, without re-indexing. Switch between projects in seconds with the `set_research_interests` tool.

### 📤 **Bibliography export**
Export your library, or any filtered part of it, as BibTeX, RIS, EndNote, JSON or CSV. Filter by author, tag or year.

### 🔄 **Scheduled routines** *(Windows)*
One installer sets up scheduled scans for Zotero, Calibre and Obsidian, so the index keeps pace with your library unattended. Cadences are adjustable. See [MCP Guide → Option E](docs/MCP_GUIDE.md#option-e-unified-scheduled-routines-multi-source-windows).

---

## Quick Start

### Prerequisites
- Python 3.11 or 3.12 (3.13+ not yet tested)
- A library in Zotero, Calibre or Obsidian — or a folder of documents
- (Optional) An MCP client such as [Claude Desktop](https://claude.ai/download)

### Installation

```bash
# Clone the repository
git clone https://github.com/kasssandr/archilles.git
cd archilles

# Install dependencies
pip install -r requirements.txt

# Set your library path
# Windows PowerShell:
$env:ARCHILLES_LIBRARY_PATH = "D:\Your-Library"
# Linux/Mac:
export ARCHILLES_LIBRARY_PATH="/path/to/your/Library"
```

### Index Your First Book

```bash
# Index a single book
python scripts/rag_demo.py index "/path/to/your/library/Author/Book/book.pdf"

# Check your index
python scripts/rag_demo.py stats
```

### Batch Index by Tag

```bash
# Preview what would be indexed (dry run)
python scripts/batch_index.py --tag "Your-Tag" --dry-run

# Index all books with a specific tag
python scripts/batch_index.py --tag "History"

# Index with progress logging
python scripts/batch_index.py --tag "History" --log indexing.json

# Resume interrupted indexing (skip already indexed books)
python scripts/batch_index.py --tag "History" --skip-existing
```

### Search Your Library

```bash
# Hybrid search (recommended - combines semantic + keyword)
python scripts/rag_demo.py query "trade networks in medieval Europe"

# Filter by language
python scripts/rag_demo.py query "Rex" --language la

# Filter by tags
python scripts/rag_demo.py query "political theory" --tag-filter Philosophy History

# Export results to Markdown (for Obsidian or Joplin)
python scripts/rag_demo.py query "consciousness" --export results.md
```

### Claude Desktop Integration

Add to your Claude Desktop config (`%APPDATA%\Claude\claude_desktop_config.json` on Windows):

```json
{
  "mcpServers": {
    "archilles": {
      "command": "python",
      "args": ["C:/Users/YOU/archilles/mcp_server.py"],
      "env": {
        "ARCHILLES_LIBRARY_PATH": "D:/Your-Library"
      }
    }
  }
}
```

Then ask in natural language, for example:
- *"Search my books for discussions of political legitimacy"*
- *"Find annotations about consciousness"*
- *"What did I highlight about medieval trade?"*
- *"List all books by Hannah Arendt in my library"*
- *"Set my research interests to: prosopography, late antique senators, cursus honorum"*
- *"Export my Philosophy books as BibTeX"*

**📖 [Full Installation Guide →](docs/INSTALLATION.md)**

### Keeping Your Index in Sync

As you add books, edit tags or highlight passages, the index falls behind your library. The built-in **Watchdog** closes that gap:

- **Claude users** — create a Routine that calls the `watchdog_scan` tool on whatever schedule fits. No shell, no scheduler.
- **Everyone else** — run `python scripts/watchdog.py` via Windows Task Scheduler, cron or launchd. After the first scan, repeat scans take seconds.

Daily or weekly is usually enough. See **[MCP Integration Guide → Keeping Your Index in Sync](docs/MCP_GUIDE.md#keeping-your-index-in-sync)** for examples.

---

## How It Works

```
┌──────────────────────────────┐
│ Zotero · Calibre · Obsidian  │ ← Your library as it stands (texts, metadata,
│          · folders           │   tags, comments, annotations), read-only
└──────────────┬───────────────┘
               │
               ▼
┌──────────────────────────────┐
│          Extractors          │ ← Scriptor bundle (PDF, where one exists),
│                              │   PyMuPDF, EPUB, MOBI, DJVU...
└──────────────┬───────────────┘
               │
               ▼
┌──────────────────────────────┐
│           LanceDB            │ ← BGE-M3 embeddings + BM25 full-text
└──────────────┬───────────────┘
               │
               ▼
┌──────────────────────────────┐
│          Retriever           │ ← RRF fusion + optional cross-encoder
└──────────────┬───────────────┘
               │
               ▼
┌──────────────────────────────┐
│           Service            │ ← one facade for all consumers
└───────┬──────────┬───────┬───┘
        ▼          ▼       ▼
       MCP        Web     CLI   ← AI assistants, Streamlit UI, command line
```

### What Gets Indexed

- **Texts**: Full-text extraction from 30+ formats (PDF, EPUB, MOBI, DJVU and more), with OCR for scanned PDFs. A PDF with a [Scriptor bundle](#scriptor-bundles) is indexed from the bundle's text
- **Metadata**: Title, author, publisher, ISBN, language — from Zotero and Calibre
- **Tags and collections**: The order you have already given your library
- **Comments**: Calibre's comments field and custom fields (reading status, projects, ratings)
- **Annotations**: Highlights and notes from Zotero, the Calibre viewer, Kindle and PDF files (searchable via `search_annotations`)
- **Notes**: Markdown files from an Obsidian vault or a folder, with patterns to keep private notes out

### Search Technology

- **BGE-M3 embeddings**: Multilingual semantic search (1024 dimensions)
- **BM25 keyword search**: Exact matching for names, Latin phrases, technical terms
- **Reciprocal Rank Fusion (RRF)**: Combines semantic and keyword results (stage 1)
- **Cross-encoder reranking** *(optional)*: BAAI/bge-reranker-v2-m3 rescores the top candidates (stage 2)
- **Stop-word removal** for EN, DE, FR, ES, IT, PT, NL, LA, RU, EL, HE, AR, at indexing and query time
- **Section filtering**: Bibliography, index and front matter stay out of content results
- **Context expansion**: Small-to-Big retrieval shows the surrounding text
- **Weighting**: Your comments and tag matches carry extra weight in the ranking
- **Research interests**: Additive keyword weighting at query time, no re-indexing

### Scriptor Bundles

A bundle is one folder per book, `<library>/.archilles/scriptor/<book id>/`. It holds the text that [Scriptor](https://github.com/kasssandr/archilles-scriptor) made of the book's PDF (`book.md`) and a few companion files: where each page number came from, how the book is divided, how each footnote is numbered in print, and what Scriptor was unsure about.

Where indexing finds such a folder, it reads that text **instead of the PDF**. The book itself stays what it was: title, author, tags, your annotations and the link that opens it still belong to the book in Zotero or Calibre. Only the text source changes.

- **Citations you can check.** A hit says "p. 88", the page as printed, and whether the 88 stood on the page or was inferred. The `verify_citation` tool checks a quotation against the text of the page it names.
- **No apparatus in content results.** Scriptor names bibliography, index, notes sections and lists, so they stay out of content searches.
- **The text is yours.** A bundle is a durable file you may correct by hand, and the corrected version is the one in the index. Include `.archilles/scriptor/` in your backups: hand-corrected text cannot be rebuilt from the book.
- **A quality check.** A volume gets a bundle only where Scriptor's result passes it; every other volume is indexed from the PDF as before.

```bash
# Preview, then build, judge and index
python scripts/scriptor_prepare.py --tag "Key-Literature" --dry-run
python scripts/scriptor_prepare.py --tag "Key-Literature"
```

Workflow and details: **📘 [Usage Guide → Scriptor bundles](docs/USAGE.md#scriptor-bundles-pdf)**

### Configuration

Archilles reads optional configuration from `.archilles/config.json` inside your library:

```json
{
  "enable_reranking": true,
  "reranker_device": "cpu"
}
```

| Option | Default | Description |
|--------|---------|-------------|
| `enable_reranking` | auto | Cross-encoder reranking (more accurate but slower; downloads a ~560 MB model on first use). Unset: enabled on GPUs with ≥8 GB VRAM, disabled otherwise. Set `true`/`false` to override. |
| `reranker_device` | `"cpu"` | Device for reranker inference (`"cpu"` or `"cuda"`). CPU recommended when the GPU runs BGE-M3 |
| `rag_db_path` | `.archilles/rag_db` | Custom path for the vector database |

**🏗️ [Architecture Details →](docs/ARCHITECTURE.md)**

---

## Use Cases

### 📜 Historian
*"Find all discussions of trade routes between the Mediterranean and Northern Europe before 1500"*

Archilles searches across the whole library — Latin primary sources, German monographs, English translations — and surfaces passages by concept, not only by keyword.

### 📖 Literary Scholar
*"Trace the motif of the unreliable narrator across twentieth-century novels"*

Semantic search finds passages that *show* unreliable narration, even where the texts never use the term. Your annotations and comments point to the strongest examples.

### 🤔 Philosopher
*"Compare views on the hard problem of consciousness across Chalmers, Dennett, and Nagel"*

Exact matching on names meets semantic search on concepts. Your tags narrow the search to the relevant texts.

### 🎵 Musicologist
*"Find theoretical discussions of modal harmony in Renaissance treatises"*

Multilingual search works across Latin treatises, Italian commentary and modern scholarship. Technical terms are matched exactly, broader concepts by meaning.

### ⚖️ Legal Scholar
*"Locate all references to customary law in medieval court records"*

Primary sources and secondary literature are searched together. Custom fields such as "source type" or "jurisdiction" help sort the results.

---

## Current Release

- Full-text indexing (30+ formats), with OCR for scanned PDFs
- Hybrid search: semantic + keyword, fused via RRF, optional cross-encoder reranking
- Source adapters for Zotero, Calibre, Obsidian vaults and plain folders
- Annotation indexing from Zotero, the Calibre viewer, Kindle and PDF files
- MCP server: search, citation check, opening the original, metadata, annotations, bibliography, sync
- Scriptor bundles: printed page labels with their provenance, apparatus kept out of content results, `verify_citation`
- Structure-aware PDF chunking: chapter and section metadata from the table of contents
- Multilingual: 75+ languages, stop-word removal for 12
- Hardware-adaptive indexing: CUDA, Apple Silicon (MPS) or CPU, chosen automatically
- Incremental sync: the Watchdog indexes new and changed books without a full re-index
- Crash-safe batch indexing with checkpoints and backup rotation
- Bibliography export: BibTeX, RIS, EndNote, JSON, CSV
- Streamlit Web UI *(experimental)*

Complete reference: **🗂️ [Feature Catalog →](docs/FEATURES.md)** · Planned work: **📅 [Roadmap →](docs/ROADMAP.md)**

---

## Community & Contributing

### Get Help

- **Issues**: [GitHub Issues](https://github.com/kasssandr/archilles/issues) for bugs and feature requests
- **Discussions**: [GitHub Discussions](https://github.com/kasssandr/archilles/discussions) for questions and ideas
- **Documentation**: [Full documentation](docs/) for guides and troubleshooting

### Contribute

Archilles is open source (MIT License), built by a single maintainer around his own library. Contributions are welcome.

- Found a bug? [Open an issue](https://github.com/kasssandr/archilles/issues)
- Want to add a feature? Check [CONTRIBUTING.md](CONTRIBUTING.md)
- Improved documentation? Pull requests appreciated

### Beta Testing

Beta testers from all humanities disciplines are welcome. If you keep a substantial library in Zotero, Calibre or Obsidian and want to help shape Archilles, write in [GitHub Discussions](https://github.com/kasssandr/archilles/discussions).

**Code of Conduct**: See [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

---

## Documentation

🧭 **[Why Archilles?](docs/WHY.md)** – What it is for and the principles behind it
📖 **[Installation Guide](docs/INSTALLATION.md)** – Detailed setup instructions
📘 **[Usage Guide](docs/USAGE.md)** – All commands, MCP tools, and practical workflows
🗂️ **[Feature Catalog](docs/FEATURES.md)** – Complete reference of all implemented features
🏗️ **[Architecture](docs/ARCHITECTURE.md)** – Technical deep dive
🔌 **[MCP Integration](docs/MCP_GUIDE.md)** – Connect Archilles to your AI assistant
❓ **[FAQ](docs/FAQ.md)** – Frequently asked questions
🔧 **[Troubleshooting](docs/TROUBLESHOOTING.md)** – Common issues and solutions

---

## The Archilles Family

Scriptor prepares, Archilles retrieves, Archillator and Translatio translate — four tools, one path: from the printed apparatus to a citable answer, in any language, on your own machine. Scriptor and Archillator stand alone. Archilles installs Scriptor as a library, because it reads prepared documents through Scriptor's own reader instead of keeping a copy of the format; you run Scriptor yourself only for the books you want bundles for. Translatio installs Scriptor too and runs it at every step. All four are developed under one fixed charter: **local-first, source-true, the scholar as the acting subject**. Contributions are welcome within that charter; beyond it, the license invites forks.

- **[archilles-scriptor](https://github.com/kasssandr/archilles-scriptor)** — turns scholarly PDFs into Markdown whose footnotes stay anchored to their sentences and whose printed page labels survive as citation addresses.
- **[archillator](https://github.com/kasssandr/archillator)** — browser-based translation of books and academic texts that keeps the scholarly apparatus intact.
- **[archilles-translatio](https://github.com/kasssandr/archilles-translatio)** — a translation workshop on your own machine: it takes a text from the printed original through its master, its preparation and its translation to a PDF, EPUB or Word file that still cites the original's pages.

The interchange contract of the family — the *prepared document* — is specified in [PREPARED_FORMAT_SPEC](https://github.com/kasssandr/archilles-scriptor/blob/main/docs/PREPARED_FORMAT_SPEC.md). A prepared document kept beside a book in the library is its [Scriptor bundle](#scriptor-bundles): the same text is what Archilles indexes, what Archillator and Translatio translate and what you read.

---

## Legal & Privacy

### License
Archilles is released under the [MIT License](LICENSE). Free to use, modify, and distribute.

### Privacy
Your documents and the index stay on your machine, and Archilles collects no usage data. What reaches an AI model is what your assistant retrieves for a question — sent to the model you chose, cloud or local.

### User Responsibility
You are responsible for ensuring your use of Archilles complies with copyright law in your jurisdiction. Archilles is a tool for searching *your own* legally acquired library.

---

## Contact & Links

🌐 **Website**: [archilles.org](https://archilles.org) • [archilles.de](https://archilles.de)
💻 **GitHub**: [github.com/kasssandr/archilles](https://github.com/kasssandr/archilles)
💬 **Discussions**: [GitHub Discussions](https://github.com/kasssandr/archilles/discussions)
📧 **Contact**: [hello@archilles.org](mailto:hello@archilles.org)

---

*Archilles picks up where your library left off.*
