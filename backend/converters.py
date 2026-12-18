"""Tool registry and every conversion function.

Each converter: fn(inputs: list[Path], out: Path, opts: dict) -> Path | list[Path]
`out` is an empty directory for results; a list with >1 file gets zipped by app.py.
"""
import io
import json
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFont, ImageOps


class UserError(Exception):
    """Problem with the user's input: shown to them verbatim."""


TOOLS = {}

PDF = [".pdf"]
WORD = [".docx", ".doc", ".odt", ".rtf"]
EXCEL = [".xlsx", ".xls", ".ods"]
PPT = [".pptx", ".ppt", ".odp"]
IMG = [".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tiff", ".tif"]
AUDIO = [".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac", ".webm", ".opus"]
VIDEO = [".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"]


def tool(id, name, cat, icon, accepts, to, desc, multiple=False, options=()):
    def deco(fn):
        TOOLS[id] = dict(id=id, name=name, cat=cat, icon=icon, accepts=accepts, to=to,
                         desc=desc, multiple=multiple, options=list(options), fn=fn)
        return fn
    return deco


def opt(name, label, type="text", default="", choices=None, **extra):
    o = dict(name=name, label=label, type=type, default=default, **extra)
    if choices:
        o["choices"] = choices
    return o


# ---------------------------------------------------------------- helpers

def run(cmd, timeout=300):
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise UserError("Conversion timed out: the file may be too large or complex")
    if r.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {r.stderr.decode(errors='ignore')[-800:]}")
    return r


def soffice(src, out, fmt):
    """LibreOffice headless convert. Per-call profile so parallel jobs don't collide."""
    out.mkdir(parents=True, exist_ok=True)
    before = set(out.iterdir())
    with tempfile.TemporaryDirectory() as prof:
        run(["soffice", f"-env:UserInstallation=file://{prof}", "--headless", "--norestore",
             "--convert-to", fmt, "--outdir", str(out), str(src)], timeout=240)
    made = sorted(set(out.iterdir()) - before)
    if not made:
        raise UserError("LibreOffice could not read this file (corrupt or password protected?)")
    return made


def tmpdir(out):
    d = out.parent / (out.name + "_work")
    d.mkdir(parents=True, exist_ok=True)
    return d


def ensure(src, ext, out):
    """Return src as `ext` (e.g. '.docx'), converting through LibreOffice if needed."""
    if src.suffix.lower() == ext:
        return src
    made = soffice(src, tmpdir(out), ext[1:])
    return next(p for p in made if p.suffix.lower() == ext)


def to_pdf(src, out):
    if src.suffix.lower() == ".pdf":
        return src
    fmt = "pdf:writer_web_pdf_Export" if src.suffix.lower() in (".html", ".htm") else "pdf"
    return next(p for p in soffice(src, tmpdir(out), fmt) if p.suffix == ".pdf")


def open_pdf(p):
    try:
        doc = fitz.open(p)
    except Exception:
        raise UserError(f"{p.name} is not a valid PDF")
    if doc.needs_pass:
        raise UserError(f"{p.name} is password protected: use Unlock PDF first")
    return doc


def render(pdf, out, fmt="jpg", dpi=150, stem=None):
    doc = open_pdf(pdf)
    stem = stem or pdf.stem
    paths = []
    for i, page in enumerate(doc, 1):
        p = out / (f"{stem}.{fmt}" if len(doc) == 1 else f"{stem}-{i:03d}.{fmt}")
        page.get_pixmap(dpi=dpi, alpha=False).save(p, jpg_quality=90) if fmt == "jpg" \
            else page.get_pixmap(dpi=dpi, alpha=False).save(p)
        paths.append(p)
    return paths


def parse_ranges(spec, n):
    """'1-3,5' -> [[0,1,2],[4]] (1-based, inclusive)."""
    groups = []
    for part in filter(None, (s.strip() for s in str(spec).split(","))):
        try:
            a, _, b = part.partition("-")
            a, b = int(a), int(b or a)
        except ValueError:
            raise UserError(f"Bad page range '{part}': use e.g. 1-3,5")
        if not (1 <= a <= b <= n):
            raise UserError(f"Range '{part}' is outside 1-{n}")
        groups.append(list(range(a - 1, b)))
    return groups


def html_pdf(html, dst):
    """Render simple HTML to PDF with PyMuPDF's Story engine."""
    story = fitz.Story(html=html, user_css="body{font-family:sans-serif;font-size:11pt;line-height:1.45}"
                       "pre,code{font-family:monospace;font-size:9pt}"
                       "table{border-collapse:collapse}td,th{border:1px solid #999;padding:3px}")
    writer = fitz.DocumentWriter(str(dst))
    rect = fitz.paper_rect("a4")
    more = True
    while more:
        dev = writer.begin_page(rect)
        more, _ = story.place(rect + (50, 50, -50, -50))
        story.draw(dev)
        writer.end_page()
    writer.close()
    return dst


def num(opts, key, default, lo=None, hi=None, cast=float):
    try:
        v = cast(opts.get(key) or default)
    except ValueError:
        raise UserError(f"'{key}' must be a number")
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        raise UserError(f"'{key}' must be between {lo} and {hi}")
    return v


def open_img(p):
    try:
        im = Image.open(p)
        im.load()
    except Exception:
        raise UserError(f"{p.name} is not a readable image")
    return ImageOps.exif_transpose(im)


def save_img(im, dst, quality=90):
    fmt = {"jpg": "JPEG", "jpeg": "JPEG", "tif": "TIFF"}.get(dst.suffix[1:].lower(), dst.suffix[1:].upper())
    if fmt in ("JPEG", "BMP") and im.mode not in ("RGB", "L"):
        bg = Image.new("RGB", im.size, "white")
        im = im.convert("RGBA")
        bg.paste(im, mask=im.split()[-1])
        im = bg
    kw = {"quality": quality, "optimize": True} if fmt in ("JPEG", "WEBP") else {}
    if fmt == "PNG":
        kw = {"optimize": True}
    im.save(dst, fmt, **kw)
    return dst


def font(size):
    for f in ("DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            pass
    return ImageFont.load_default(size=size)


def per_image(fn):
    """Apply fn(img, src, out, opts) -> Path to every input."""
    def wrapped(inputs, out, opts):
        return [fn(open_img(p), p, out, opts) for p in inputs]
    return wrapped


def ffmpeg(*args, timeout=900):
    return run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *map(str, args)], timeout=timeout)


# ================================================================ PDF tools

@tool("pdf-to-word", "PDF to Word", "pdf", "fa-file-word", PDF, "DOCX",
      "Turn PDFs into editable Word documents with layout preserved.")
def pdf_to_word(inputs, out, opts):
    from pdf2docx import Converter
    open_pdf(inputs[0]).close()
    dst = out / f"{inputs[0].stem}.docx"
    cv = Converter(str(inputs[0]))
    try:
        cv.convert(str(dst))
    finally:
        cv.close()
    return dst


@tool("pdf-to-excel", "PDF to Excel", "pdf", "fa-file-excel", PDF, "XLSX",
      "Extract tables from PDF pages into an Excel workbook.")
def pdf_to_excel(inputs, out, opts):
    from openpyxl import Workbook
    doc = open_pdf(inputs[0])
    wb = Workbook()
    wb.remove(wb.active)
    for pno, page in enumerate(doc, 1):
        tables = page.find_tables().tables
        for ti, t in enumerate(tables, 1):
            ws = wb.create_sheet(f"P{pno}-T{ti}")
            for row in t.extract():
                ws.append([c if c is not None else "" for c in row])
        if not tables:  # no ruled table: keep the text lines so nothing is lost
            lines = [l for l in page.get_text().splitlines() if l.strip()]
            if lines:
                ws = wb.create_sheet(f"Page {pno}")
                for l in lines:
                    ws.append([l])
    if not wb.sheetnames:
        raise UserError("No text or tables found (scanned PDF?)")
    dst = out / f"{inputs[0].stem}.xlsx"
    wb.save(dst)
    return dst


def pdf_to_pptx_file(pdf, dst):
    from pptx import Presentation
    from pptx.util import Emu
    doc = open_pdf(pdf)
    prs = Presentation()
    w, h = doc[0].rect.width, doc[0].rect.height
    prs.slide_width, prs.slide_height = Emu(int(12192000)), Emu(int(12192000 * h / w))
    with tempfile.TemporaryDirectory() as td:
        for i, page in enumerate(doc):
            img = Path(td) / f"{i}.png"
            page.get_pixmap(dpi=150, alpha=False).save(img)
            slide = prs.slides.add_slide(prs.slide_layouts[6])
            slide.shapes.add_picture(str(img), 0, 0, prs.slide_width, prs.slide_height)
            text = page.get_text().strip()
            if text:
                slide.notes_slide.notes_text_frame.text = text[:5000]
        prs.save(dst)
    return dst


@tool("pdf-to-powerpoint", "PDF to PowerPoint", "pdf", "fa-file-powerpoint", PDF, "PPTX",
      "One high-quality slide per page, text kept in speaker notes.")
def pdf_to_powerpoint(inputs, out, opts):
    return pdf_to_pptx_file(inputs[0], out / f"{inputs[0].stem}.pptx")


DPI = opt("dpi", "Resolution (DPI)", "select", "150", ["72", "150", "300"])


@tool("pdf-to-jpg", "PDF to JPG", "pdf", "fa-file-image", PDF, "JPG",
      "Every page as a crisp JPG image.", options=[DPI])
def pdf_to_jpg(inputs, out, opts):
    return render(inputs[0], out, "jpg", int(num(opts, "dpi", 150, 36, 600)))


@tool("pdf-to-png", "PDF to PNG", "pdf", "fa-image", PDF, "PNG",
      "Lossless PNG image for every page.", options=[DPI])
def pdf_to_png(inputs, out, opts):
    return render(inputs[0], out, "png", int(num(opts, "dpi", 150, 36, 600)))


@tool("pdf-to-text", "PDF to Text", "pdf", "fa-file-lines", PDF, "TXT",
      "Pull all the plain text out of a PDF.")
def pdf_to_text(inputs, out, opts):
    doc = open_pdf(inputs[0])
    dst = out / f"{inputs[0].stem}.txt"
    dst.write_text("\n\n".join(f"--- Page {i} ---\n{p.get_text()}" for i, p in enumerate(doc, 1)), "utf-8")
    return dst


@tool("merge-pdf", "Merge PDF", "pdf", "fa-object-group", PDF, "PDF",
      "Combine multiple PDFs into one, in the order you choose.", multiple=True)
def merge_pdf(inputs, out, opts):
    if len(inputs) < 2:
        raise UserError("Add at least 2 PDFs to merge")
    res = fitz.open()
    for p in inputs:
        res.insert_pdf(open_pdf(p))
    dst = out / "merged.pdf"
    res.save(dst, garbage=3, deflate=True)
    return dst


@tool("split-pdf", "Split PDF", "pdf", "fa-scissors", PDF, "PDF",
      "Split by page ranges, or every page into its own file.",
      options=[opt("ranges", "Page ranges (blank = every page)", placeholder="1-3,4-6,9")])
def split_pdf(inputs, out, opts):
    doc = open_pdf(inputs[0])
    groups = parse_ranges(opts.get("ranges", ""), len(doc)) or [[i] for i in range(len(doc))]
    paths = []
    for g in groups:
        part = fitz.open()
        part.insert_pdf(doc, from_page=g[0], to_page=g[-1])
        tag = f"{g[0] + 1}" if len(g) == 1 else f"{g[0] + 1}-{g[-1] + 1}"
        p = out / f"{inputs[0].stem}_p{tag}.pdf"
        part.save(p)
        paths.append(p)
    return paths


@tool("compress-pdf", "Compress PDF", "pdf", "fa-compress", PDF, "PDF",
      "Shrink PDF size with Ghostscript while keeping quality.",
      options=[opt("level", "Compression", "select", "ebook",
                   [["screen", "Extreme (72 dpi)"], ["ebook", "Recommended (150 dpi)"], ["printer", "Light (300 dpi)"]])])
def compress_pdf(inputs, out, opts):
    level = opts.get("level", "ebook")
    if level not in ("screen", "ebook", "printer"):
        raise UserError("Unknown compression level")
    src = inputs[0]
    open_pdf(src).close()
    dst = out / f"{src.stem}-compressed.pdf"
    run(["gs", "-sDEVICE=pdfwrite", "-dCompatibilityLevel=1.5", f"-dPDFSETTINGS=/{level}",
         "-dNOPAUSE", "-dQUIET", "-dBATCH", f"-sOutputFile={dst}", str(src)])
    if dst.stat().st_size >= src.stat().st_size:  # already optimal: never return a bigger file
        shutil.copy(src, dst)
    return dst


@tool("rotate-pdf", "Rotate PDF", "pdf", "fa-rotate-right", PDF, "PDF",
      "Rotate all pages, or selected ones.",
      options=[opt("angle", "Angle", "select", "90", [["90", "90° clockwise"], ["180", "180°"], ["270", "90° counter-clockwise"]]),
               opt("ranges", "Pages (blank = all)", placeholder="1,3-4")])
def rotate_pdf(inputs, out, opts):
    doc = open_pdf(inputs[0])
    angle = int(num(opts, "angle", 90, cast=int))
    if angle not in (90, 180, 270):
        raise UserError("Angle must be 90, 180 or 270")
    pages = [i for g in parse_ranges(opts.get("ranges", ""), len(doc)) for i in g] or range(len(doc))
    for i in pages:
        doc[i].set_rotation((doc[i].rotation + angle) % 360)
    dst = out / f"{inputs[0].stem}-rotated.pdf"
    doc.save(dst)
    return dst


@tool("watermark-pdf", "Watermark PDF", "pdf", "fa-stamp", PDF, "PDF",
      "Stamp diagonal text across every page.",
      options=[opt("text", "Watermark text", default="CONFIDENTIAL"),
               opt("opacity", "Opacity (%)", "number", "20", min=5, max=100)])
def watermark_pdf(inputs, out, opts):
    doc = open_pdf(inputs[0])
    text = (opts.get("text") or "CONFIDENTIAL")[:60]
    alpha = num(opts, "opacity", 20, 5, 100) / 100
    for page in doc:
        r = page.rect
        size = max(12, min(r.width, r.height) / max(len(text), 4) * 1.3)
        tw = fitz.get_text_length(text, "helv", size)
        c = fitz.Point(r.width / 2, r.height / 2)
        page.insert_text(c - (tw / 2, -size / 3), text, fontsize=size, fontname="helv",
                         color=(0.6, 0.1, 0.1), fill_opacity=alpha, morph=(c, fitz.Matrix(-45)), overlay=True)
    dst = out / f"{inputs[0].stem}-watermarked.pdf"
    doc.save(dst)
    return dst


@tool("protect-pdf", "Protect PDF", "pdf", "fa-lock", PDF, "PDF",
      "Encrypt a PDF with a password (AES-256).",
      options=[opt("password", "Password", "password", required=True)])
def protect_pdf(inputs, out, opts):
    pw = opts.get("password", "")
    if len(pw) < 4:
        raise UserError("Password must be at least 4 characters")
    doc = open_pdf(inputs[0])
    dst = out / f"{inputs[0].stem}-protected.pdf"
    doc.save(dst, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=pw, owner_pw=pw)
    return dst


@tool("unlock-pdf", "Unlock PDF", "pdf", "fa-unlock", PDF, "PDF",
      "Remove the password from a PDF you own.",
      options=[opt("password", "Current password", "password")])
def unlock_pdf(inputs, out, opts):
    try:
        doc = fitz.open(inputs[0])
    except Exception:
        raise UserError("Not a valid PDF")
    if doc.needs_pass and not doc.authenticate(opts.get("password", "")):
        raise UserError("Wrong password")
    dst = out / f"{inputs[0].stem}-unlocked.pdf"
    doc.save(dst, encryption=fitz.PDF_ENCRYPT_NONE)
    return dst


@tool("page-numbers-pdf", "Add Page Numbers", "pdf", "fa-list-ol", PDF, "PDF",
      "Number every page: bottom center, left or right.",
      options=[opt("position", "Position", "select", "center", [["center", "Bottom center"], ["left", "Bottom left"], ["right", "Bottom right"]]),
               opt("format", "Format", "select", "n / N", [["n / N", "1 / 10"], ["n", "1"], ["Page n of N", "Page 1 of 10"]])])
def page_numbers(inputs, out, opts):
    doc = open_pdf(inputs[0])
    n, pos, fmt = len(doc), opts.get("position", "center"), opts.get("format", "n / N")
    for i, page in enumerate(doc, 1):
        label = fmt.replace("N", str(n)).replace("n", str(i), 1) if fmt != "Page n of N" else f"Page {i} of {n}"
        r, tw = page.rect, fitz.get_text_length(label, "helv", 10)
        x = {"left": 36, "right": r.width - 36 - tw}.get(pos, (r.width - tw) / 2)
        page.insert_text((x, r.height - 24), label, fontsize=10, fontname="helv", color=(0.25, 0.25, 0.25))
    dst = out / f"{inputs[0].stem}-numbered.pdf"
    doc.save(dst)
    return dst


@tool("delete-pages-pdf", "Delete PDF Pages", "pdf", "fa-trash-can", PDF, "PDF",
      "Remove the pages you don't need.",
      options=[opt("ranges", "Pages to delete", placeholder="2,5-7", required=True)])
def delete_pages(inputs, out, opts):
    doc = open_pdf(inputs[0])
    drop = sorted({i for g in parse_ranges(opts.get("ranges", ""), len(doc)) for i in g})
    if not drop:
        raise UserError("Enter the pages to delete")
    if len(drop) == len(doc):
        raise UserError("You can't delete every page")
    doc.delete_pages(drop)
    dst = out / f"{inputs[0].stem}-edited.pdf"
    doc.save(dst, garbage=3)
    return dst


# ================================================================ To PDF

def _office_pdf(inputs, out, opts):
    return [shutil.move(to_pdf(p, out), out / f"{p.stem}.pdf") for p in inputs]


for _id, _name, _icon, _acc, _desc in [
    ("word-to-pdf", "Word to PDF", "fa-file-word", WORD, "DOC, DOCX, ODT and RTF to pixel-perfect PDF."),
    ("excel-to-pdf", "Excel to PDF", "fa-file-excel", EXCEL, "Spreadsheets to print-ready PDF."),
    ("powerpoint-to-pdf", "PowerPoint to PDF", "fa-file-powerpoint", PPT, "Slides to a shareable PDF."),
    ("rtf-to-pdf", "RTF to PDF", "fa-file-lines", [".rtf"], "Rich text documents to PDF."),
    ("txt-to-pdf", "TXT to PDF", "fa-file-lines", [".txt"], "Plain text files to PDF."),
    ("html-to-pdf", "HTML to PDF", "fa-code", [".html", ".htm"], "Web pages (HTML files) to PDF."),
    ("csv-to-pdf", "CSV to PDF", "fa-file-csv", [".csv"], "CSV data as a printable PDF table."),
]:
    tool(_id, _name, "topdf", _icon, _acc, "PDF", _desc, multiple=True)(_office_pdf)


@tool("image-to-pdf", "Images to PDF", "topdf", "fa-images", IMG, "PDF",
      "JPG, PNG, WebP and more into one PDF, one image per page.", multiple=True,
      options=[opt("pagesize", "Page size", "select", "fit", [["fit", "Fit to image"], ["a4", "A4"], ["letter", "Letter"]])])
def image_to_pdf(inputs, out, opts):
    doc = fitz.open()
    size = opts.get("pagesize", "fit")
    for p in inputs:
        im = open_img(p).convert("RGB")
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=92)
        if size in ("a4", "letter"):
            page = doc.new_page(width=fitz.paper_rect(size).width, height=fitz.paper_rect(size).height)
            page.insert_image(page.rect + (24, 24, -24, -24), stream=buf.getvalue(), keep_proportion=True)
        else:
            page = doc.new_page(width=im.width * 0.75, height=im.height * 0.75)
            page.insert_image(page.rect, stream=buf.getvalue())
    dst = out / (f"{inputs[0].stem}.pdf" if len(inputs) == 1 else "images.pdf")
    doc.save(dst, deflate=True)
    return dst


@tool("markdown-to-pdf", "Markdown to PDF", "topdf", "fa-brands fa-markdown", [".md", ".markdown"], "PDF",
      "Render Markdown (tables, code, lists) to a clean PDF.")
def markdown_to_pdf(inputs, out, opts):
    import markdown
    html = markdown.markdown(inputs[0].read_text("utf-8", errors="replace"), extensions=["tables", "fenced_code"])
    return html_pdf(html, out / f"{inputs[0].stem}.pdf")


@tool("json-to-pdf", "JSON to PDF", "topdf", "fa-file-code", [".json"], "PDF",
      "Pretty-printed JSON as a readable PDF.")
def json_to_pdf(inputs, out, opts):
    import html
    try:
        data = json.loads(inputs[0].read_text("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise UserError(f"Invalid JSON: {e}")
    return html_pdf(f"<h2>{html.escape(inputs[0].name)}</h2><pre>{html.escape(json.dumps(data, indent=2, ensure_ascii=False))}</pre>",
                    out / f"{inputs[0].stem}.pdf")


def _ebook(inputs, out, opts):
    try:
        src = fitz.open(inputs[0])
        pdf = fitz.open("pdf", src.convert_to_pdf())
    except Exception:
        raise UserError("Could not read this e-book (DRM-protected or corrupt?)")
    dst = out / f"{inputs[0].stem}.pdf"
    pdf.save(dst, garbage=3, deflate=True)
    return dst


tool("epub-to-pdf", "EPUB to PDF", "topdf", "fa-book", [".epub"], "PDF", "E-books to PDF for any device.")(_ebook)
tool("mobi-to-pdf", "MOBI to PDF", "topdf", "fa-book-open", [".mobi"], "PDF", "Kindle MOBI books (DRM-free) to PDF.")(_ebook)


# ================================================================ Office

@tool("word-to-html", "Word to HTML", "office", "fa-code", WORD, "HTML", "Word documents as web pages (images included).")
def word_to_html(inputs, out, opts):
    return soffice(inputs[0], out, "html:XHTML Writer File:UTF8")


@tool("word-to-jpg", "Word to JPG", "office", "fa-file-image", WORD, "JPG", "Each page of a document as an image.")
def word_to_jpg(inputs, out, opts):
    return render(to_pdf(inputs[0], out), out, "jpg", 150, inputs[0].stem)


@tool("word-to-text", "Word to Text", "office", "fa-file-lines", WORD, "TXT", "Strip formatting, keep the words.")
def word_to_text(inputs, out, opts):
    return soffice(inputs[0], out, "txt:Text (encoded):UTF8")


@tool("word-to-excel", "Word to Excel", "office", "fa-table", WORD, "XLSX", "Every table in a document into its own sheet.")
def word_to_excel(inputs, out, opts):
    import docx
    from openpyxl import Workbook
    d = docx.Document(ensure(inputs[0], ".docx", out))
    if not d.tables:
        raise UserError("No tables found in this document")
    wb = Workbook()
    wb.remove(wb.active)
    for i, t in enumerate(d.tables, 1):
        ws = wb.create_sheet(f"Table {i}")
        for row in t.rows:
            ws.append([c.text for c in row.cells])
    dst = out / f"{inputs[0].stem}.xlsx"
    wb.save(dst)
    return dst


@tool("word-to-powerpoint", "Word to PowerPoint", "office", "fa-file-powerpoint", WORD, "PPTX", "Each page becomes a slide.")
def word_to_powerpoint(inputs, out, opts):
    return pdf_to_pptx_file(to_pdf(inputs[0], out), out / f"{inputs[0].stem}.pptx")


def read_sheets(p, out):
    import pandas as pd
    try:
        return pd.read_excel(ensure(p, ".xlsx", out), sheet_name=None)
    except ValueError as e:
        raise UserError(f"Could not read spreadsheet: {e}")


@tool("excel-to-csv", "Excel to CSV", "office", "fa-file-csv", EXCEL, "CSV", "Each sheet exported as a CSV file.")
def excel_to_csv(inputs, out, opts):
    sheets = read_sheets(inputs[0], out)
    paths = []
    for name, df in sheets.items():
        p = out / (f"{inputs[0].stem}.csv" if len(sheets) == 1 else f"{inputs[0].stem}-{name}.csv".replace("/", "_"))
        df.to_csv(p, index=False)
        paths.append(p)
    return paths


@tool("excel-to-json", "Excel to JSON", "office", "fa-file-code", EXCEL + [".csv"], "JSON", "Rows as JSON records, per sheet.")
def excel_to_json(inputs, out, opts):
    import pandas as pd
    p = inputs[0]
    sheets = {"Sheet1": pd.read_csv(p, sep=None, engine="python")} if p.suffix == ".csv" else read_sheets(p, out)
    data = {k: json.loads(v.to_json(orient="records", date_format="iso")) for k, v in sheets.items()}
    dst = out / f"{p.stem}.json"
    dst.write_text(json.dumps(data if len(data) > 1 else next(iter(data.values())), indent=2, ensure_ascii=False), "utf-8")
    return dst


@tool("csv-to-excel", "CSV to Excel", "office", "fa-file-excel", [".csv", ".tsv", ".txt"], "XLSX",
      "CSV files to XLSX: several CSVs become several sheets.", multiple=True)
def csv_to_excel(inputs, out, opts):
    import pandas as pd
    dst = out / (f"{inputs[0].stem}.xlsx" if len(inputs) == 1 else "combined.xlsx")
    with pd.ExcelWriter(dst, engine="openpyxl") as xw:
        for i, p in enumerate(inputs):
            try:
                df = pd.read_csv(p, sep=None, engine="python", encoding_errors="replace")
            except Exception as e:
                raise UserError(f"{p.name}: could not parse CSV ({e})")
            df.to_excel(xw, sheet_name=f"{i + 1}-{p.stem}"[:31], index=False)
    return dst


@tool("excel-to-jpg", "Excel to JPG", "office", "fa-file-image", EXCEL, "JPG", "Sheets rendered as images.")
def excel_to_jpg(inputs, out, opts):
    return render(to_pdf(inputs[0], out), out, "jpg", 150, inputs[0].stem)


@tool("excel-to-word", "Excel to Word", "office", "fa-file-word", EXCEL, "DOCX", "Sheets as formatted Word tables.")
def excel_to_word(inputs, out, opts):
    import docx
    d = docx.Document()
    for name, df in read_sheets(inputs[0], out).items():
        d.add_heading(str(name), 2)
        df = df.fillna("").head(2000)  # ponytail: row cap keeps Word usable; raise if users need more
        t = d.add_table(rows=1, cols=max(len(df.columns), 1))
        t.style = "Table Grid"
        for c, col in zip(t.rows[0].cells, df.columns):
            c.text = str(col)
        for row in df.itertuples(index=False):
            for c, v in zip(t.add_row().cells, row):
                c.text = str(v)
    dst = out / f"{inputs[0].stem}.docx"
    d.save(dst)
    return dst


@tool("excel-to-powerpoint", "Excel to PowerPoint", "office", "fa-file-powerpoint", EXCEL, "PPTX", "Each printed page becomes a slide.")
def excel_to_powerpoint(inputs, out, opts):
    return pdf_to_pptx_file(to_pdf(inputs[0], out), out / f"{inputs[0].stem}.pptx")


@tool("powerpoint-to-jpg", "PowerPoint to JPG", "office", "fa-file-image", PPT, "JPG", "Every slide as an image.", options=[DPI])
def powerpoint_to_jpg(inputs, out, opts):
    return render(to_pdf(inputs[0], out), out, "jpg", int(num(opts, "dpi", 150, 36, 600)), inputs[0].stem)


@tool("powerpoint-to-word", "PowerPoint to Word", "office", "fa-file-word", PPT, "DOCX", "Slide titles, text and notes in a document.")
def powerpoint_to_word(inputs, out, opts):
    import docx
    from pptx import Presentation
    prs = Presentation(ensure(inputs[0], ".pptx", out))
    d = docx.Document()
    d.add_heading(inputs[0].stem, 0)
    for i, s in enumerate(prs.slides, 1):
        d.add_heading(f"Slide {i}" + (f": {s.shapes.title.text}" if s.shapes.title is not None and s.shapes.title.text else ""), 1)
        for sh in s.shapes:
            if sh.has_text_frame and sh != s.shapes.title:
                for para in sh.text_frame.paragraphs:
                    if para.text.strip():
                        d.add_paragraph(para.text, style="List Bullet" if para.level else None)
        if s.has_notes_slide and s.notes_slide.notes_text_frame.text.strip():
            d.add_paragraph("Notes: " + s.notes_slide.notes_text_frame.text).italic = True
    dst = out / f"{inputs[0].stem}.docx"
    d.save(dst)
    return dst


@tool("powerpoint-to-video", "PowerPoint to Video", "office", "fa-film", PPT, "MP4", "Slides into an MP4 slideshow.",
      options=[opt("seconds", "Seconds per slide", "number", "3", min=1, max=30)])
def powerpoint_to_video(inputs, out, opts):
    secs = num(opts, "seconds", 3, 1, 30)
    frames = tmpdir(out) / "frames"
    frames.mkdir()
    for i, page in enumerate(open_pdf(to_pdf(inputs[0], out))):
        page.get_pixmap(dpi=120, alpha=False).save(frames / f"{i:04d}.png")
    dst = out / f"{inputs[0].stem}.mp4"
    ffmpeg("-framerate", f"1/{secs}", "-i", frames / "%04d.png", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,fps=25",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", dst)
    return dst


@tool("powerpoint-to-html", "PowerPoint to HTML", "office", "fa-code", PPT, "HTML", "Slides as a browsable web presentation.")
def powerpoint_to_html(inputs, out, opts):
    return soffice(inputs[0], out, "html")


@tool("merge-word", "Merge Word", "office", "fa-object-group", WORD, "DOCX", "Join several documents into one.", multiple=True)
def merge_word(inputs, out, opts):
    import docx
    from docxcompose.composer import Composer
    if len(inputs) < 2:
        raise UserError("Add at least 2 documents to merge")
    comp = Composer(docx.Document(ensure(inputs[0], ".docx", out)))
    for p in inputs[1:]:
        comp.doc.add_page_break()
        comp.append(docx.Document(ensure(p, ".docx", out)))
    dst = out / "merged.docx"
    comp.save(dst)
    return dst


@tool("merge-excel", "Merge Excel", "office", "fa-object-group", EXCEL + [".csv"], "XLSX", "Every sheet of every file in one workbook.", multiple=True)
def merge_excel(inputs, out, opts):
    import pandas as pd
    if len(inputs) < 2:
        raise UserError("Add at least 2 files to merge")
    dst, used = out / "merged.xlsx", set()
    # ponytail: copies values, not cell styles; use openpyxl style copy if formatting matters
    with pd.ExcelWriter(dst, engine="openpyxl") as xw:
        for i, p in enumerate(inputs, 1):
            sheets = {"Sheet": pd.read_csv(p, sep=None, engine="python")} if p.suffix == ".csv" else read_sheets(p, out)
            for name, df in sheets.items():
                sn = f"{i}-{p.stem}-{name}"[:31]
                while sn in used:
                    sn = sn[:28] + f"~{len(used)}"
                used.add(sn)
                df.to_excel(xw, sheet_name=sn, index=False)
    return dst


def _compress_ooxml(inputs, out, opts):
    """Re-encode embedded images inside DOCX/XLSX/PPTX; keeps names so references stay valid."""
    q = int(num(opts, "quality", 70, 10, 95))
    src = inputs[0]
    if src.suffix.lower() not in (".docx", ".xlsx", ".pptx"):
        src = ensure(src, {"word": ".docx", "excel": ".xlsx"}.get(opts["_kind"], ".pptx"), out)
    dst = out / f"{inputs[0].stem}-compressed{src.suffix}"
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zout:
        for item in zin.infolist():
            data = zin.read(item)
            ext = Path(item.filename).suffix.lower()
            if "/media/" in item.filename and ext in (".png", ".jpg", ".jpeg"):
                try:
                    im = Image.open(io.BytesIO(data))
                    im.thumbnail((1600, 1600))
                    buf = io.BytesIO()
                    if ext == ".png":
                        (im.convert("RGBA").quantize(256, method=Image.Quantize.FASTOCTREE) if q < 90 else im).save(buf, "PNG", optimize=True)
                    else:
                        im.convert("RGB").save(buf, "JPEG", quality=q, optimize=True)
                    if buf.tell() < len(data):
                        data = buf.getvalue()
                except Exception:
                    pass  # unreadable media: keep the original bytes
            zout.writestr(item, data)
    if dst.stat().st_size >= src.stat().st_size:
        shutil.copy(src, dst)
    return dst


QUALITY = opt("quality", "Image quality (%)", "number", "70", min=10, max=95)
for _k, _id, _name, _acc in [("word", "compress-word", "Compress Word", WORD),
                             ("excel", "compress-excel", "Compress Excel", EXCEL),
                             ("ppt", "compress-powerpoint", "Compress PowerPoint", PPT)]:
    tool(_id, _name, "office", "fa-compress", _acc, _acc[0][1:].upper(), "Shrink files by optimizing embedded images.",
         options=[QUALITY])(lambda i, o, opts, k=_k: _compress_ooxml(i, o, {**opts, "_kind": k}))


# ================================================================ Image

FORMATS = ["jpg", "png", "webp", "bmp", "gif", "tiff", "ico"]


@tool("convert-image", "Convert Image", "image", "fa-arrows-rotate", IMG + [".ico"], "ANY", "Between JPG, PNG, WebP, BMP, GIF, TIFF and ICO.",
      multiple=True, options=[opt("format", "Convert to", "select", "png", FORMATS)])
def convert_image(inputs, out, opts):
    fmt = opts.get("format", "png")
    if fmt not in FORMATS:
        raise UserError("Unsupported output format")
    res = []
    for p in inputs:
        im, dst = open_img(p), out / f"{p.stem}.{fmt}"
        if fmt == "ico":
            im.save(dst, "ICO", sizes=[(s, s) for s in (16, 32, 48, 64, 128, 256) if s <= max(im.size)] or [(16, 16)])
        else:
            save_img(im, dst)
        res.append(dst)
    return res


@tool("compress-image", "Compress Image", "image", "fa-compress", IMG, "SAME", "Smaller JPG/PNG/WebP with minimal visible loss.",
      multiple=True, options=[QUALITY])
@per_image
def compress_image(im, p, out, opts):
    q = int(num(opts, "quality", 70, 10, 95))
    ext = p.suffix.lower() if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp") else ".jpg"
    dst = out / f"{p.stem}-min{ext}"
    if ext == ".png" and q < 90:
        im = im.convert("RGBA").quantize(256, method=Image.Quantize.FASTOCTREE)
    save_img(im, dst, q)
    if dst.stat().st_size >= p.stat().st_size and dst.suffix == p.suffix.lower():
        shutil.copy(p, dst)
    return dst


@tool("resize-image", "Resize Image", "image", "fa-up-right-and-down-left-from-center", IMG, "SAME", "By percentage or exact pixels.",
      multiple=True, options=[opt("mode", "Resize by", "select", "percent", [["percent", "Percentage"], ["pixels", "Pixels"]]),
                              opt("percent", "Percent", "number", "50", min=1, max=1000, show_if="mode=percent"),
                              opt("width", "Width (px)", "number", "", min=1, show_if="mode=pixels"),
                              opt("height", "Height (px)", "number", "", min=1, show_if="mode=pixels"),
                              opt("keep", "Keep aspect ratio", "select", "yes", [["yes", "Yes"], ["no", "No (stretch)"]], show_if="mode=pixels")])
@per_image
def resize_image(im, p, out, opts):
    if opts.get("mode") == "pixels":
        w, h = opts.get("width"), opts.get("height")
        if not w and not h:
            raise UserError("Enter a width and/or height")
        w = int(num(opts, "width", 0, 1, 20000, int)) if w else None
        h = int(num(opts, "height", 0, 1, 20000, int)) if h else None
        if opts.get("keep", "yes") == "yes" or not (w and h):
            ratio = min((w or 1e9) / im.width, (h or 1e9) / im.height)
            w, h = round(im.width * ratio), round(im.height * ratio)
    else:
        f = num(opts, "percent", 50, 1, 1000) / 100
        w, h = round(im.width * f), round(im.height * f)
    if w * h > 100_000_000:
        raise UserError("Result would be too large")
    return save_img(im.resize((max(w, 1), max(h, 1)), Image.LANCZOS), out / f"{p.stem}-{w}x{h}{p.suffix.lower()}")


@tool("crop-image", "Crop Image", "image", "fa-crop-simple", IMG, "SAME", "Cut out exactly the area you want.",
      options=[opt("left", "Left (px)", "number", "0", min=0), opt("top", "Top (px)", "number", "0", min=0),
               opt("width", "Width (px)", "number", "", min=1, required=True), opt("height", "Height (px)", "number", "", min=1, required=True)])
@per_image
def crop_image(im, p, out, opts):
    l, t = int(num(opts, "left", 0, 0, cast=int)), int(num(opts, "top", 0, 0, cast=int))
    w, h = int(num(opts, "width", 0, 1, cast=int)), int(num(opts, "height", 0, 1, cast=int))
    if l >= im.width or t >= im.height:
        raise UserError(f"Crop starts outside the image ({im.width}×{im.height})")
    box = (l, t, min(l + w, im.width), min(t + h, im.height))
    return save_img(im.crop(box), out / f"{p.stem}-cropped{p.suffix.lower()}")


@tool("rotate-image", "Rotate & Flip Image", "image", "fa-rotate", IMG, "SAME", "Rotate by 90° steps or mirror.",
      multiple=True, options=[opt("angle", "Rotate", "select", "90", [["0", "None"], ["90", "90° clockwise"], ["180", "180°"], ["270", "90° counter-clockwise"]]),
                              opt("flip", "Flip", "select", "none", [["none", "None"], ["h", "Horizontal"], ["v", "Vertical"]])])
@per_image
def rotate_image(im, p, out, opts):
    a = int(num(opts, "angle", 90, cast=int))
    if a not in (0, 90, 180, 270):
        raise UserError("Angle must be 0, 90, 180 or 270")
    im = im.rotate(-a, expand=True)
    im = {"h": ImageOps.mirror, "v": ImageOps.flip}.get(opts.get("flip"), lambda x: x)(im)
    return save_img(im, out / f"{p.stem}-rotated{p.suffix.lower()}")


@tool("watermark-image", "Watermark Image", "image", "fa-stamp", IMG, "SAME", "Add a text watermark to protect your photos.",
      multiple=True, options=[opt("text", "Text", default="© Filewise"),
                              opt("position", "Position", "select", "br", [["br", "Bottom right"], ["bl", "Bottom left"], ["c", "Center"], ["tr", "Top right"], ["tl", "Top left"]]),
                              opt("opacity", "Opacity (%)", "number", "50", min=5, max=100)])
@per_image
def watermark_image(im, p, out, opts):
    text = (opts.get("text") or "©")[:80]
    alpha = int(255 * num(opts, "opacity", 50, 5, 100) / 100)
    im = im.convert("RGBA")
    layer = Image.new("RGBA", im.size)
    d = ImageDraw.Draw(layer)
    f = font(max(12, im.width // 25))
    x0, y0, x1, y1 = d.textbbox((0, 0), text, font=f)
    tw, th, m = x1 - x0, y1 - y0, max(10, im.width // 50)
    pos = {"br": (im.width - tw - m, im.height - th - m * 1.5), "bl": (m, im.height - th - m * 1.5),
           "tr": (im.width - tw - m, m), "tl": (m, m), "c": ((im.width - tw) / 2, (im.height - th) / 2)}[opts.get("position", "br") if opts.get("position") in ("br", "bl", "tr", "tl", "c") else "br"]
    d.text(pos, text, font=f, fill=(255, 255, 255, alpha), stroke_width=max(1, f.size // 18), stroke_fill=(0, 0, 0, alpha // 2))
    return save_img(Image.alpha_composite(im, layer), out / f"{p.stem}-wm{p.suffix.lower()}")


@tool("grayscale-image", "Grayscale Image", "image", "fa-circle-half-stroke", IMG, "SAME", "Classic black & white conversion.", multiple=True)
@per_image
def grayscale_image(im, p, out, opts):
    return save_img(ImageOps.grayscale(im), out / f"{p.stem}-bw{p.suffix.lower()}")


# ================================================================ Audio & Video

_whisper = None


@tool("audio-to-text", "Audio to Text", "media", "fa-microphone-lines", AUDIO + VIDEO, "TXT",
      "Speech transcription with Whisper AI, running locally.",
      options=[opt("format", "Output", "select", "txt", [["txt", "Plain text"], ["srt", "Subtitles (SRT)"]]),
               opt("language", "Language", "select", "", [["", "Auto-detect"], ["en", "English"], ["hi", "Hindi"], ["es", "Spanish"], ["fr", "French"], ["de", "German"], ["ja", "Japanese"]])])
def audio_to_text(inputs, out, opts):
    global _whisper
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise UserError("Speech engine not installed on this server (pip install faster-whisper)")
    if _whisper is None:
        # ponytail: 'tiny' model for CPU speed; set a bigger one for accuracy
        _whisper = WhisperModel("tiny", device="cpu", compute_type="int8")
    import numpy as np
    # decode with ffmpeg (16 kHz mono float) rather than faster-whisper's PyAV, which breaks across av versions
    pcm = run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(inputs[0]), "-vn", "-ac", "1", "-ar", "16000",
               "-f", "f32le", "-"], timeout=600).stdout
    audio = np.frombuffer(pcm, np.float32)
    if not audio.size:
        raise UserError("No audio track found in this file")
    segs, _ = _whisper.transcribe(audio, language=opts.get("language") or None, vad_filter=True)
    segs = list(segs)
    if opts.get("format") == "srt":
        ts = lambda s: f"{int(s // 3600):02d}:{int(s % 3600 // 60):02d}:{int(s % 60):02d},{int(s * 1000 % 1000):03d}"
        body = "\n".join(f"{i}\n{ts(s.start)} --> {ts(s.end)}\n{s.text.strip()}\n" for i, s in enumerate(segs, 1))
        dst = out / f"{inputs[0].stem}.srt"
    else:
        body, dst = " ".join(s.text.strip() for s in segs), out / f"{inputs[0].stem}.txt"
    dst.write_text(body or "(no speech detected)", "utf-8")
    return dst


@tool("video-to-mp3", "Video to MP3", "media", "fa-music", VIDEO, "MP3", "Extract the soundtrack from any video.")
def video_to_mp3(inputs, out, opts):
    dst = out / f"{inputs[0].stem}.mp3"
    ffmpeg("-i", inputs[0], "-vn", "-c:a", "libmp3lame", "-q:a", "2", dst)
    return dst


AFMT = ["mp3", "wav", "ogg", "m4a", "flac"]


@tool("convert-audio", "Convert Audio", "media", "fa-file-audio", AUDIO, "ANY", "MP3, WAV, OGG, M4A and FLAC, both ways.",
      multiple=True, options=[opt("format", "Convert to", "select", "mp3", AFMT)])
def convert_audio(inputs, out, opts):
    fmt = opts.get("format", "mp3")
    if fmt not in AFMT:
        raise UserError("Unsupported audio format")
    res = []
    for p in inputs:
        dst = out / f"{p.stem}.{fmt}"
        ffmpeg("-i", p, "-vn", *({"mp3": ["-c:a", "libmp3lame", "-q:a", "2"], "m4a": ["-c:a", "aac", "-b:a", "192k"],
                                   "ogg": ["-c:a", "libvorbis", "-q:a", "5"]}.get(fmt, [])), dst)
        res.append(dst)
    return res


@tool("video-to-gif", "Video to GIF", "media", "fa-photo-film", VIDEO, "GIF", "Short clips into high-quality animated GIFs.",
      options=[opt("start", "Start (seconds)", "number", "0", min=0), opt("duration", "Duration (seconds)", "number", "5", min=1, max=30),
               opt("width", "Width (px)", "select", "480", ["320", "480", "640"])])
def video_to_gif(inputs, out, opts):
    w = int(num(opts, "width", 480, 100, 1280, int))
    dst = out / f"{inputs[0].stem}.gif"
    ffmpeg("-ss", num(opts, "start", 0, 0), "-t", num(opts, "duration", 5, 1, 30), "-i", inputs[0],
           "-vf", f"fps=12,scale={w}:-1:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse", dst)
    return dst


@tool("compress-video", "Compress Video", "media", "fa-compress", VIDEO, "MP4", "Smaller MP4 (H.264) with great quality.",
      options=[opt("quality", "Quality", "select", "28", [["23", "High"], ["28", "Balanced"], ["33", "Small file"]]),
               opt("height", "Max height", "select", "720", [["0", "Keep"], ["1080", "1080p"], ["720", "720p"], ["480", "480p"]])])
def compress_video(inputs, out, opts):
    crf, h = int(num(opts, "quality", 28, 18, 40, int)), int(num(opts, "height", 720, 0, 4320, int))
    vf = ["-vf", f"scale=-2:'min({h},ih)'"] if h else ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"]
    dst = out / f"{inputs[0].stem}-compressed.mp4"
    ffmpeg("-i", inputs[0], *vf, "-c:v", "libx264", "-crf", crf, "-preset", "veryfast",
           "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", dst)
    return dst


CATEGORIES = {"pdf": "PDF Tools", "topdf": "Convert to PDF", "office": "Office", "image": "Image", "media": "Audio & Video"}


def public(t):
    return {k: v for k, v in t.items() if k != "fn"}
