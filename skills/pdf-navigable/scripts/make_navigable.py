#!/usr/bin/env python3
"""Add sidebar bookmarks + clickable contents-page links to a PDF.

Usage:
  make_navigable.py <input.pdf> [output.pdf] [--tessdata DIR] [--no-check]
  make_navigable.py <dir|glob> [...] [--recursive] [--tessdata DIR]

A directory or shell-style glob expands to every PDF under it; each file is replaced
in place (atomically) unless an explicit output path is given for a single file.
Needs: pymupdf, pdftotext (poppler); tesseract + language data only for Indic books.
"""
import difflib, os, re, shutil, subprocess, sys, tempfile
import pymupdf

TOC_HEAD = re.compile(r"^(contents|content|चवषय|विषय|वि.?षय|अनुक्रम|.{0,3}षय-क्रम)", re.I)
TOC_HINT = re.compile(r"(विषय|षय-क्रम|contents|content)", re.I)
NOISE = re.compile(r"(Reprint\s*20\d\d-\d\d|indd|\d{2}-\w{3}-\d{2})", re.I)
LABEL_RE = re.compile(r"^(chapter|unit|theme|part)\b", re.I)
ROMAN = re.compile(r"^[ivxlcdm]+$", re.I)
NUM = re.compile(r"^\d{1,3}$")
DEV = re.compile(r"[\u0900-\u097f]")
CTRL = re.compile(r"[\x00-\x1f]")


# ---------- page-number slug map (printed page -> pdf page via footer) ----------
PAGE_RE = re.compile(rb'<page width="([\d.]+)" height="([\d.]+)">(.*?)</page>', re.S)
WORD_RE = re.compile(rb'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">([^<]*)</word>')


def slug_map(pdf, toc_page):
    """Map printed page numbers to 1-based pdf pages using the '<name>.indd <n>' footer."""
    raw = subprocess.run(["pdftotext", "-bbox", pdf, "-"], capture_output=True).stdout
    out = {}
    for i, (w, h, body) in enumerate(PAGE_RE.findall(raw), 1):
        if i <= toc_page:
            continue
        H = float(h)
        words = []
        for x0, y0, x1, ymax, t in WORD_RE.findall(body):
            y0 = float(y0); ymax = float(ymax)
            if y0 > 0.90 * H and ymax - y0 < 16:
                words.append((float(x0), y0, t.decode("utf-8", "replace")))
        words.sort(key=lambda z: (round(z[1]), z[0]))
        for j, wd in enumerate(words):
            if "indd" in wd[2].lower():
                if "cover" in wd[2].lower():
                    break
                for u in words[j + 1:]:
                    if NUM.match(u[2]):
                        v = int(u[2])
                        if v not in out:
                            out[v] = i
                        break
                break
    return out


def nearest(map_, printed):
    if printed in map_:
        return map_[printed]
    below = [k for k in map_ if k < printed]
    above = [k for k in map_ if k > printed]
    if below:
        k = max(below)
        return min(map_[k] + (printed - k), max(map_.values()))
    if above:
        k = min(above)
        return max(1, map_[k] - (k - printed))
    return None


def roman_page_map(doc, limit):
    """Map roman-numeral printed page -> pdf page by scanning page text lines."""
    vmap = {"i":1,"v":5,"x":10,"l":50,"c":100,"d":500,"m":1000}
    def rv(s):
        total, prev = 0, 0
        for ch in reversed(s.lower()):
            n = vmap[ch]
            total += -n if n < prev else n
            prev = max(prev, n)
        return total
    out = {}
    for pg in range(1, min(limit, doc.page_count) + 1):
        lines = [l.strip() for l in doc[pg - 1].get_text("text").splitlines() if l.strip()]
        for cand in (lines[:1] + lines[-1:]):
            if re.fullmatch(r"[ivxlcdm]{1,6}", cand, re.I) and len(cand) <= 6:
                out.setdefault(rv(cand), pg)
                break
    return out


# ---------- TOC text extraction ----------
def find_toc_page(doc, npages):
    hits = []
    for i in range(1, min(35, npages) + 1):
        lines = [l.strip() for l in doc[i - 1].get_text("text").splitlines() if l.strip()]
        for l in lines[:40]:
            if len(l) < 40 and TOC_HEAD.match(l) and TOC_HINT.search(l):
                hits.append(i)
                break
    if hits:
        return hits[-1]
    # fallback: a page whose right margin holds many page numbers on distinct lines
    best, best_n = None, 0
    for i in range(1, min(35, npages) + 1):
        page = doc[i - 1]
        W = page.rect.width
        H = page.rect.height
        ys = sorted({round(w[1]) for w in page.get_text("words")
                     if w[0] > 0.62 * W and w[3] < 0.92 * H
                     and (NUM.match(w[4]) or ROMAN.match(w[4])) and len(w[4]) <= 5})
        # keep only rows spaced like TOC lines (>= 8pt apart)
        rows = []
        for y in ys:
            if not rows or y - rows[-1] >= 8:
                rows.append(y)
        if len(rows) >= 6 and len(rows) > best_n:
            best, best_n = i, len(rows)
    return best


def _dedupe_chars(line):
    out = []
    for s in line["spans"]:
        for c in s["chars"]:
            ch = c["c"]
            if ch in ("\u200d", "\u200c", "\ufffd"):
                continue
            if out and out[-1][0] == ch and abs(out[-1][1] - c["origin"][0]) < 0.7 \
                    and abs(out[-1][2] - c["origin"][1]) < 0.7:
                continue
            out.append((ch, c["origin"][0], c["origin"][1]))
    txt = "".join(x[0] for x in out)
    return re.sub(r"\s+", " ", CTRL.sub(" ", txt)).strip()


def toc_rows(doc, tp, page_width):
    page = doc[tp - 1]
    raw = page.get_text("rawdict")
    segs = []
    for blk in raw["blocks"]:
        for ln in blk.get("lines", []):
            for s in ln["spans"]:
                txt = "".join(c["c"] for c in s["chars"])
                txt = txt.replace("\u200d", "").replace("\u200c", "")
                txt = re.sub(r"[\x00-\x1f]", " ", txt)
                txt = re.sub(r"\s+", " ", txt).strip()
                if not txt:
                    continue
                b = s["bbox"]
                segs.append({
                    "text": txt, "x0": b[0], "x1": b[2], "y0": b[1], "y1": b[3],
                    "bold": "Bold" in s["font"],
                    "italic": "Italic" in s["font"],
                    "size": s["size"],
                    "color": s["color"],
                })
    segs.sort(key=lambda l: (l["y0"], l["x0"]))
    rows = []
    for l in segs:
        if rows and abs(l["y0"] - rows[-1]["y"]) <= 3.5:
            rows[-1]["segs"].append(l)
            rows[-1]["y"] = (rows[-1]["y"] * (len(rows[-1]["segs"]) - 1) + l["y0"]) / len(rows[-1]["segs"])
        else:
            rows.append({"y": l["y0"], "segs": [l]})
    for r in rows:
        r["segs"].sort(key=lambda s: s["x0"])
        u = []
        for s in r["segs"]:
            if u and s["text"] == u[-1]["text"] and abs(s["x0"] - u[-1]["x0"]) < 2:
                continue
            u.append(s)
        r["segs"] = u
        r["y0"] = min(s["y0"] for s in r["segs"]); r["y1"] = max(s["y1"] for s in r["segs"])
        r["x0"] = min(s["x0"] for s in r["segs"])
        r["bold"] = all(s["bold"] for s in r["segs"])
    return rows


# ---------- OCR ----------
def have_tessdata(lang, td):
    if shutil.which("tesseract") is None:
        return False
    args = ["tesseract", "--list-langs"]
    if td:
        args += ["--tessdata-dir", td]
    r = subprocess.run(args, capture_output=True, text=True)
    return lang in r.stdout.split()


HINDI_FIX = [
    ("उददबोधन", "उद्बोधन"), ("विश्वेश्वैया", "विश्वेश्वरैया"),
    ("लिखेँ", "लिखूँ"), ("विजयकरे", "विजय करे"),
    ("ब्रेले भारती", "ब्रेल भारती"), ("ब्ेल भारती", "ब्रेल भारती"),
    ("ब्रेल भारती\u0027", "ब्रेल भारती"),
]


def clean_title(s):
    s = s.replace("\u200d", "").replace("\u200c", "")
    s = re.sub(r"\s+", " ", s).strip().strip("|[] ,;")
    s = re.sub(r"^[^\w\u0900-\u097f‘'\"(]+", "", s)
    s = re.sub(r"\](?=\s|$|[\u0900-\u097f(])", "", s)
    s = re.sub(r"[.:;]+$", "", s).strip()
    for a, b in HINDI_FIX:
        s = s.replace(a, b)
    if s.startswith("'") or s.startswith("\u2018"):
        s = "\u2018" + s[1:].lstrip()
    if s.endswith("'") or s.endswith("\u2019"):
        s = s[:-1].rstrip() + "\u2019"
    return s


def ocr_bbox(doc, tp, bbox, lang, td, dpi=500):
    page = doc[tp - 1]
    x0, y0, x1, y1 = bbox
    pix = page.get_pixmap(dpi=dpi, clip=pymupdf.Rect(x0 - 2, y0 - 2, x1 + 3, y1 + 2), colorspace=pymupdf.csGRAY)
    fd, fn = tempfile.mkstemp(suffix=".png"); os.close(fd)
    pix.save(fn)
    best, best_c = "", -1.0
    for psm in ("7", "8"):
        args = ["tesseract", fn, "-", "-l", lang, "--psm", psm, "tsv"]
        if td:
            args += ["--tessdata-dir", td]
        r = subprocess.run(args, capture_output=True, text=True)
        words, vals = [], []
        for line in r.stdout.splitlines()[1:]:
            parts = line.split("\t")
            if len(parts) >= 12 and parts[11].strip():
                try:
                    c = float(parts[10])
                except ValueError:
                    continue
                if c >= 0:
                    vals.append(c); words.append(parts[11])
        if not words:
            continue
        conf = sum(vals) / len(vals)
        if conf > best_c:
            best, best_c = " ".join(words), conf
    os.unlink(fn)
    return clean_title(best)

def looks_bad(s):
    if "\ufffd" in s or "  " in s:
        return True
    if re.search(r"[A-Za-z]", s):
        return True
    if re.search(r"([\u0900-\u097f])\1", s):
        return True
    if re.search(r"\u094d[\u0900-\u097f]\u094d", s):
        return True
    return False


# ---------- body search ----------
def norm(s):
    return re.sub(r"[^0-9a-z\u0900-\u097f]+", "", s.lower())


def search_pages(doc, needles, a, b):
    for n in needles:
        if len(n) < 4:
            continue
        for pg in range(a, b + 1):
            try:
                if doc[pg - 1].search_for(n, quads=False):
                    return pg
            except Exception:
                pass
    return None


def top_heading(doc, pg):
    page = doc[pg - 1]
    H = page.rect.height
    best = None
    for blk in page.get_text("rawdict")["blocks"]:
        for ln in blk.get("lines", []):
            spans = [s for s in ln["spans"] if any(c["c"].strip() for c in s["chars"])]
            if not spans:
                continue
            sz = max(s["size"] for s in spans)
            b = ln["bbox"]
            if b[1] < 0.45 * H and sz >= 15 and (best is None or sz > best[0]):
                best = (sz, b)
    return best[1] if best else None


def ratio(a, b):
    import difflib
    return difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()


def ocr_heading_match(doc, title, a, b, lang, td):
    """Best page in [a,b] whose top heading OCR-matches title."""
    best, bp = 0.0, None
    for pg in range(max(1, a), min(b, doc.page_count) + 1):
        bb = top_heading(doc, pg)
        if not bb:
            continue
        got = ocr_bbox(doc, pg, bb, lang, td, dpi=400)
        r = ratio(title, got)
        if r > best:
            best, bp = r, pg
    return bp if best >= 0.55 else None


# ---------- self-check ----------
DEV_KEEP = "\u0915-\u0939\u0958-\u095f"


def skeleton(s):
    """Consonant/letter skeleton: robust to the corrupt matras in NCERT Devanagari."""
    return re.sub(rf"[^{DEV_KEEP}0-9A-Za-z]+", "", s.lower())


def _coverage(needle, hay):
    """Longest common substring length as a fraction of needle length."""
    if not needle or not hay:
        return 0.0
    if needle in hay:
        return 1.0
    m = difflib.SequenceMatcher(None, needle, hay, autojunk=False)
    block = m.find_longest_match(0, len(needle), 0, len(hay))
    return block.size / len(needle)


def self_check(doc, toc, tp):
    """Compare every bookmark title with its target page (title may sit below intro text)."""
    rows = []
    for _lvl, title, pg in toc:
        if not (1 <= pg <= doc.page_count):
            rows.append((title, pg, "BAD", 0.0))
            continue
        page = doc[pg - 1]
        lines = [l.strip() for l in page.get_text("text").splitlines() if l.strip()]
        head = " ".join(lines[:15])
        sk = skeleton(title)
        hd = skeleton(head)
        score = _coverage(sk, hd)
        if score < 0.7:
            # fall back to a full-page substring probe (titles on inside cover pages)
            full = skeleton(" ".join(lines))
            score = max(score, _coverage(sk, full))
        if pg == tp:
            status = "TOC"
        elif score >= 0.75:
            status = "OK"
        elif score >= 0.5:
            status = "WEAK"
        else:
            status = "CHECK"
        rows.append((title, pg, status, score))
    return rows


def tess_hint(lang):
    if shutil.which("tesseract") is None:
        return "tesseract not installed: bookmark titles come from the corrupt text layer"
    return (f"tesseract has no '{lang}' data: titles come from the corrupt text layer. "
            f"Install it (e.g. `sudo pacman -S tesseract-data-{lang}`) or pass "
            f"`--tessdata <dir>` with {lang}.traineddata")


# ---------- one file ----------
def process_one(src, dst, td, check=True):
    """Returns dict(ok, toc, bookmarks, links, checks, warnings)."""
    res = {"ok": False, "toc": None, "bookmarks": 0, "links": 0, "checks": [], "warnings": []}
    doc = pymupdf.open(src)
    npages = doc.page_count
    tp = find_toc_page(doc, npages)
    if not tp:
        doc.close()
        res["warnings"].append("no contents page found in the first 35 pages")
        return res
    W = doc[tp - 1].rect.width
    rows = toc_rows(doc, tp, W)
    res["toc"] = tp

    hindi = sum(len(DEV.findall(r["segs"][0]["text"])) for r in rows) > 40
    lang = "hin" if hindi else "eng"
    if hindi and not have_tessdata("hin", td or "/usr/share/tessdata"):
        td = None
        res["warnings"].append(tess_hint("hin"))

    # ---------------- build entries ----------------
    entries = []

    def segs_title(segs):
        """Title column: drop leading number token and trailing author column."""
        segs = [s for s in segs if not re.fullmatch(r"(Mandatory|Select one|Compulsory|Optional)", s["text"], re.I)]
        if segs and re.fullmatch(r"\d+[.)]?", segs[0]["text"]):
            segs = segs[1:]
        if not segs:
            return None, None
        keep = [segs[0]]
        for s in segs[1:]:
            gap = s["x0"] - keep[-1]["x1"]
            if gap > 30 and s["x0"] > 0.42 * W:
                break
            if gap > 22:
                break
            if hindi and s.get("italic") and not keep[-1].get("italic") and gap > 3 \
                    and s["x0"] > 0.45 * W:
                break
            keep.append(s)
        x0 = min(s["x0"] for s in keep); x1 = max(s["x1"] for s in keep)
        y0 = min(s["y0"] for s in keep); y1 = max(s["y1"] for s in keep)
        return " ".join(s["text"] for s in keep), (x0, y0, x1, y1)

    def pn_of(segs):
        if segs and re.fullmatch(r"\d{1,3}|[ivxlcdm]+", segs[-1]["text"]) and segs[-1]["x1"] > 0.58 * W:
            return segs[-1]["text"], segs[:-1]
        return None, segs

    i = 0
    label = None
    while i < len(rows):
        r = rows[i]
        segs = r["segs"]
        if not segs:
            i += 1
            continue
        pn, rest = pn_of(segs)
        title, rect = segs_title(rest) if rest else (None, None)
        if title is None and pn is None:
            i += 1
            continue
        if title and (NOISE.search(title)
                      or re.fullmatch(r"(contents|content|विषय-क्रम|चवषय-क्रम|वि.?षय-क्रम)", title, re.I)
                      or (title.strip() in ("विषय-क्रम", "चवषय-क्रम") and len(segs) == 1)):
            i += 1
            continue
        H = doc[tp - 1].rect.height
        if title and len(segs) == 1 and re.fullmatch(r"\d{1,3}|[ivxlcdm]{1,5}", title, re.I) and r["y"] > 0.80 * H:
            i += 1
            continue
        if title and len(segs) == 1 and re.fullmatch(r"[IVXLC]{1,4}", title) and label is None and r["y"] < 0.80 * H:
            prev = entries[-1] if entries else None
            if prev and prev.get("kind") == "unit":
                i += 1
                continue
        if title and re.fullmatch(r"(unit|theme|part)", title, re.I):
            label = title
            i += 1
            continue
        if title and re.fullmatch(r"[ivxlcdm]{1,4}", title, re.I) and pn is None and label:
            if i + 1 < len(rows):
                nseg = rows[i + 1]["segs"]
                npn, nrest = pn_of(nseg)
                ntitle, nrect = segs_title(nrest) if nrest else (None, None)
                if ntitle:
                    entries.append({"title": f"{label} {title}: {ntitle}".strip(), "printed": npn,
                                    "rect": nrect, "y0": rows[i + 1]["y"], "y1": rows[i + 1]["y1"],
                                    "kind": "unit"})
                    label = None
                    i += 2
                    continue
            i += 1
            continue
        if title and LABEL_RE.match(title) and pn is None and re.fullmatch(r"(chapter|unit|theme|part)\s*[\dIVXLC]+:?", title, re.I):
            label = title
            i += 1
            continue
        if title is None:
            i += 1
            continue
        last_y = r["y"]
        while pn is None and i + 1 < len(rows):
            nr = rows[i + 1]
            npn, nrest = pn_of(nr["segs"])
            ntitle, nrect = segs_title(nrest) if nrest else (None, None)
            dy = nr["y"] - last_y
            same_x = (nrect is not None and rect is not None and abs(nrect[0] - rect[0]) < 30)
            if ntitle and dy < 18 and same_x and not LABEL_RE.match(ntitle):
                title = title + " " + ntitle
                rect = (min(rect[0], nrect[0]), min(rect[1], nrect[1]),
                        max(rect[2], nrect[2]), max(rect[3], nrect[3]))
                pn = npn
                last_y = nr["y"]
                i += 1
                continue
            break
        if r["bold"] and pn is None and title and re.match(r"^(theme|unit)\b", title, re.I):
            kind = "theme" if title.lower().startswith("theme") else "unit"
        elif pn is not None and ROMAN.match(pn):
            kind = "front"
        else:
            kind = "chapter"
        if label and kind == "chapter" and LABEL_RE.match(label, 0) and not LABEL_RE.match(title):
            title = f"{label.rstrip(':')}: {title}"
            label = None
        entries.append({"title": title, "printed": pn, "rect": rect,
                        "y0": r["y"], "y1": r["y1"], "kind": kind})
        i += 1

    # ---------------- resolve targets ----------------
    smap = slug_map(src, tp)
    body_lo = tp + 1
    pending_fix = []
    for e in entries:
        e["page"] = None
        if e["printed"] and NUM.match(e["printed"]):
            e["page"] = nearest(smap, int(e["printed"]))
            if e["page"] is None:
                pending_fix.append(e)
        else:
            pending_fix.append(e)

    rmap = roman_page_map(doc, min(npages, tp + 6))

    def roman_val(s):
        v = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
        s = s.lower()
        total, prev = 0, 0
        for ch in reversed(s):
            n = v[ch]
            total += -n if n < prev else n
            prev = max(prev, n)
        return total

    def roman_target(rv):
        if rv in rmap:
            return rmap[rv]
        below = [k for k in rmap if k < rv]
        above = [k for k in rmap if k > rv]
        if below and above:
            lo_k, hi_k = max(below), min(above)
            if hi_k - lo_k <= 3:
                step = (rmap[hi_k] - rmap[lo_k]) / (hi_k - lo_k)
                return int(round(rmap[lo_k] + step * (rv - lo_k)))
        if below:
            return rmap[max(below)] + (rv - max(below))
        if above:
            return max(1, rmap[min(above)] - (min(above) - rv))
        return None

    for e in pending_fix:
        if e["page"] is not None:
            continue
        if e["printed"] and ROMAN.match(e["printed"]):
            rv = roman_val(e["printed"])
            tgt = roman_target(rv)
            if tgt:
                e["page"] = tgt
            else:
                hi = min(npages, tp + 4)
                found = search_pages(doc, [e["title"]], 1, hi)
                e["page"] = found or max(1, min(rv, tp - 1))
            continue
        base = e["title"]
        if hindi:
            nxt = [x for x in entries if x["page"] and x["y0"] > e["y0"]]
            prv = [x for x in entries if x["page"] and x["y0"] < e["y0"]]
            lo = (max(prv, key=lambda x: x["y0"])["page"] + 1) if prv else body_lo
            hi = (min(nxt, key=lambda x: x["y0"])["page"] - 1) if nxt else npages
            if lo <= hi:
                key = re.sub(r"\((?:पढ़ने|पढने|पढ़ें)[^)]*\)", "", base).strip() or base
                best, pick = 0.0, None
                for p in range(lo, min(hi, lo + 60) + 1):
                    bb = top_heading(doc, p)
                    if not bb or (bb[3] - bb[1]) < 18:
                        continue
                    rr = ratio(key, ocr_bbox(doc, p, bb, lang, td, dpi=400))
                    if rr > best:
                        best, pick = rr, p
                if pick is None or best < 0.5:
                    for p in range(lo, min(hi, lo + 60) + 1):
                        lines = [l.strip() for l in doc[p - 1].get_text("text").splitlines() if l.strip()]
                        if not lines:
                            continue
                        rr = ratio(key, " ".join(lines[:3]))
                        if rr > best:
                            best, pick = rr, p
                e["page"] = pick if best >= 0.4 else max(1, lo)
            else:
                e["page"] = max(1, lo)
        else:
            needles = [base]
            m = re.match(r"^(unit|theme|part)\s*[\dIVXLC]+[:.]?\s*(.*)$", base, re.I)
            if m and m.group(2):
                needles.insert(0, m.group(2))
            found = search_pages(doc, needles, body_lo, npages)
            if not found and len(entries) > 1:
                idx = entries.index(e)
                found = entries[idx + 1]["page"] if idx + 1 < len(entries) else None
            e["page"] = found or max(1, tp + 1)

    # ---------------- OCR clean Indic titles ----------------
    if hindi and have_tessdata(lang, td):
        for e in entries:
            if not DEV.search(e["title"]) or not e.get("rect"):
                continue
            raw = ocr_bbox(doc, tp, e["rect"], lang, td)
            if raw and DEV.search(raw) and not re.search(r"[A-Za-z\ufffd]", raw) \
                    and len(norm(raw)) >= max(2, 0.45 * len(norm(e["title"]))):
                e["title"] = raw

    # ---------------- titles ----------------
    for idx, e in enumerate(entries):
        if e["kind"] in ("unit", "theme") and e["page"] is None:
            for nxt in entries[idx + 1:]:
                if nxt["page"] is not None:
                    e["page"] = nxt["page"]
                    break
        t = re.sub(r"^\d{1,2}[.)]\s*", "", e["title"]).strip()
        t = clean_title(t)
        if t:
            e["title"] = t

    merged_entries = []
    for e in entries:
        if merged_entries:
            pv = merged_entries[-1]
            same_col = abs(e["rect"][0] - pv["rect"][0]) < 90 if e.get("rect") and pv.get("rect") else False
            if e["printed"] is None and same_col and (e["y0"] - pv["y0"]) < 20 \
                    and e["kind"] in ("front", "chapter") and pv["kind"] in ("front", "chapter"):
                pv["title"] = pv["title"] + " " + e["title"]
                pv["y1"] = e["y1"]
                continue
        merged_entries.append(e)
    entries = merged_entries

    dedup = []
    for e in entries:
        if dedup and e["page"] == dedup[-1]["page"]:
            a, b = norm(dedup[-1]["title"]), norm(e["title"])
            if a and b and (a in b or b in a):
                if len(b) > len(a):
                    dedup[-1]["title"] = e["title"]
                continue
        dedup.append(e)
    entries = dedup

    has_units = any(e["kind"] in ("unit", "theme") for e in entries)
    toc = []
    for e in entries:
        t = e["title"].strip()
        if not t or e["page"] is None:
            continue
        lvl = 2 if (has_units and e["kind"] == "chapter") else 1
        toc.append([lvl, t, int(e["page"])])
    if not toc:
        doc.close()
        res["warnings"].append("no TOC entries could be parsed")
        return res

    if check:
        res["checks"] = self_check(doc, toc, tp)

    doc.set_toc(toc)

    nlinks = 0
    for e in entries:
        if not e.get("rect") or e["page"] is None:
            continue
        x0, y0, x1, y1 = e["rect"]
        try:
            doc[tp - 1].insert_link({
                "kind": pymupdf.LINK_GOTO,
                "from": pymupdf.Rect(x0 - 2, y0 - 2, x1 + 4, y1 + 2),
                "page": int(e["page"]) - 1, "to": pymupdf.Point(0, 0), "zoom": 0,
            })
            nlinks += 1
        except Exception:
            pass

    tmp = dst + ".tmp"
    doc.save(tmp, garbage=4, deflate=True)
    doc.close()
    chk = subprocess.run(["qpdf", "--check", tmp], capture_output=True, text=True)
    if chk.returncode != 0:
        os.remove(tmp)
        res["warnings"].append("qpdf check failed, original left untouched")
        return res
    os.replace(tmp, dst)
    res.update(ok=True, bookmarks=len(toc), links=nlinks)
    return res


# ---------- inputs ----------
def expand_inputs(args, recursive):
    import glob as _glob
    out = []
    for a in args:
        if os.path.isdir(a):
            walker = os.walk(a) if recursive else [(a, [], [f for f in os.listdir(a)])]
            for root, _dirs, files in walker:
                for f in sorted(files):
                    if f.lower().endswith(".pdf"):
                        out.append(os.path.join(root, f))
        elif any(ch in a for ch in "*?["):
            out.extend(sorted(_glob.glob(a, recursive=recursive)))
        else:
            out.append(a)
    seen, uniq = set(), []
    for p in out:
        rp = os.path.abspath(p)
        if rp not in seen:
            seen.add(rp)
            uniq.append(rp)
    return uniq


def main():
    argv = sys.argv[1:]
    td = None
    check = True
    recursive = False
    pos = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--tessdata" and i + 1 < len(argv):
            td = argv[i + 1]
            i += 2
            continue
        if a == "--no-check":
            check = False
        elif a in ("--recursive", "-r"):
            recursive = True
        elif a in ("--help", "-h"):
            print(__doc__.strip())
            return 0
        else:
            pos.append(a)
        i += 1
    if not pos:
        print(__doc__.strip(), file=sys.stderr)
        return 2

    targets = expand_inputs(pos, recursive)
    if not targets:
        print("no PDFs matched", file=sys.stderr)
        return 2
    # an explicit second positional is only meaningful for one input file
    explicit_out = None
    if len(targets) == 2 and os.path.isfile(targets[1]) is False and not targets[1].lower().endswith(".pdf"):
        explicit_out = targets.pop(1)

    fails = 0
    total_bm = total_links = 0
    for src in targets:
        dst = explicit_out if (explicit_out and len(targets) == 1) else src
        r = process_one(src, dst, td, check)
        name = os.path.basename(src)
        if r["ok"]:
            total_bm += r["bookmarks"]
            total_links += r["links"]
            verdicts = [c[2] for c in r["checks"]]
            ok_n = sum(1 for v in verdicts if v == "OK")
            extra = f" | check {ok_n}/{len(verdicts)}" if verdicts else ""
            print(f"OK   {name[:58]:58} toc p{r['toc']} | {r['bookmarks']} bookmarks, {r['links']} links{extra}")
            for title, pg, status, score in r["checks"]:
                if status not in ("OK",):
                    print(f"       {status:5} p{pg:<4} {score:.2f}  {title[:64]}")
        else:
            fails += 1
            print(f"FAIL {name[:58]:58} " + "; ".join(r["warnings"]))
        for w in r["warnings"]:
            if r["ok"]:
                print(f"       note: {w}")

    if len(targets) > 1:
        print(f"--- {len(targets) - fails}/{len(targets)} ok, {total_bm} bookmarks, {total_links} links")
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
