# ruff: noqa: E501
"""Documents the agent writes: Markdown rendered to Word (.docx), PDF, Markdown or text, saved to
the user's library so they can download them or use them in tasks.

Supported Markdown: # headings (1-3), paragraphs, - / * bullets, 1. numbered items, > quotes,
--- rules, **bold** and *italic*. That covers memos, briefs, résumés, plans and reports.
"""

from __future__ import annotations

import html
import io
import re
from dataclasses import dataclass
from pathlib import Path

FONT_DIR = Path("/usr/share/fonts/truetype/dejavu")
_INLINE = re.compile(r"(\*\*[^*]+\*\*|\*[^*\s][^*]*\*)")


@dataclass
class Block:
    kind: str  # h1 h2 h3 p bullet number quote hr
    text: str = ""


def parse(markdown: str) -> list[Block]:
    blocks: list[Block] = []
    para: list[str] = []

    def flush() -> None:
        if para:
            blocks.append(Block("p", " ".join(s.strip() for s in para)))
            para.clear()

    for raw in markdown.replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            flush()
            continue
        if m := re.match(r"^(#{1,6})\s+(.*)$", stripped):
            flush()
            blocks.append(Block(f"h{min(len(m.group(1)), 3)}", m.group(2).strip()))
        elif re.match(r"^(-{3,}|\*{3,}|_{3,})$", stripped):
            flush()
            blocks.append(Block("hr"))
        elif m := re.match(r"^[-*•]\s+(.*)$", stripped):
            flush()
            blocks.append(Block("bullet", m.group(1)))
        elif m := re.match(r"^\d+[.)]\s+(.*)$", stripped):
            flush()
            blocks.append(Block("number", m.group(1)))
        elif stripped.startswith(">"):
            flush()
            blocks.append(Block("quote", stripped.lstrip("> ").strip()))
        else:
            para.append(stripped)
    flush()
    return blocks


def _runs(text: str) -> list[tuple[str, bool, bool]]:
    """(text, bold, italic) runs."""
    out: list[tuple[str, bool, bool]] = []
    for part in _INLINE.split(text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            out.append((part[2:-2], True, False))
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            out.append((part[1:-1], False, True))
        else:
            out.append((part, False, False))
    return out


def to_docx(title: str, markdown: str) -> bytes:
    import docx
    from docx.shared import Pt

    d = docx.Document()
    d.core_properties.title = title
    style = d.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)
    for b in parse(markdown):
        if b.kind in ("h1", "h2", "h3"):
            d.add_heading(b.text.replace("**", ""), level=int(b.kind[1]))
            continue
        if b.kind == "hr":
            d.add_paragraph("_" * 40)
            continue
        style_name = {
            "bullet": "List Bullet",
            "number": "List Number",
            "quote": "Intense Quote",
        }.get(b.kind, None)
        p = d.add_paragraph(style=style_name) if style_name else d.add_paragraph()
        for text, bold, italic in _runs(b.text):
            run = p.add_run(text)
            run.bold = bold
            run.italic = italic
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _html(markdown: str) -> str:
    def inline(text: str) -> str:
        out = []
        for t, bold, italic in _runs(text):
            t = html.escape(t)
            if bold:
                t = f"<b>{t}</b>"
            if italic:
                t = f"<i>{t}</i>"
            out.append(t)
        return "".join(out)

    parts: list[str] = []
    open_list: str | None = None
    for b in parse(markdown):
        want = "ul" if b.kind == "bullet" else "ol" if b.kind == "number" else None
        if open_list and want != open_list:
            parts.append(f"</{open_list}>")
            open_list = None
        if want and not open_list:
            parts.append(f"<{want}>")
            open_list = want
        if b.kind in ("h1", "h2", "h3"):
            parts.append(f"<{b.kind}>{inline(b.text)}</{b.kind}>")
        elif b.kind in ("bullet", "number"):
            parts.append(f"<li>{inline(b.text)}</li>")
        elif b.kind == "quote":
            parts.append(f"<blockquote>{inline(b.text)}</blockquote>")
        elif b.kind == "hr":
            parts.append("<hr>")
        else:
            parts.append(f"<p>{inline(b.text)}</p>")
    if open_list:
        parts.append(f"</{open_list}>")
    return "\n".join(parts)


_LATIN1 = str.maketrans(
    {"—": "-", "–": "-", "’": "'", "‘": "'", "“": '"', "”": '"', "•": "-", "…": "...", " ": " "}
)


def to_pdf(title: str, markdown: str) -> bytes:
    from fpdf import FPDF

    pdf = FPDF(format="A4")
    pdf.set_title(title)
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.set_margins(18, 18, 18)
    pdf.add_page()
    body = _html(markdown)
    regular, bold = FONT_DIR / "DejaVuSans.ttf", FONT_DIR / "DejaVuSans-Bold.ttf"
    if regular.exists() and bold.exists():
        pdf.add_font("DejaVu", "", str(regular))
        pdf.add_font("DejaVu", "B", str(bold))
        oblique = FONT_DIR / "DejaVuSans-Oblique.ttf"
        pdf.add_font("DejaVu", "I", str(oblique if oblique.exists() else regular))
        bold_oblique = FONT_DIR / "DejaVuSans-BoldOblique.ttf"
        pdf.add_font("DejaVu", "BI", str(bold_oblique if bold_oblique.exists() else bold))
        pdf.set_font("DejaVu", size=10.5)
        pdf.write_html(body, font_family="DejaVu")
    else:  # core fonts are Latin-1 only
        pdf.set_font("Helvetica", size=10.5)
        safe = body.translate(_LATIN1).encode("latin-1", "replace").decode("latin-1")
        pdf.write_html(safe)
    return bytes(pdf.output())


def to_pptx(title: str, markdown: str) -> bytes:
    """Each # or ## heading starts a slide; bullets and paragraphs become its points."""
    from pptx import Presentation
    from pptx.util import Pt

    prs = Presentation()
    slides: list[tuple[str, list[tuple[str, int]]]] = []
    for b in parse(markdown):
        if b.kind in ("h1", "h2"):
            slides.append((b.text.replace("**", ""), []))
            continue
        if not slides:
            slides.append((title, []))
        if b.kind == "hr":
            continue
        level = 1 if b.kind == "h3" else 0
        text = b.text.replace("**", "").replace("*", "")
        slides[-1][1].append((text, level))
    if not slides:
        slides = [(title, [])]
    first_title, first_points = slides[0]
    if not first_points:  # a title slide
        s = prs.slides.add_slide(prs.slide_layouts[0])
        s.shapes.title.text = first_title
        if len(s.placeholders) > 1:
            s.placeholders[1].text = title if first_title != title else ""
        slides = slides[1:]
    for heading, points in slides:
        s = prs.slides.add_slide(prs.slide_layouts[1])
        s.shapes.title.text = heading
        body = s.placeholders[1].text_frame
        body.clear()
        for i, (text, level) in enumerate(points):
            para = body.paragraphs[0] if i == 0 else body.add_paragraph()
            para.text = text
            para.level = level
            for run in para.runs:
                run.font.size = Pt(20 if level == 0 else 16)
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


FORMATS = {
    "docx": (
        "docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".docx",
    ),
    "pdf": ("pdf", "application/pdf", ".pdf"),
    "pptx": (
        "pptx",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ".pptx",
    ),
    "md": ("text", "text/markdown", ".md"),
    "txt": ("text", "text/plain", ".txt"),
}


def render(fmt: str, title: str, markdown: str) -> bytes:
    if fmt == "docx":
        return to_docx(title, markdown)
    if fmt == "pdf":
        return to_pdf(title, markdown)
    if fmt == "pptx":
        return to_pptx(title, markdown)
    if fmt == "txt":
        plain = re.sub(r"(\*\*|__|(?<!\w)\*(?!\s))", "", markdown)
        return plain.encode()
    return markdown.encode()
