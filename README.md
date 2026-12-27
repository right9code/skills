# skills

My personal Claude skills. Each skill is one folder under `skills/<name>/` with a
`SKILL.md`; helper scripts live beside it in `scripts/`.

## Install / uninstall

```bash
./skillctl list                # what this repo has
./skillctl install <name>      # symlink into ~/.claude/skills/<name>
./skillctl install all
./skillctl uninstall <name>    # remove the symlink (repo copy untouched)
./skillctl status              # installed / missing per skill
```

`skillctl` links the skill folder, so edits in the repo are live immediately and
uninstalling never deletes anything from the repo. Set `SKILLS_DIR` to target a
different skills directory.

## Skills

| Name | What it does |
|---|---|
| `pdf-navigable` | Adds sidebar bookmarks and clickable contents-page links to a PDF, mapping printed page numbers to actual PDF pages (footer slug map, Devanagari OCR fallback). |

### pdf-navigable requirements

`uv run --with pymupdf python skills/pdf-navigable/scripts/make_navigable.py <file.pdf>`
needs `pdftotext`, `qpdf`, and for Hindi books `tesseract` with `hin` data (e.g.
`sudo pacman -S tesseract-data-hin`).
