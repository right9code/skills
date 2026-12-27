---
name: pdf-navigable
description: Make PDFs navigable by adding a sidebar bookmark outline and clickable links on the printed contents page, mapping printed page numbers to actual PDF pages. Use for textbooks, manuals, or any PDF with a table of contents and no existing navigation.
---

# Make PDFs Navigable

Adds two forms of internal navigation to a PDF that has a printed table of contents:

1. **Sidebar bookmarks** (PDF outline), nested under unit/theme headers where present.
2. **Clickable GoTo links** over each entry on the contents page.

## Requirements

- `pymupdf`: `uv run --with pymupdf python make_navigable.py ...`
- `pdftotext` (poppler-utils) for the footer / printed-page scan
- `qpdf` for the post-write integrity check
- `tesseract` plus the book's language data (`hin`, `eng`) only for books whose text layer
  is corrupt. Without it the script still runs and uses the text layer as-is.

## Usage

```bash
uv run --with pymupdf python make_navigable.py <input.pdf> [output.pdf] [--tessdata DIR]
```

Omit the output path to replace the file atomically. `--tessdata` names a directory of
`*.traineddata` files; `tessdata_best` models give noticeably better Devanagari.

## How it works

1. **Find the contents page** in the first 35 pages: leading lines matching
   `Contents` / `विषय-क्रम` / `चवषय-क्रम`; failing that, the page with the most
   right-margin page numbers spaced like TOC rows (some books print no recognisable
   heading, or put it on the second half of a spread).
2. **Read rows with PyMuPDF rawdict**, not `pdftotext -bbox` and not "text lines":
   `pdftotext` reorders some span clusters and splits titles mid-word, and Devanagari PDFs
   draw glyphs twice at one origin. Rawdict char origins let the duplicate glyph be dropped
   instead of yielding `कवितता`. Group spans into rows by `y0` (3.5 pt).
3. **Split title, page number, author.** The page number is the right-most token past ~58 %
   of the page width. The author column starts after a wide x-gap (> 22 pt), or in Indic
   books after an italic run that begins past 45 % of the width following a roman title.
   Leading `1.` / `10.` numbering is removed for the bookmark.
4. **Handle layout quirks.**
   - `Chapter N` on its own line above a title becomes a prefix (`Chapter 7: The Gupta
     Era…`) rather than a meaningless bookmark of its own.
   - Wrapped titles are joined while the next row is within 20 pt and starts in the same
     column.
   - `Unit` / `Theme` banner rows become level-1 parents.
   - A page-number-less row after a chapter (an optional "read on your own" piece) is
     resolved by searching the body for its heading.
5. **Map printed → PDF pages with the slug footer.** NCERT PDFs stamp
   `<name>.indd <printed page>` at the bottom of every body page. `pdftotext -bbox` over the
   whole file gives a printed→PDF map, first occurrence winning, unnumbered pages skipped.
   A single offset is wrong: chapter answer keys are unnumbered, so printed 24 can sit ~15
   pages after printed 23. Roman front matter is mapped by scanning the first and last text
   line of each front page for `i`…`xviii` and interpolating across pages without a numeral.
6. **Repair corrupt Devanagari titles with OCR.** When the contents page is mostly
   Devanagari, each title box is rendered at 500 dpi and read by tesseract with both
   `--psm 7` and `--psm 8`, keeping the higher mean word confidence. OCR output is accepted
   only if it contains Devanagari, no Latin junk, and is not much shorter than the text-layer
   string; a short substitution table fixes known slips (`उददबोधन`, `लिखेँ`, `ब्रेले भारती`).
   This step is required because NCERT's Kokila subsets map glyph clusters to wrong
   codepoints (`कविता` → `काधवता`, some to `<FFFD>`) and carry no `cmap` to recover from.
7. **Write** with `doc.set_toc(...)` and `page.insert_link({kind: LINK_GOTO, ...})`, save to
   `*.tmp`, run `qpdf --check`, then `os.replace`.

## Verification

- `qpdf --check` passes.
- Bookmark count ≈ number of link annotations on the contents page.
- Each bookmark's target page begins with the expected heading. A cheap automated proxy is
  comparing the bookmark title against the first lines of the target page.

## Pitfalls

- **Never** use one global `printed → pdf` offset. Unnumbered answer sections break it, and
  that is what puts Maths chapter bookmarks a dozen pages early.
- **Do not** parse the contents page from `pdftotext` text or `-bbox` word order for these
  books: span order and double-drawn glyphs both corrupt the titles.
- Do not reuse page references across readers when writing links; PyMuPDF's `insert_link`
  avoids dangling `/D` targets.
- Hindi body text in NCERT PDFs stays broken after navigation is added: duplicated matras,
  lost halants. Bookmarks and links are correct; in-page copy-paste and search are not.
  Fixing that needs an invisible-text overlay pass, which this skill does not perform.
- Write to a temp file and `os.replace` so a failed run leaves the original intact.
