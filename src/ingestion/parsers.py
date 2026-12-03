"""Parsers for documents (PDF, DOCX, MD, TXT), emails, attachments, and Slack."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import docx
import pymupdf

from src.config import DOCS_DIR, EMAIL_ATTACHMENTS_DIR, EMAILS_DIR, SLACK_DIR


@dataclass
class ChunkRecord:
    chunk_id: str
    citation: str
    source_type: str  # "doc" | "email" | "slack"
    filename: str
    locator: str
    title: str
    text: str
    raw_excerpt: str
    thread_id: str = ""
    timestamp_utc: str = ""
    metadata: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _split_text_with_overlap(text: str, max_chars: int = 1800, overlap: int = 200) -> list[str]:
    clean = re.sub(r"\n{3,}", "\n\n", text.strip())
    if not clean:
        return []
    if len(clean) <= max_chars:
        return [clean]

    chunks: list[str] = []
    start = 0
    while start < len(clean):
        end = min(len(clean), start + max_chars)
        if end < len(clean):
            split_at = clean.rfind("\n", start + max_chars // 2, end)
            if split_at == -1:
                split_at = clean.rfind(" ", start + max_chars // 2, end)
            if split_at > start:
                end = split_at
        piece = clean[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(clean):
            break
        start = max(start + 1, end - overlap)
    return chunks


def parse_pdf(path: Path) -> list[ChunkRecord]:
    records: list[ChunkRecord] = []
    doc = pymupdf.open(str(path))
    try:
        for idx, page in enumerate(doc):
            page_num = idx + 1
            text = (page.get_text("text") or "").strip()
            if not text:
                continue
            citation = f"[DOC: {path.name}#p{page_num}]"
            subchunks = _split_text_with_overlap(text, max_chars=2000, overlap=220)
            for sub_idx, piece in enumerate(subchunks):
                records.append(
                    ChunkRecord(
                        chunk_id=f"doc::{path.name}#p{page_num}::{sub_idx}",
                        citation=citation,
                        source_type="doc",
                        filename=path.name,
                        locator=f"p{page_num}",
                        title=f"{path.name} (Page {page_num})",
                        text=f"Document: {path.name} | Page {page_num} | Citation: {citation}\n{piece}",
                        raw_excerpt=piece,
                        metadata={"page": page_num, "subchunk": sub_idx},
                    )
                )
    finally:
        doc.close()
    return records


def _extract_docx_blocks(path: Path) -> list[str]:
    document = docx.Document(str(path))
    blocks: list[str] = []

    # Preserve document order across paragraphs and tables
    for child in document.element.body:
        tag = child.tag.split("}")[-1]
        if tag == "p":
            para = docx.text.paragraph.Paragraph(child, document)
            txt = para.text.strip()
            if txt:
                style = para.style.name if para.style else ""
                if style.startswith("Heading"):
                    blocks.append(f"## {txt}")
                else:
                    blocks.append(txt)
        elif tag == "tbl":
            table = docx.table.Table(child, document)
            rows_txt = []
            for row in table.rows:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                if any(cells):
                    rows_txt.append(" | ".join(cells))
            if rows_txt:
                blocks.append("\n".join(rows_txt))
    return blocks


def parse_docx(path: Path) -> list[ChunkRecord]:
    blocks = _extract_docx_blocks(path)
    full_text = "\n\n".join(blocks)
    subchunks = _split_text_with_overlap(full_text, max_chars=1800, overlap=200)
    records: list[ChunkRecord] = []
    for idx, piece in enumerate(subchunks, start=1):
        citation = f"[DOC: {path.name}#s{idx}]"
        records.append(
            ChunkRecord(
                chunk_id=f"doc::{path.name}#s{idx}",
                citation=citation,
                source_type="doc",
                filename=path.name,
                locator=f"s{idx}",
                title=f"{path.name} (Section {idx})",
                text=f"Document: {path.name} | Section {idx} | Citation: {citation}\n{piece}",
                raw_excerpt=piece,
                metadata={"section": idx},
            )
        )
    return records


def parse_text_doc(path: Path, display_name: str | None = None) -> list[ChunkRecord]:
    name = display_name or path.name
    raw = path.read_text(encoding="utf-8", errors="replace").strip()
    if not raw:
        return []
    subchunks = _split_text_with_overlap(raw, max_chars=1800, overlap=200)
    records: list[ChunkRecord] = []
    for idx, piece in enumerate(subchunks, start=1):
        citation = f"[DOC: {name}#s{idx}]"
        records.append(
            ChunkRecord(
                chunk_id=f"doc::{name}#s{idx}",
                citation=citation,
                source_type="doc",
                filename=name,
                locator=f"s{idx}",
                title=f"{name} (Section {idx})",
                text=f"Document: {name} | Section {idx} | Citation: {citation}\n{piece}",
                raw_excerpt=piece,
                metadata={"section": idx},
            )
        )
    return records


def parse_all_documents() -> list[ChunkRecord]:
    records: list[ChunkRecord] = []
    if DOCS_DIR.exists():
        for path in sorted(DOCS_DIR.iterdir()):
            if not path.is_file():
                continue
            ext = path.suffix.lower()
            if ext == ".pdf":
                records.extend(parse_pdf(path))
            elif ext == ".docx":
                records.extend(parse_docx(path))
            elif ext in {".md", ".txt"}:
                records.extend(parse_text_doc(path))

    if EMAIL_ATTACHMENTS_DIR.exists():
        for path in sorted(EMAIL_ATTACHMENTS_DIR.iterdir()):
            if path.is_file() and path.suffix.lower() in {".txt", ".md"}:
                records.extend(parse_text_doc(path, display_name=f"attachments/{path.name}"))
    return records


def parse_emails() -> list[ChunkRecord]:
    emails_file = EMAILS_DIR / "emails.json"
    if not emails_file.exists():
        return []
    emails = json.loads(emails_file.read_text(encoding="utf-8"))
    records: list[ChunkRecord] = []
    for item in emails:
        email_id = item["email_id"]
        thread_id = item.get("thread_id", "")
        ts = item.get("timestamp_utc", "")
        sender = item.get("sender", "")
        recipients = ", ".join(item.get("recipients", []))
        cc = ", ".join(item.get("cc", []))
        subject = item.get("subject", "")
        body = item.get("body", "").strip()
        attachments = ", ".join(item.get("attachments", []))
        citation = f"[EMAIL: {email_id}]"

        header = (
            f"Email ID: {email_id} | Thread: {thread_id} | Time: {ts} | Citation: {citation}\n"
            f"From: {sender} | To: {recipients}"
            + (f" | CC: {cc}" if cc else "")
            + f"\nSubject: {subject}"
            + (f"\nAttachments: {attachments}" if attachments else "")
        )
        full = f"{header}\n\n{body}"
        records.append(
            ChunkRecord(
                chunk_id=f"email::{email_id}",
                citation=citation,
                source_type="email",
                filename="emails.json",
                locator=email_id,
                title=f"{email_id}: {subject}",
                text=full,
                raw_excerpt=full,
                thread_id=thread_id,
                timestamp_utc=ts,
                metadata={
                    "email_id": email_id,
                    "thread_id": thread_id,
                    "sender": sender,
                    "recipients": item.get("recipients", []),
                    "cc": item.get("cc", []),
                    "subject": subject,
                    "attachments": item.get("attachments", []),
                },
            )
        )
    return records


def parse_slack() -> list[ChunkRecord]:
    msgs_file = SLACK_DIR / "messages.json"
    users_file = SLACK_DIR / "users.json"
    channels_file = SLACK_DIR / "channels.json"
    if not msgs_file.exists():
        return []

    messages = json.loads(msgs_file.read_text(encoding="utf-8"))
    users_list = json.loads(users_file.read_text(encoding="utf-8")) if users_file.exists() else []
    channels_list = json.loads(channels_file.read_text(encoding="utf-8")) if channels_file.exists() else []

    users_by_id = {u.get("user_id"): u for u in users_list}
    channels_by_id = {c.get("channel_id"): c for c in channels_list}

    records: list[ChunkRecord] = []
    for m in messages:
        msg_id = m["message_id"]
        channel_id = m.get("channel_id", "")
        channel_name = m.get("channel_name") or f"#{channels_by_id.get(channel_id, {}).get('name', channel_id)}"
        thread_ts = m.get("thread_ts", "")
        thread_key = f"{channel_id}:{thread_ts}" if thread_ts else ""
        user_id = m.get("user_id", "")
        emp_id = m.get("emp_id", "")
        user_info = users_by_id.get(user_id, {})
        display_name = user_info.get("name") or user_info.get("display_name") or user_id
        role = user_info.get("role", "")
        ts = m.get("timestamp_utc", "")
        text_body = m.get("text", "").strip()
        citation = f"[SLACK: {msg_id}]"

        who = f"{display_name} ({emp_id}" + (f", {role}" if role else "") + ")"
        formatted = (
            f"Slack ID: {msg_id} | Channel: {channel_name} | Thread: {thread_key} | Time: {ts} | Citation: {citation}\n"
            f"Author: {who}\n"
            f"Message: {text_body}"
        )
        records.append(
            ChunkRecord(
                chunk_id=f"slack::{msg_id}",
                citation=citation,
                source_type="slack",
                filename="messages.json",
                locator=msg_id,
                title=f"{msg_id} in {channel_name} by {display_name}",
                text=formatted,
                raw_excerpt=formatted,
                thread_id=thread_key,
                timestamp_utc=ts,
                metadata={
                    "message_id": msg_id,
                    "channel_id": channel_id,
                    "channel_name": channel_name,
                    "thread_ts": thread_ts,
                    "emp_id": emp_id,
                    "user_id": user_id,
                    "author_name": display_name,
                    "is_thread_reply": m.get("is_thread_reply", False),
                },
            )
        )
    return records


def parse_all_sources() -> list[ChunkRecord]:
    return parse_all_documents() + parse_emails() + parse_slack()
