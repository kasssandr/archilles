# Glossary

The words the Archilles family uses for its things. The family is archilles,
scriptor, translatio and the archillator. Here each word has one meaning and
each thing one word. A tool that needs words of its own keeps them in a
glossary of its own and takes the rest from here.

An entry gives the English term, which code, file names and documentation use;
the German term; and the identifier in code, where there is one. Where a field
has a settled term for a thing, the entry uses it: textual scholarship,
publishing, translation studies, library science. Under *Avoid* stand words
that have been used for the same thing and are not to be used for it any more.

The glossary names things; it does not define formats. The master and its
sidecars are specified in scriptor's
[format specification](https://github.com/kasssandr/archilles-scriptor/blob/master/docs/PREPARED_FORMAT_SPEC.md).

## Sources and texts

### source
*Bestand* · code: `source_type`, `src/adapters/`

A collection Archilles indexes: a Zotero library, a Calibre library, an
Obsidian vault or any folder of documents.

*Avoid:* in German *Quelle*, which to a historian means a primary source.

### original
*Original* · code: `original`

The published text a master is made from: a book, an article or an offprint,
as printed or as issued. Its pages and its note numbers are what a reader
cites.

*Avoid:* source, source PDF; in German *Vorlage*, which means the printed
original as often as a template.

### source text
*Ausgangstext* · code: `source_text`; file: `book.translate.md`

The master made ready for translation: what a translator must leave alone is
protected, and how quotations in third languages and names are to be treated
is decided. Scriptor makes its first version, Translatio finishes it in its
preparation stage, and the archillator reads the same file. The term comes
from translation studies, where the translation is the *target text*.

*Avoid:* translation profile, template; in German *Vorlage*.

### base text
*Textgrundlage* · code: `base_text`

The text Archilles indexes for a book: the master of its bundle where the
library holds one, otherwise the book's own file. Only the text is replaced;
the book keeps its metadata and its annotations. The term comes from textual
scholarship, where the base text is the witness an edition is founded on.

*Avoid:* text source.

## The prepared text

### master
*Master* · code: `master`; file: `book.md`

The Markdown text of an original, with its printed page labels and its
footnotes kept in place. Everything else is made from it: the index, the
source text, the settings as PDF, EPUB or Word. Once corrected by hand it is
the text of record and is never built again. The format specification calls
the file's role the *deliverable*.

*Avoid:* transcript.

### bundle
*Bündel* · code: `bundle`

A master and its sidecars, kept together in one folder. Archilles keeps one
per book at `<library>/.archilles/scriptor/<key>/`. A bundle whose master has
been corrected is kept, never regenerated.

### proof
*Korrekturabzug* · file: `book.proof.md`

The master with the flags where the conversion was in doubt, for a person to
check and correct; the flags stand nowhere else in the text. The term is
publishing's, where the proof is the copy that is checked before a text is
released.

*Avoid:* review copy, `book.review.md` (its name before format 0.8.0), which
in publishing is a copy sent to reviewers; annotated master; in German
*Proof*, which few outside the trade understand.

### sidecar
*Sidecar* · files: `book.md.*`

A file beside the master that records what the master cannot: where each page
label came from, how the volume is divided, which printed note stands behind
each footnote. A sidecar never carries text that is missing from the master.

### enrichments
*Anreicherungen* · code: `enrichments`

What is added to a text beyond what its author wrote: translations of passages
in third languages, corrigenda, addenda from later editions. Each stands in
square brackets behind the place it concerns, opened by a label, as editors
set their additions.

### reading edition
*Leseausgabe* · code: `reading`

The text without its enrichments.

*Avoid:* reading version; in German *Lesefassung*.

### study edition
*Studienausgabe* · code: `study`

The text with its enrichments, as lettered notes or in brackets in the text.
Where a text has no enrichments, the reading and the study edition are one
text.

*Avoid:* study version; in German *Studienfassung*. *Fassung* is a version of
a text, and *Lesefassung* once meant what is now the study edition.
