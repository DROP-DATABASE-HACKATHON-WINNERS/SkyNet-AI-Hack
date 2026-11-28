import os
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from html import escape
from io import BytesIO
from pathlib import Path
from typing import Protocol

from core.review_store import Review


class Turn(Protocol):
    at: float
    end: float
    speaker: str
    text: str


@dataclass(frozen=True)
class FeedbackIssue:
    id: str
    title: str
    at: float
    original: str
    ranges: tuple[tuple[int, int, int], ...]
    reply: int
    insert: bool
    suggested: str = ""


def reply_location(turns: Sequence[Turn], indices: list[int]) -> tuple[int, bool]:
    for index in indices:
        if turns[index].speaker == "Оператор":
            return index, False
    last = indices[-1]
    for index in range(last + 1, len(turns)):
        if turns[index].speaker == "Оператор":
            return index, False
    return last, True


def feedback_issues(review: Review, turns: Sequence[Turn]) -> list[FeedbackIssue]:
    issues = []
    for finding in review.findings:
        index = finding["phrase"]
        if finding["kind"] != "error" or not 0 <= index < len(turns):
            continue
        turn = turns[index]
        reply, insert = reply_location(turns, [index])
        issues.append(FeedbackIssue(
            finding["id"], finding["title"], turn.at, turn.text,
            ((index, 0, len(turn.text)),), reply, insert, finding.get("suggestedReply", ""),
        ))
    for mark in review.marks:
        parts = sorted((part for part in mark.ranges if part.phrase < len(turns)
                        and turns[part.phrase].text[part.start:part.end] == part.text),
                       key=lambda part: (part.phrase, part.start))
        if not parts:
            continue
        reply, insert = reply_location(turns, [part.phrase for part in parts])
        issues.append(FeedbackIssue(
            mark.id, "Ошибка отмечена вручную", turns[parts[0].phrase].at, " ".join(part.text for part in parts),
            tuple((part.phrase, part.start, part.end) for part in parts), reply, insert,
        ))
    return sorted(issues, key=lambda issue: issue.at)


def final_replies(issues: Sequence[FeedbackIssue], corrections: dict[str, str]) -> dict[tuple[int, bool], str]:
    replies = {}
    for issue in issues:
        value = corrections.get(issue.id, issue.suggested).strip()
        if value:
            replies.setdefault((issue.reply, issue.insert), value)
    return replies


def html_text(value: str) -> str:
    return escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value), quote=False).replace("\n", "<br/>")


def original_markup(value: str, ranges: list[tuple[int, int]]) -> str:
    edges = sorted({0, len(value), *(offset for pair in ranges for offset in pair)})
    pieces = []
    for start, end in zip(edges, edges[1:]):
        part = html_text(value[start:end])
        if any(left <= start < right for left, right in ranges):
            part = f'<font color="#8c2436" backColor="#fae9eb">{part}</font>'
        pieces.append(part)
    return "".join(pieces)


def timecode(seconds: float) -> str:
    minutes, milliseconds = divmod(round(seconds * 1000), 60_000)
    rest, fraction = divmod(milliseconds, 1000)
    return f"{minutes:02d}:{rest:02d}.{fraction:03d}"


@lru_cache(maxsize=1)
def register_fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    directories = [
        (Path("/usr/share/fonts/truetype/dejavu"), "DejaVuSans.ttf", "DejaVuSans-Bold.ttf"),
        (Path(os.getenv("WINDIR", "C:/Windows")) / "Fonts", "arial.ttf", "arialbd.ttf"),
        (Path("/System/Library/Fonts/Supplemental"), "Arial.ttf", "Arial Bold.ttf"),
    ]
    for directory, regular, bold in directories:
        if (directory / regular).is_file() and (directory / bold).is_file():
            pdfmetrics.registerFont(TTFont("SkyNet", str(directory / regular)))
            pdfmetrics.registerFont(TTFont("SkyNet-Bold", str(directory / bold)))
            pdfmetrics.registerFontFamily("SkyNet", normal="SkyNet", bold="SkyNet-Bold")
            return
    raise RuntimeError("A Cyrillic TrueType font is required for feedback reports")


def render_feedback_pdf(
    turns: Sequence[Turn], issues: Sequence[FeedbackIssue], replies: dict[tuple[int, bool], str], *, report: str = ""
) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate

    register_fonts()
    stream = BytesIO()
    document = SimpleDocTemplate(
        stream, pagesize=A4, leftMargin=44, rightMargin=44, topMargin=58, bottomMargin=48,
        title="Разбор звонка SkyNet",
    )
    body = ParagraphStyle("Body", fontName="SkyNet", fontSize=10, leading=15, spaceAfter=9, textColor=colors.HexColor("#18241f"))
    heading = ParagraphStyle("Heading", parent=body, fontName="SkyNet-Bold", fontSize=20, leading=26, spaceAfter=12, keepWithNext=True)
    meta = ParagraphStyle("Meta", parent=body, fontName="SkyNet-Bold", fontSize=9, leading=13,
                          textColor=colors.HexColor("#355744"), spaceBefore=5, spaceAfter=2, keepWithNext=True)
    muted = ParagraphStyle("Muted", parent=body, textColor=colors.HexColor("#4c5b55"), spaceAfter=14)
    story = []
    highlights = defaultdict(list)
    for issue in issues:
        for index, start, end in issue.ranges:
            highlights[index].append((start, end))

    def section(title: str, detail: str) -> None:
        if story:
            story.append(PageBreak())
        story.extend([Paragraph(title, heading), Paragraph(detail, muted)])

    def turn_line(turn: Turn, text: str, *, corrected: bool = False, inserted: bool = False) -> None:
        timing = timecode(turn.end) if inserted else f"{timecode(turn.at)} - {timecode(turn.end)}"
        speaker = "Оператор" if inserted else turn.speaker
        status = " · Исправлено" if corrected else ""
        story.append(Paragraph(f"{timing} · {speaker}{status}", meta))
        story.append(Paragraph(text, body))

    def replacement(value: str) -> str:
        return f'<font color="#1c633b" backColor="#e5f5e9">{html_text(value)}</font>'

    if report:
        section("Обратная связь для оператора", "Согласованный разбор")
        story.extend(Paragraph(html_text(line), body) for line in report.splitlines() if line.strip())

    section("1. Исходный диалог", "Красным выделены активные замечания.")
    for index, turn in enumerate(turns):
        turn_line(turn, original_markup(turn.text, highlights[index]))

    section("2. Как было и как исправить", "Исходные реплики и согласованные формулировки.")
    if not issues:
        story.append(Paragraph("Активных замечаний нет.", body))
    for issue in issues:
        story.append(Paragraph(f"{timecode(issue.at)} · {html_text(issue.title)}", meta))
        story.append(Paragraph(f"<b>Как было</b><br/>{original_markup(issue.original, [(0, len(issue.original))])}", body))
        story.append(Paragraph(f"<b>Как исправить</b><br/>{replacement(replies[issue.reply, issue.insert])}", body))

    section("3. Исправленный диалог", "Зелёным выделены изменённые и добавленные реплики.")
    for index, turn in enumerate(turns):
        revised = replies.get((index, False))
        turn_line(turn, replacement(revised) if revised else html_text(turn.text), corrected=bool(revised))
        if inserted := replies.get((index, True)):
            turn_line(turn, replacement(inserted), corrected=True, inserted=True)

    def page_labels(canvas, doc):
        width, height = A4
        canvas.setFont("SkyNet-Bold", 9)
        canvas.setFillColor(colors.HexColor("#355744"))
        canvas.drawString(44, height - 30, "SkyNet · Разбор звонка")
        canvas.setStrokeColor(colors.HexColor("#d9e4dc"))
        canvas.line(44, height - 39, width - 44, height - 39)
        canvas.line(44, 35, width - 44, 35)
        canvas.setFont("SkyNet", 8)
        canvas.drawRightString(width - 44, 21, f"Страница {doc.page}")

    document.build(story, onFirstPage=page_labels, onLaterPages=page_labels)
    return stream.getvalue()
