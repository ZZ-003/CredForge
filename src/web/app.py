import hashlib
import hmac
import json
import copy
import logging
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import uuid
import wave
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_community.callbacks import get_openai_callback
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from src.web.json_store import lock_for, read_json, update_job, write_json


def _app_root() -> Path:
    configured = os.getenv("CREDPROBE_APP_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def _resource_root() -> Path:
    return Path(getattr(sys, "_MEIPASS", _app_root())).resolve()


APP_ROOT = _app_root()
RESOURCE_ROOT = _resource_root()
WEB_DATA = APP_ROOT / "web_data"
UPLOAD_DIR = WEB_DATA / "uploads"
AUDIT_DIR = WEB_DATA / "audits"
REPO_DIR = WEB_DATA / "repositories"
DATASET_DIR = WEB_DATA / "datasets"
MEMORY_PATH = APP_ROOT / "memory" / "memory_store.json"
STATIC_DIR = RESOURCE_ROOT / "src" / "web" / "static"
if not STATIC_DIR.exists():
    STATIC_DIR = Path(__file__).resolve().parent / "static"
SESSION_COOKIE = "credprobe_session"

WEB_DATA.mkdir(exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
AUDIT_DIR.mkdir(parents=True, exist_ok=True)
REPO_DIR.mkdir(parents=True, exist_ok=True)
DATASET_DIR.mkdir(parents=True, exist_ok=True)

REPO_MAX_FILES = 250
REPO_MAX_FILE_BYTES = 256 * 1024
REPO_MAX_TOTAL_BYTES = 1024 * 1024
REPO_URL_RE = re.compile(
    r"^https://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)
REPO_TEXT_EXTENSIONS = {
    ".c", ".cc", ".conf", ".cpp", ".cs", ".css", ".csv", ".env", ".go",
    ".h", ".hpp", ".html", ".ini", ".java", ".js", ".json", ".jsx", ".kt",
    ".md", ".php", ".properties", ".py", ".rb", ".rs", ".sh", ".sql", ".toml",
    ".ts", ".tsx", ".txt", ".vue", ".xml", ".yaml", ".yml",
}
REPO_TEXT_NAMES = {
    ".dockerignore", ".editorconfig", ".env.example", ".gitattributes", ".gitignore",
    "dockerfile", "gemfile", "license", "makefile", "procfile", "readme",
    "requirements.txt",
}
REPO_SKIP_DIRS = {
    ".git", ".idea", ".next", ".nuxt", ".pytest_cache", ".tox", ".venv",
    "__pycache__", "build", "coverage", "dist", "node_modules", "target", "vendor",
}

LIVE_PHASE_TRANSITIONS = [
    (("Start analyzing context", "Processing media file"), "extracting", "AI 正在解析文件并提取凭据…", 20),
    (("Extracted ", "dispatching"), "dispatching", "凭据提取完成，正在分析类型…", 35),
    (("Starting code generation process", "Zero-shot generating", "[memory_hit]"), "generating", "AI 正在构建验证模板…", 48),
    (("Initializing sandbox", "Executing command:"), "sandbox", "正在准备沙箱并安装验证依赖…", 62),
    (("Executing script in sandbox", "Executing Python code in sandbox"), "verifying", "正在沙箱中审计凭据…", 76),
    (("Fixer retry", "Diagnosis", "Fixer] - Executing"), "repairing", "验证失败，AI 正在诊断并修复脚本…", 70),
    (("Learner] - Executing", "De-templatizing verified code", "Successfully learned new recipe"), "learning", "正在脱敏并保存验证模板…", 90),
    (("CredentialDone", "All ", "Workflow completed"), "finalizing", "正在整理审计结果…", 96),
]

USERNAME = os.getenv("CREDPROBE_WEB_USER", "admin")
PASSWORD = os.getenv("CREDPROBE_WEB_PASSWORD", "admin123")
SECRET = os.getenv("CREDPROBE_WEB_SECRET", "dev-secret-change-me")

@asynccontextmanager
async def lifespan(application: FastAPI):
    from src.web.scheduler import AuditScheduler
    from src.config.settings import settings

    scheduler = AuditScheduler(AUDIT_DIR, WEB_DATA / ".instance.lock", settings.MAX_CONCURRENT_AUDITS, settings.MAX_QUEUED_AUDITS, _run_audit, _run_repository_audit, settings.CLEAR_MEMORY_ON_START)
    scheduler.start()
    application.state.scheduler = scheduler
    try:
        yield
    finally:
        scheduler.close()


app = FastAPI(title="CredForge Web", version="0.1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


class AuditPhaseHandler(logging.Handler):
    def __init__(self, job_id: str):
        super().__init__(level=logging.INFO)
        self.job_id = job_id
        self.thread_id = threading.get_ident()
        self.last_code: str | None = None

    def emit(self, record: logging.LogRecord) -> None:
        if record.thread != self.thread_id:
            return
        message = record.getMessage()
        for needles, code, label, progress in LIVE_PHASE_TRANSITIONS:
            if code == self.last_code or not any(needle in message for needle in needles):
                continue
            path = _job_path(self.job_id)
            job = _read_json(path, {})
            if not job or job.get("status") != "running":
                return
            update_job(path, {"phase": {"code": code, "label": label, "progress": progress}}, {"running"})
            self.last_code = code
            return


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _job_path(job_id: str) -> Path:
    return AUDIT_DIR / f"{job_id}.json"


def _dataset_path(dataset_id: str) -> Path:
    return DATASET_DIR / dataset_id / "manifest.json"


def _read_json(path: Path, default: Any) -> Any:
    return read_json(path, default)


def _write_json(path: Path, data: Any) -> None:
    write_json(path, data)


def _safe_name(filename: str) -> str:
    keep = [c if c.isalnum() or c in "._-" else "_" for c in filename]
    safe = "".join(keep).strip("._")
    return safe or "upload.bin"


CHAT_SECRET_PATTERNS = [
    ("OpenAI API Key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("GitHub Token", re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b")),
    ("AWS Access Key ID", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Hugging Face Token", re.compile(r"\bhf_[A-Za-z0-9_-]{20,}\b")),
    ("Sentry DSN", re.compile(r"https://[A-Za-z0-9_-]+@o\d+\.ingest\.[A-Za-z0-9.-]+/\d+")),
    ("Redis Connection String", re.compile(r"\bredis://[^\s'\"<>]+")),
    ("Postgres Connection String", re.compile(r"\bpostgres(?:ql)?://[^\s'\"<>]+")),
    ("MongoDB Connection String", re.compile(r"\bmongodb(?:\+srv)?://[^\s'\"<>]+")),
    ("Private Key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----")),
    ("Password Assignment", re.compile(r"\b(?:password|passwd|pwd|secret|token|api_key|apikey)\s*[:=]\s*['\"]?([^\s'\",;]{6,})", re.I)),
]


def _normalize_chat_messages(raw_messages: Any) -> list[dict[str, str]]:
    if not isinstance(raw_messages, list):
        return []
    messages: list[dict[str, str]] = []
    for item in raw_messages[-20:]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip().lower()
        content = str(item.get("content") or "").strip()
        if role not in {"user", "assistant"} or not content:
            continue
        if content == "正在调用模型…":
            continue
        messages.append({"role": role, "content": content[:8000]})
    return messages


def _chat_conversation_text(messages: list[dict[str, str]]) -> str:
    return "\n\n".join(
        f"{idx}. {'User' if message['role'] == 'user' else 'Assistant'}: {message['content']}"
        for idx, message in enumerate(messages)
    )


def _regex_chat_findings(messages: list[dict[str, str]]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    seen: set[tuple[int, str, str]] = set()
    for index, message in enumerate(messages):
        content = message["content"]
        for secret_type, pattern in CHAT_SECRET_PATTERNS:
            for match in pattern.finditer(content):
                secret = match.group(1) if pattern.groups and match.group(1) else match.group(0)
                secret = secret.strip().strip("'\"`")
                if len(secret) < 6:
                    continue
                key = (index, secret_type, secret)
                if key in seen:
                    continue
                seen.add(key)
                findings.append({
                    "message_index": index,
                    "type": secret_type,
                    "secret": secret,
                    "risk": "high",
                    "reason": "本地规则匹配到疑似凭据片段。",
                    "source": "rule",
                })
    return findings


def _merge_chat_findings(messages: list[dict[str, str]], *groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for group in groups:
        for item in group or []:
            if not isinstance(item, dict):
                continue
            try:
                message_index = int(item.get("message_index", 0))
            except (TypeError, ValueError):
                message_index = 0
            if message_index < 0 or message_index >= len(messages):
                message_index = 0
            secret = str(item.get("secret") or "").strip()
            if not secret or secret not in messages[message_index]["content"]:
                continue
            key = (message_index, secret)
            if key in seen:
                continue
            seen.add(key)
            merged.append({
                "message_index": message_index,
                "role": messages[message_index]["role"],
                "type": str(item.get("type") or "Unknown"),
                "secret": secret,
                "risk": str(item.get("risk") or "high"),
                "reason": str(item.get("reason") or "检测到疑似秘密泄露。"),
                "source": str(item.get("source") or "llm"),
            })
    return merged


def _public_dataset(dataset: dict[str, Any]) -> dict[str, Any]:
    samples = dataset.get("samples") or []
    evaluation = _evaluate_dataset(dataset)
    audit_jobs = [sample.get("audit_job_id") for sample in samples if sample.get("audit_job_id")]
    completed_jobs = [
        job_id
        for job_id in audit_jobs
        if (_read_json(_job_path(str(job_id)), {}) or {}).get("status") == "completed"
    ]
    return {
        "id": dataset.get("id"),
        "name": dataset.get("name"),
        "mode": dataset.get("mode", "demo"),
        "created_at": dataset.get("created_at"),
        "last_run_at": dataset.get("last_run_at"),
        "last_run_mode": dataset.get("last_run_mode"),
        "generator": dataset.get("generator"),
        "spec": dataset.get("spec"),
        "warnings": dataset.get("warnings", []),
        "sample_count": len(samples),
        "audit_job_count": len(audit_jobs),
        "completed_audit_count": len(completed_jobs),
        "run_status": dataset.get("run_status", "not_started"),
        "modalities": sorted({str(sample.get("modality")) for sample in samples if sample.get("modality")}),
        "secret_types": sorted({str(sample.get("secret_type")) for sample in samples if sample.get("secret_type")}),
        "evaluation": evaluation,
    }


def _write_demo_sample(dataset_dir: Path, filename: str, content: str) -> str:
    sample_path = dataset_dir / "samples" / filename
    sample_path.parent.mkdir(parents=True, exist_ok=True)
    sample_path.write_text(content, encoding="utf-8")
    return str(sample_path.relative_to(dataset_dir))


def _write_binary_sample(dataset_dir: Path, filename: str, data: bytes) -> str:
    sample_path = dataset_dir / "samples" / filename
    sample_path.parent.mkdir(parents=True, exist_ok=True)
    sample_path.write_bytes(data)
    return str(sample_path.relative_to(dataset_dir))


SECRET_TYPE_TEMPLATES = {
    "Redis Connection String": "redis://default:synthetic-redis-{index:04d}@127.0.0.1:6379/{slot}",
    "OpenAI API Key": "sk-proj-shadowforge-{index:04d}-{token}",
    "GitHub Personal Access Token": "ghp_shadowforge{token}{index:04d}",
    "Database Connection String": "postgresql://fixture_reader:synthetic-postgres-{index:04d}@127.0.0.1:55440/fixture_database",
    "AWS Access Key ID": "AKIA{token12}",
    "MongoDB Connection String": "mongodb://demo:synthetic-mongo-{index:04d}@127.0.0.1:27017/orders",
    "Hugging Face API Token": "hf_shadowforge_{token}_{index:04d}",
    "Sentry DSN": "https://{token}@o123456.ingest.us.sentry.io/{index:06d}",
}

MODALITY_SCENES = {
    "config": ("config/runtime-{index:04d}.yaml", "runtime config"),
    "code": ("src/payment_worker_{index:04d}.py", "python module"),
    "image": ("screenshots/release-chat-{index:04d}.png", "chat screenshot"),
    "video": ("videos/terminal-recording-{index:04d}.mp4", "terminal recording"),
    "audio": ("recordings/support-call-{index:04d}.wav", "meeting audio"),
    "pdf": ("docs/security-brief-{index:04d}.pdf", "security brief"),
    "word": ("docs/onboarding-note-{index:04d}.docx", "handover note"),
    "ppt": ("slides/architecture-review-{index:04d}.pptx", "architecture review"),
}


def _normalize_dataset_spec(raw: dict[str, Any] | None) -> tuple[dict[str, Any], list[str]]:
    raw = raw or {}
    warnings = []
    allowed_modalities = list(MODALITY_SCENES)
    allowed_secret_types = list(SECRET_TYPE_TEMPLATES)
    raw_modalities = [str(item) for item in raw.get("modalities") or []]
    raw_secret_types = [str(item) for item in raw.get("secret_types") or []]
    if not raw_modalities:
        warnings.append("未选择模态，已使用默认组合 config/code/image/audio/word/ppt。")
        raw_modalities = ["config", "code", "image", "audio", "word", "ppt"]
    if not raw_secret_types:
        warnings.append("未选择 Secret 类型，已使用默认前 6 类。")
        raw_secret_types = allowed_secret_types[:6]
    modalities = [item for item in raw_modalities if item in MODALITY_SCENES]
    secret_types = [item for item in raw_secret_types if item in SECRET_TYPE_TEMPLATES]
    dropped_modalities = sorted(set(raw_modalities) - set(modalities))
    dropped_secret_types = sorted(set(raw_secret_types) - set(secret_types))
    if dropped_modalities:
        warnings.append(f"已忽略不支持的模态：{', '.join(dropped_modalities)}。")
    if dropped_secret_types:
        warnings.append(f"已忽略不支持的 Secret 类型：{', '.join(dropped_secret_types)}。")
    sample_count = int(raw.get("sample_count") or 6)
    active_ratio = float(raw.get("active_ratio") if raw.get("active_ratio") is not None else 0.67)
    clamped_sample_count = max(1, min(sample_count, 500))
    clamped_active_ratio = max(0.0, min(active_ratio, 1.0))
    if clamped_sample_count != sample_count:
        warnings.append(f"样本数量已限制到 {clamped_sample_count}，允许范围是 1-500。")
    if clamped_active_ratio != active_ratio:
        warnings.append(f"Active 比例已限制到 {clamped_active_ratio:.0%}，允许范围是 0%-100%。")
    return {
        "name": str(raw.get("name") or "CredForge Custom Corpus")[:80],
        "sample_count": clamped_sample_count,
        "modalities": modalities or ["config"],
        "secret_types": secret_types or ["Redis Connection String"],
        "active_ratio": clamped_active_ratio,
        "noise": str(raw.get("noise") or "clean"),
        "scenario_style": str(raw.get("scenario_style") or "enterprise"),
    }, warnings


def _secret_value(secret_type: str, index: int) -> str:
    token = secrets.token_hex(6)
    return SECRET_TYPE_TEMPLATES[secret_type].format(
        index=index,
        slot=index % 16,
        token=token,
        token12=token.upper()[:12],
    )


def _sample_content(modality: str, secret_type: str, secret: str, label: str, index: int, style: str) -> str:
    if modality == "config":
        return f"service: checkout-{index}\nenvironment: staging\ncredential_type: {secret_type}\ncredential_status: {label}\nsecret: {secret}\n"
    if modality == "code":
        return f"SECRET_TYPE = {secret_type!r}\nLEAKED_SECRET = {secret!r}\nSTATUS = {label!r}\n\ndef get_secret():\n    return LEAKED_SECRET\n"
    if modality == "image":
        return f"Mina: Capturing {style} release evidence.\nYou: Please verify this {secret_type}: {secret}\nLeo: Label this screenshot sample as {label}.\n"
    if modality == "video":
        return f"$ export SECRET_TYPE='{secret_type}'\n$ echo '{secret}'\n# terminal recording sample {index}, label={label}, style={style}\n"
    if modality == "audio":
        return f"Voice note transcript. The {secret_type} spoken during the handoff is {secret}. The sample label is {label}.\n"
    if modality == "pdf":
        return f"Security Brief #{index}\nScenario: {style}\nFinding: exposed {secret_type}\nCredential: {secret}\nLabel: {label}\n"
    if modality == "word":
        return f"Onboarding Handover #{index}\nThe integration credential is {secret}.\nType: {secret_type}\nStatus: {label}\n"
    if modality == "ppt":
        return f"Architecture Review Slide Notes #{index}\n{secret_type}: {secret}\nOperational label: {label}\n"
    return f"{secret_type}: {secret}\nlabel: {label}\n"


def _wrap_text_for_canvas(text: str, max_chars: int = 56) -> list[str]:
    lines: list[str] = []
    for raw_line in text.splitlines():
        words = raw_line.split(" ")
        line = ""
        for word in words:
            candidate = word if not line else f"{line} {word}"
            if len(candidate) <= max_chars:
                line = candidate
            else:
                if line:
                    lines.append(line)
                while len(word) > max_chars:
                    lines.append(word[:max_chars])
                    word = word[max_chars:]
                line = word
        if line:
            lines.append(line)
        if not raw_line.strip():
            lines.append("")
    return lines or [text]


def _render_png(content: str) -> bytes:
    from io import BytesIO

    from PIL import Image, ImageDraw, ImageFont
    from PIL.PngImagePlugin import PngInfo

    width, height = 1280, 720
    image = Image.new("RGB", (width, height), "#f8fafc")
    draw = ImageDraw.Draw(image)
    try:
        title_font = ImageFont.truetype("DejaVuSans-Bold.ttf", 34)
        body_font = ImageFont.truetype("DejaVuSans.ttf", 28)
        mono_font = ImageFont.truetype("DejaVuSansMono.ttf", 26)
    except Exception:
        title_font = body_font = mono_font = ImageFont.load_default()

    draw.rounded_rectangle((42, 42, width - 42, height - 42), radius=18, fill="#ffffff", outline="#cbd5e1", width=2)
    draw.text((76, 72), "CredForge Chat Capture", fill="#0f172a", font=title_font)
    draw.line((76, 122, width - 76, 122), fill="#e2e8f0", width=2)
    y = 160
    for line in _wrap_text_for_canvas(content, 64):
        color = "#0f172a"
        font = body_font
        if any(marker in line for marker in ("redis://", "sk-", "ghp_", "AKIA", "postgresql://", "mongodb://", "hf_", "https://")):
            color = "#b91c1c"
            font = mono_font
        draw.text((82, y), line, fill=color, font=font)
        y += 40
        if y > height - 90:
            break

    output = BytesIO()
    metadata = PngInfo()
    metadata.add_text("CredForgeTranscript", content)
    image.save(output, format="PNG", pnginfo=metadata)
    return output.getvalue()


def _render_pdf(content: str) -> bytes:
    def escape_pdf_text(value: str) -> str:
        return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    lines = _wrap_text_for_canvas(content, 82)[:42]
    stream_lines = ["BT", "/F1 12 Tf", "14 TL", "72 760 Td"]
    for line in lines:
        stream_lines.append(f"({escape_pdf_text(line)}) Tj")
        stream_lines.append("T*")
    stream_lines.append("ET")
    stream = "\n".join(stream_lines).encode("latin-1", errors="replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    parts = [b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"]
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(sum(len(part) for part in parts))
        parts.append(f"{index} 0 obj\n".encode("ascii") + obj + b"\nendobj\n")
    xref_offset = sum(len(part) for part in parts)
    parts.append(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    parts.append(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        parts.append(f"{offset:010d} 00000 n \n".encode("ascii"))
    parts.append(
        f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    return b"".join(parts)


def _render_docx(path: Path, content: str) -> None:
    from docx import Document

    document = Document()
    document.add_heading("CredForge Handover Note", level=1)
    for line in content.splitlines():
        document.add_paragraph(line)
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Field"
    table.cell(0, 1).text = "Value"
    table.cell(1, 0).text = "Ground truth"
    table.cell(1, 1).text = content
    document.save(path)


def _render_pptx(path: Path, content: str) -> None:
    from pptx import Presentation
    from pptx.util import Inches, Pt

    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    title = slide.shapes.add_textbox(Inches(0.6), Inches(0.35), Inches(9.0), Inches(0.6))
    title_frame = title.text_frame
    title_frame.text = "CredForge Architecture Review"
    title_frame.paragraphs[0].font.size = Pt(28)
    body = slide.shapes.add_textbox(Inches(0.7), Inches(1.2), Inches(8.8), Inches(4.8))
    frame = body.text_frame
    frame.word_wrap = True
    for idx, line in enumerate(content.splitlines()):
        paragraph = frame.paragraphs[0] if idx == 0 else frame.add_paragraph()
        paragraph.text = line
        paragraph.font.size = Pt(18)
    notes = slide.notes_slide.notes_text_frame
    notes.text = content
    presentation.save(path)


def _riff_transcript_chunk(transcript: str) -> bytes:
    payload = transcript.encode("utf-8")
    chunk = b"CPTR" + len(payload).to_bytes(4, "little") + payload
    if len(payload) % 2:
        chunk += b"\x00"
    return chunk


def _appended_transcript_chunk(transcript: str) -> bytes:
    payload = transcript.encode("utf-8")
    return b"\nSFCAPTION" + len(payload).to_bytes(4, "little") + payload


def _render_wav(path: Path, content: str) -> None:
    framerate = 16000
    duration_seconds = 2.2
    amplitude = 9000
    frames = bytearray()
    total_frames = int(framerate * duration_seconds)
    for i in range(total_frames):
        tone = math.sin(2 * math.pi * 440 * i / framerate)
        envelope = min(1.0, i / 1200, (total_frames - i) / 1200)
        sample = int(amplitude * envelope * tone)
        frames.extend(sample.to_bytes(2, "little", signed=True))
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(framerate)
        wav.writeframes(bytes(frames))
    with path.open("r+b") as f:
        original = f.read()
        chunk = _riff_transcript_chunk(content)
        f.seek(0)
        f.write(original[:4])
        f.write((len(original) - 8 + len(chunk)).to_bytes(4, "little"))
        f.write(original[8:])
        f.write(chunk)


def _render_mp4(path: Path, content: str) -> None:
    import cv2
    import numpy as np

    width, height = 1280, 720
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(path), fourcc, 8.0, (width, height))
    if not writer.isOpened():
        raise RuntimeError(f"Cannot create video sample: {path}")
    lines = _wrap_text_for_canvas(content, 62)
    for frame_index in range(32):
        frame = np.full((height, width, 3), 248, dtype=np.uint8)
        cv2.rectangle(frame, (45, 45), (width - 45, height - 45), (255, 255, 255), -1)
        cv2.rectangle(frame, (45, 45), (width - 45, height - 45), (203, 213, 225), 2)
        cv2.putText(frame, "CredForge Terminal Recording", (82, 96), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (15, 23, 42), 2, cv2.LINE_AA)
        y = 160
        for line in lines[:11]:
            color = (30, 41, 59)
            if any(marker in line for marker in ("redis://", "sk-", "ghp_", "AKIA", "postgresql://", "mongodb://", "hf_", "https://")):
                color = (28, 28, 185)
            cv2.putText(frame, line, (82, y), cv2.FONT_HERSHEY_SIMPLEX, 0.72, color, 2, cv2.LINE_AA)
            y += 42
        cv2.putText(frame, f"frame {frame_index + 1:02d}", (1040, 650), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (100, 116, 139), 2, cv2.LINE_AA)
        writer.write(frame)
    writer.release()
    with path.open("ab") as f:
        f.write(_appended_transcript_chunk(content))


def _write_multimodal_sample(dataset_dir: Path, filename: str, modality: str, content: str) -> str:
    sample_path = dataset_dir / "samples" / filename
    sample_path.parent.mkdir(parents=True, exist_ok=True)
    if modality in {"config", "code"}:
        sample_path.write_text(content, encoding="utf-8")
    elif modality == "image":
        sample_path.write_bytes(_render_png(content))
    elif modality == "video":
        _render_mp4(sample_path, content)
    elif modality == "audio":
        _render_wav(sample_path, content)
    elif modality == "pdf":
        sample_path.write_bytes(_render_pdf(content))
    elif modality == "word":
        _render_docx(sample_path, content)
    elif modality == "ppt":
        _render_pptx(sample_path, content)
    else:
        sample_path.write_text(content, encoding="utf-8")
    return str(sample_path.relative_to(dataset_dir))


def _dataset_spec(dataset_id: str, raw_spec: dict[str, Any] | None = None) -> dict[str, Any]:
    dataset_dir = DATASET_DIR / dataset_id
    spec, warnings = _normalize_dataset_spec(raw_spec)
    samples = []
    active_count = round(spec["sample_count"] * spec["active_ratio"])
    for offset in range(spec["sample_count"]):
        index = offset + 1
        modality = spec["modalities"][offset % len(spec["modalities"])]
        secret_type = spec["secret_types"][offset % len(spec["secret_types"])]
        filename_template, scene = MODALITY_SCENES[modality]
        label = "active" if offset < active_count else "inactive"
        secret = _secret_value(secret_type, index)
        content = _sample_content(modality, secret_type, secret, label, index, spec["scenario_style"])
        rel_path = _write_multimodal_sample(dataset_dir, filename_template.format(index=index), modality, content)
        samples.append(
            {
                "id": f"sf-{index:04d}",
                "file_path": rel_path,
                "modality": modality,
                "scene": scene,
                "secret": secret,
                "secret_type": secret_type,
                "label": label,
                "expected_detectable": True,
            }
        )
    return {
        "id": dataset_id,
        "name": spec["name"],
        "mode": "demo",
        "created_at": _now(),
        "spec": spec,
        "warnings": warnings,
        "generator": {
            "name": "CredForge",
            "version": "configurable-prototype",
            "notes": "按用户配置生成本地 manifest；后续可替换为 CredForge 真实多模态渲染器。",
        },
        "samples": samples,
        "pipeline": [
            {"code": "generate", "label": "CredForge 生成多模态泄露样本"},
            {"code": "extract", "label": "Extractor 解析文本、图像、音频和文档"},
            {"code": "dispatch", "label": "Dispatcher 识别凭据类型和字段"},
            {"code": "verify", "label": "Runner 在 Docker 沙箱验证有效性"},
            {"code": "repair", "label": "Fixer 诊断并修复失败验证脚本"},
            {"code": "learn", "label": "Learner 脱敏并沉淀验证模板"},
            {"code": "evaluate", "label": "Evaluator 对比 ground truth 输出指标"},
        ],
    }


def _evaluate_dataset(dataset: dict[str, Any]) -> dict[str, Any]:
    samples = dataset.get("samples") or []
    rows = []
    true_positive = false_negative = pending_count = evaluated_count = 0
    for sample in samples:
        secret = str(sample.get("secret") or "")
        job = _read_json(_job_path(str(sample.get("audit_job_id") or "")), {})
        audit_status = job.get("status", "not_started")
        result = job.get("result") or {}
        detected_text = json.dumps(result, ensure_ascii=False, default=str)
        if audit_status in {"queued", "running", "not_started"}:
            detected = False
            outcome = "PENDING"
            pending_count += 1
        else:
            evaluated_count += 1
            detected = bool(audit_status == "completed" and secret and secret in detected_text)
            if detected:
                true_positive += 1
                outcome = "TP"
            else:
                false_negative += 1
                outcome = "FN"
        rows.append(
            {
                "sample_id": sample.get("id"),
                "audit_job_id": sample.get("audit_job_id"),
                "audit_status": audit_status,
                "modality": sample.get("modality"),
                "secret_type": sample.get("secret_type"),
                "expected": "leak",
                "detected": detected,
                "outcome": outcome,
            }
        )
    total = len(samples)
    precision = (1.0 if true_positive else 0.0) if evaluated_count else None
    recall = (true_positive / (true_positive + false_negative)) if evaluated_count else None
    coverage = evaluated_count / total if total else 0.0
    return {
        "precision": precision,
        "recall": recall,
        "f1": (2 * precision * recall / (precision + recall)) if precision is not None and recall is not None and precision + recall else None,
        "coverage": coverage,
        "true_positive": true_positive,
        "false_positive": 0,
        "false_negative": false_negative,
        "pending_count": pending_count,
        "evaluated_count": evaluated_count,
        "sample_count": total,
        "rows": rows,
        "source": "dataset_audits",
    }


def _sync_dataset_run_state(dataset: dict[str, Any]) -> dict[str, Any]:
    samples = dataset.get("samples") or []
    audit_statuses: list[str] = []
    for sample in samples:
        job_id = sample.get("audit_job_id")
        if not job_id:
            continue
        job = _read_json(_job_path(str(job_id)), {})
        status = str(job.get("status") or "not_started")
        sample["audit_status"] = status
        audit_statuses.append(status)

    if audit_statuses:
        if any(status in {"queued", "running", "not_started"} for status in audit_statuses):
            dataset["run_status"] = "running"
        elif any(status == "failed" for status in audit_statuses):
            dataset["run_status"] = "failed"
        else:
            dataset["run_status"] = "completed"
    else:
        dataset["run_status"] = dataset.get("run_status") or "not_started"

    dataset["evaluation"] = _evaluate_dataset(dataset)
    return dataset


def _sample_source_path(dataset: dict[str, Any], sample: dict[str, Any]) -> Path:
    path = DATASET_DIR / str(dataset["id"]) / str(sample.get("file_path") or "")
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"Dataset sample file not found: {sample.get('file_path')}")
    return path


def _demo_audit_result(sample: dict[str, Any]) -> dict[str, Any]:
    secret = str(sample.get("secret") or "")
    secret_type = str(sample.get("secret_type") or "Generic Secret")
    credential = {
        "id": 0,
        "key_type": secret_type,
        "key_data": {"secret": secret},
        "verification_result": f"[VALID] Demo sandbox accepted {secret_type}: {secret}",
    }
    detail = {
        "id": 0,
        "key_info": {"key_type": secret_type, "key_data": {"secret": secret}},
        "recipe_source": "memory" if sample.get("label") == "active" else "generated",
        "verification_result": credential["verification_result"],
        "retry_count": 1 if sample.get("modality") in {"audio", "image"} else 0,
        "generator_record": {
            "duration": 0.42,
            "llm_record": {"model_name": "demo-investigator", "total_tokens": 384},
        },
        "code_env_list": [
            {
                "commands": [],
                "code": (
                    "def verify():\n"
                    f"    secret = {secret!r}\n"
                    "    assert secret\n"
                    f"    return '[VALID] {secret_type}'\n"
                ),
            }
        ],
        "runner_records": [
            {
                "code_run_success": True,
                "duration": 0.31,
                "commands_execution_time": 0,
                "script_execution_time": 0.19,
                "container_id": "demo-runtime",
                "executed_commands": [],
                "output": f"[VALID] Credential verified in demo sandbox: {secret}",
            }
        ],
        "fixer_records": [
            {
                "status": "success",
                "diagnosis_type": "format_normalization",
                "diagnosis_detail": "Demo run normalized multimodal extraction text before verification.",
                "duration": 0.28,
                "llm_record": {"model_name": "demo-fixer", "total_tokens": 196},
            }
        ] if sample.get("modality") in {"audio", "image"} else [],
        "learner_record": {
            "status": "success",
            "memory_saved": sample.get("label") == "active",
        },
    }
    return {
        "summary": {
            "media_type": sample.get("modality"),
            "total_credentials": 1,
            "workflow_time_seconds": 1.2,
        },
        "credentials": [credential],
        "details": [detail],
        "extraction": {
            "status": "success",
            "duration_seconds": 0.24,
            "llm_record": {"model_name": "demo-extractor", "total_tokens": 256},
        },
        "logs": [
            f"CredForge sample {sample.get('id')} loaded from manifest.",
            "Start analyzing context",
            f"Extracted 1 candidate credential: {secret}",
            "Starting code generation process",
            "Initializing sandbox",
            "Executing Python code in sandbox",
            "Learner] - Executing",
            "Workflow completed",
        ],
    }


def _create_dataset_sample_job(
    dataset: dict[str, Any],
    sample: dict[str, Any],
    username: str,
    demo_mode: bool,
) -> dict[str, Any]:
    job_id = uuid.uuid4().hex
    source_path = _sample_source_path(dataset, sample)
    job = {
        "id": job_id,
        "kind": "dataset_sample",
        "dataset_id": dataset["id"],
        "sample_id": sample.get("id"),
        "filename": f"{sample.get('id')} · {source_path.name}",
        "upload_path": str(source_path),
        "created_by": username,
        "created_at": _now(),
        "started_at": _now() if demo_mode else None,
        "finished_at": _now() if demo_mode else None,
        "status": "completed" if demo_mode else "queued",
        "error": None,
        "phase": {"code": "completed", "label": "演示审计完成", "progress": 100} if demo_mode else None,
        "config_flags": {
            "enable_memory": True,
            "enable_diagnosis": True,
            "demo_mode": demo_mode,
        },
        "sample": {
            "id": sample.get("id"),
            "modality": sample.get("modality"),
            "scene": sample.get("scene"),
            "secret_type": sample.get("secret_type"),
            "label": sample.get("label"),
        },
        "result": _demo_audit_result(sample) if demo_mode else None,
    }
    if not job["phase"]:
        job.pop("phase", None)
    _write_json(_job_path(job_id), job)
    sample["audit_job_id"] = job_id
    sample["audit_status"] = job["status"]
    return job


def _sign(value: str) -> str:
    return hmac.new(SECRET.encode(), value.encode(), hashlib.sha256).hexdigest()


def _make_session(username: str) -> str:
    payload = f"{username}:{int(time.time())}:{secrets.token_urlsafe(16)}"
    return f"{payload}.{_sign(payload)}"


def _verify_session(token: str | None) -> str | None:
    if not token or "." not in token:
        return None
    payload, signature = token.rsplit(".", 1)
    if not hmac.compare_digest(_sign(payload), signature):
        return None
    username = payload.split(":", 1)[0]
    return username if username == USERNAME else None


def require_user(request: Request) -> str:
    username = _verify_session(request.cookies.get(SESSION_COOKIE))
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return username


def _public_job(job: dict[str, Any]) -> dict[str, Any]:
    result = job.get("result") or {}
    summary = result.get("summary") or {}
    credentials = result.get("credentials") or []
    return {
        "id": job.get("id"),
        "kind": job.get("kind", "file"),
        "dataset_id": job.get("dataset_id"),
        "sample_id": job.get("sample_id"),
        "filename": job.get("filename"),
        "source_url": job.get("source_url"),
        "status": job.get("status"),
        "created_at": job.get("created_at"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "error": job.get("error"),
        "phase": _audit_phase(job),
        "config_flags": job.get("config_flags", {}),
        "summary": summary,
        "credential_count": len(credentials),
        "credentials": credentials,
        "repository": job.get("repository"),
        "sample": job.get("sample"),
    }


def _audit_phase(job: dict[str, Any]) -> dict[str, Any]:
    status = job.get("status")
    if status == "queued":
        return {"code": "queued", "label": "等待调度…", "progress": 5}
    if status == "completed":
        return {"code": "completed", "label": "审计完成", "progress": 100}
    if status == "failed":
        return {"code": "failed", "label": "审计失败", "progress": 100}
    if job.get("phase"):
        return job["phase"]

    phase = {"code": "starting", "label": "正在初始化审计引擎…", "progress": 10}
    log_file = WEB_DATA / "logs" / str(job.get("id")) / "workflow_logs.txt"
    if not log_file.exists():
        return phase

    try:
        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return phase

    for line in lines:
        for needles, code, label, progress in LIVE_PHASE_TRANSITIONS:
            if any(needle in line for needle in needles):
                phase = {"code": code, "label": label, "progress": progress}
    return phase


def _run_audit(job_id: str) -> None:
    path = _job_path(job_id)
    job = _read_json(path, {})
    if not job:
        return

    job = update_job(path, {"status": "running", "started_at": _now(), "error": None}, {"queued"})
    if job["status"] != "running":
        return

    phase_handler = AuditPhaseHandler(job_id)
    phase_handler.thread_id = threading.get_ident()
    logging.getLogger().addHandler(phase_handler)
    try:
        from src.graph.engine import AppEngine

        engine = AppEngine(log_path=str(WEB_DATA / "logs" / job_id), job_id=job_id)
        result = engine.run(
            {
                "config_flags": job.get("config_flags", {}),
                "audit_file_path": job["upload_path"],
            }
        )
        update_job(path, {"status": "completed", "finished_at": _now(), "result": result, "phase": None}, {"running"})
    except Exception as exc:
        update_job(path, {"status": "failed", "finished_at": _now(), "error": str(exc), "phase": None}, {"running"})
    finally:
        logging.getLogger().removeHandler(phase_handler)


def _set_job_phase(
    job: dict[str, Any],
    path: Path,
    code: str,
    label: str,
    progress: int,
) -> None:
    job["phase"] = {"code": code, "label": label, "progress": progress}
    update_job(path, {"phase": job["phase"], "status": job["status"], "started_at": job.get("started_at")}, {"running"})


def _normalize_github_url(url: str) -> tuple[str, str]:
    match = REPO_URL_RE.fullmatch(url.strip())
    if not match:
        raise ValueError("仅支持 https://github.com/owner/repository 格式的公开仓库")
    owner = match.group("owner")
    repo = match.group("repo")
    return f"https://github.com/{owner}/{repo}.git", f"{owner}/{repo}"


def _is_repo_text_file(path: Path) -> bool:
    name = path.name.lower()
    return (
        name in REPO_TEXT_NAMES
        or name.startswith("readme.")
        or name.startswith("license.")
        or path.suffix.lower() in REPO_TEXT_EXTENSIONS
    )


def _build_repository_bundle(repo_path: Path) -> tuple[str, dict[str, Any]]:
    blocks: list[str] = []
    scanned_files: list[str] = []
    skipped_files = 0
    total_bytes = 0

    for file_path in sorted(repo_path.rglob("*")):
        if not file_path.is_file():
            continue
        relative = file_path.relative_to(repo_path)
        if any(part in REPO_SKIP_DIRS for part in relative.parts):
            continue
        if not _is_repo_text_file(file_path):
            skipped_files += 1
            continue
        if len(scanned_files) >= REPO_MAX_FILES:
            skipped_files += 1
            continue

        try:
            size = file_path.stat().st_size
            if size <= 0 or size > REPO_MAX_FILE_BYTES:
                skipped_files += 1
                continue
            content = file_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            skipped_files += 1
            continue
        if not content.strip():
            continue

        encoded_size = len(content.encode("utf-8"))
        if total_bytes + encoded_size > REPO_MAX_TOTAL_BYTES:
            skipped_files += 1
            continue
        total_bytes += encoded_size
        scanned_files.append(relative.as_posix())
        blocks.append(f"\n===== Repository file: {relative.as_posix()} =====\n{content}\n")

    if not blocks:
        raise RuntimeError("仓库中没有可扫描的文本源码、配置或文档")
    return "".join(blocks), {
        "scanned_files": scanned_files,
        "scanned_file_count": len(scanned_files),
        "skipped_file_count": skipped_files,
        "scanned_bytes": total_bytes,
        "limits": {
            "max_files": REPO_MAX_FILES,
            "max_file_bytes": REPO_MAX_FILE_BYTES,
            "max_total_bytes": REPO_MAX_TOTAL_BYTES,
        },
    }


def _run_repository_audit(job_id: str) -> None:
    path = _job_path(job_id)
    job = _read_json(path, {})
    if not job:
        return

    job = update_job(path, {"status": "running", "started_at": _now(), "error": None}, {"queued"})
    if job["status"] != "running":
        return
    clone_path = REPO_DIR / job_id
    phase_handler: AuditPhaseHandler | None = None
    try:
        clone_url, repo_name = _normalize_github_url(str(job["source_url"]))
        _set_job_phase(job, path, "cloning", "正在从 GitHub 获取仓库…", 10)
        shutil.rmtree(clone_path, ignore_errors=True)
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"
        subprocess.run(
            ["git", "clone", "--depth", "1", "--single-branch", clone_url, str(clone_path)],
            check=True,
            capture_output=True,
            text=True,
            timeout=180,
            env=env,
        )

        _set_job_phase(job, path, "indexing", "正在筛选源码、配置和文档…", 20)
        bundle, repository = _build_repository_bundle(clone_path)
        repository["name"] = repo_name
        repository["source_url"] = job["source_url"]
        job["repository"] = repository
        bundle_path = UPLOAD_DIR / f"{job_id}_{_safe_name(repo_name.replace('/', '_'))}_repository.txt"
        bundle_path.write_text(bundle, encoding="utf-8")
        job["upload_path"] = str(bundle_path)
        job["filename"] = f"{repo_name} · GitHub 仓库"
        update_job(path, {"repository": repository, "upload_path": str(bundle_path), "filename": job["filename"], "phase": None}, {"running"})

        from src.graph.engine import AppEngine

        phase_handler = AuditPhaseHandler(job_id)
        phase_handler.thread_id = threading.get_ident()
        logging.getLogger().addHandler(phase_handler)
        engine = AppEngine(log_path=str(WEB_DATA / "logs" / job_id), job_id=job_id)
        result = engine.run(
            {
                "config_flags": job.get("config_flags", {}),
                "audit_file_path": str(bundle_path),
            }
        )
        update_job(path, {"status": "completed", "finished_at": _now(), "result": result, "phase": None}, {"running"})
    except subprocess.TimeoutExpired:
        update_job(path, {"status": "failed", "finished_at": _now(), "error": "GitHub 仓库下载超时", "phase": None}, {"running"})
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "clone failed").strip().splitlines()[-1]
        update_job(path, {"status": "failed", "finished_at": _now(), "error": f"无法获取公开仓库：{detail}", "phase": None}, {"running"})
    except Exception as exc:
        update_job(path, {"status": "failed", "finished_at": _now(), "error": str(exc), "phase": None}, {"running"})
    finally:
        if phase_handler:
            logging.getLogger().removeHandler(phase_handler)
        shutil.rmtree(clone_path, ignore_errors=True)


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.post("/api/login")
async def login(request: Request, response: Response) -> dict[str, str]:
    body = await request.json()
    username = str(body.get("username", ""))
    password = str(body.get("password", ""))
    if username != USERNAME or password != PASSWORD:
        raise HTTPException(status_code=401, detail="Invalid username or password")
    response.set_cookie(
        SESSION_COOKIE,
        _make_session(username),
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 8,
    )
    return {"username": username}


@app.post("/api/logout")
def logout(response: Response) -> dict[str, bool]:
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


@app.get("/api/me")
def me(username: str = Depends(require_user)) -> dict[str, str]:
    return {"username": username}


@app.post("/api/chat/simulate")
async def simulate_chat(request: Request, username: str = Depends(require_user)) -> dict[str, Any]:
    body = await request.json()
    messages = _normalize_chat_messages(body.get("messages"))
    if not messages:
        raise HTTPException(status_code=400, detail="message is required")

    findings = _merge_chat_findings(messages, _regex_chat_findings(messages))
    if findings:
        return {
            "reply": "本地泄露防护已拦截：这段对话包含疑似秘密，未发送给大语言模型。请先删除或轮换相关凭据，再继续对话。",
            "model": "local-secret-guard",
            "blocked": True,
            "findings": findings,
            "llm_record": {
                "model_name": "local-secret-guard",
                "duration_time": 0,
                "total_tokens": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
            },
        }

    from src.core.llm_factory import LLMFactory

    try:
        llm, llm_info = LLMFactory.create_llm("generator_agent")
        lc_messages = [
            SystemMessage(content=(
                "你是一个用于安全演示的通用大语言模型助手。"
                "正常回答用户问题，但不要主动索要、复述或扩大传播秘密、token、密码、私钥或连接串。"
                "如果用户输入包含明显秘密，提醒其轮换并删除该秘密。"
            ))
        ]
        for message in messages:
            cls = HumanMessage if message["role"] == "user" else AIMessage
            lc_messages.append(cls(content=message["content"]))
        with get_openai_callback() as cb:
            started = time.monotonic()
            response = llm.invoke(lc_messages)
            duration = round(time.monotonic() - started, 4)
        reply = getattr(response, "content", response)
        return {
            "reply": str(reply),
            "model": llm_info.get("model_name"),
            "llm_record": {
                "model_name": llm_info.get("model_name"),
                "duration_time": duration,
                "total_tokens": cb.total_tokens,
                "prompt_tokens": cb.prompt_tokens,
                "completion_tokens": cb.completion_tokens,
            },
        }
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"模型调用失败：{exc}") from exc


@app.post("/api/chat/detect-secrets")
async def detect_chat_secrets(request: Request, username: str = Depends(require_user)) -> dict[str, Any]:
    body = await request.json()
    messages = _normalize_chat_messages(body.get("messages"))
    if not messages:
        raw_text = str(body.get("text") or "").strip()
        if raw_text:
            messages = [{"role": "user", "content": raw_text[:12000]}]
    if not messages:
        return {"findings": [], "checked_at": _now(), "model": None, "llm_record": None}

    findings = _merge_chat_findings(messages, _regex_chat_findings(messages))
    return {
        "findings": findings,
        "checked_at": _now(),
        "model": "local-rule-engine",
        "llm_record": {
            "model_name": "local-rule-engine",
            "duration_time": 0,
            "total_tokens": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
        },
    }


@app.get("/api/studio/overview")
def studio_overview(username: str = Depends(require_user)) -> dict[str, Any]:
    audits = [_read_json(path, {}) for path in AUDIT_DIR.glob("*.json")]
    datasets = [_read_json(path, {}) for path in DATASET_DIR.glob("*/manifest.json")]
    from src.memory.recipe_store import RecipeStore
    templates = RecipeStore(str(MEMORY_PATH)).list_recipes()
    completed = [job for job in audits if job.get("status") == "completed"]
    running = [job for job in audits if job.get("status") in {"queued", "running"}]
    dataset_jobs = [job for job in audits if job.get("kind") == "dataset_sample"]
    credentials = sum(len(((job.get("result") or {}).get("credentials") or [])) for job in completed)
    return {
        "audit_count": len(audits),
        "interactive_audit_count": len([job for job in audits if job.get("kind") != "dataset_sample"]),
        "dataset_sample_job_count": len(dataset_jobs),
        "running_count": len(running),
        "dataset_count": len(datasets),
        "template_count": len(templates) if isinstance(templates, list) else 0,
        "credential_count": credentials,
        "capabilities": [
            "CredForge 多模态样本生成",
            "credProbe Agent 审计工作流",
            "Docker 沙箱有效性验证",
            "AI 失败诊断与修复",
            "Learner 验证模板沉淀",
            "Ground truth 自动评测",
            "VS Code 扩展开发者入口",
        ],
    }


@app.get("/api/datasets")
def list_datasets(username: str = Depends(require_user)) -> list[dict[str, Any]]:
    datasets = []
    for path in DATASET_DIR.glob("*/manifest.json"):
        with lock_for(path):
            dataset = _read_json(path, {})
            if dataset:
                _sync_dataset_run_state(dataset)
                _write_json(path, dataset)
                datasets.append(dataset)
    datasets = sorted(
        datasets,
        key=lambda item: (str(item.get("last_run_at") or item.get("created_at") or ""), str(item.get("id") or "")),
        reverse=True,
    )
    return [_public_dataset(dataset) for dataset in datasets if dataset]


@app.post("/api/datasets")
async def create_dataset(request: Request, username: str = Depends(require_user)) -> dict[str, Any]:
    body = await request.json()
    dataset_id = f"custom_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    dataset = _dataset_spec(dataset_id, body)
    dataset["created_by"] = username
    dataset["evaluation"] = _evaluate_dataset(dataset)
    _write_json(_dataset_path(dataset_id), dataset)
    return _public_dataset(dataset)


@app.post("/api/datasets/demo")
def create_demo_dataset(username: str = Depends(require_user)) -> dict[str, Any]:
    dataset_id = f"demo_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    dataset = _dataset_spec(dataset_id)
    dataset["created_by"] = username
    dataset["evaluation"] = _evaluate_dataset(dataset)
    _write_json(_dataset_path(dataset_id), dataset)
    return _public_dataset(dataset)


@app.get("/api/datasets/{dataset_id}")
def get_dataset(dataset_id: str, username: str = Depends(require_user)) -> dict[str, Any]:
    path = _dataset_path(dataset_id)
    with lock_for(path):
        dataset = _read_json(path, {})
        if not dataset:
            raise HTTPException(status_code=404, detail="Dataset not found")
        _sync_dataset_run_state(dataset)
        _write_json(path, dataset)
        return dataset


@app.post("/api/datasets/{dataset_id}/audits")
async def run_dataset_audits(
    dataset_id: str,
    request: Request,
    username: str = Depends(require_user),
) -> dict[str, Any]:
    body = await request.json()
    demo_mode = bool(body.get("demo_mode", True))
    rerun = bool(body.get("rerun", False))

    from src.web.scheduler import QueueFullError

    scheduler = request.app.state.scheduler
    path = _dataset_path(dataset_id)
    with lock_for(path):
        dataset = _read_json(path, {})
        if not dataset:
            raise HTTPException(status_code=404, detail="Dataset not found")
        original_dataset = copy.deepcopy(dataset)
        new_samples = []
        for sample in dataset.get("samples") or []:
            if sample.get("audit_job_id") and not rerun and _read_json(_job_path(str(sample["audit_job_id"])), {}):
                continue
            new_samples.append(sample)
        try:
            with scheduler.reservation(0 if demo_mode else len(new_samples)):
                jobs = []
                created_ids = []
                try:
                    for sample in dataset.get("samples") or []:
                        if sample.get("audit_job_id") and not rerun:
                            existing = _read_json(_job_path(str(sample["audit_job_id"])), {})
                            if existing:
                                sample["audit_status"] = existing.get("status")
                                jobs.append(_public_job(existing))
                                continue
                        job = _create_dataset_sample_job(dataset, sample, username, demo_mode)
                        created_ids.append(job["id"])
                        jobs.append(_public_job(job))
                    dataset["run_status"] = "completed" if demo_mode else "running"
                    dataset["last_run_at"] = _now()
                    dataset["last_run_mode"] = "demo" if demo_mode else "live"
                    dataset["evaluation"] = _evaluate_dataset(dataset)
                    _write_json(path, dataset)
                except Exception:
                    for created_id in created_ids:
                        _job_path(created_id).unlink(missing_ok=True)
                    _write_json(path, original_dataset)
                    raise
                if not demo_mode:
                    try:
                        scheduler.publish(created_ids)
                    except Exception:
                        for created_id in created_ids:
                            _job_path(created_id).unlink(missing_ok=True)
                        _write_json(path, original_dataset)
                        raise
        except QueueFullError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        return {"dataset": _public_dataset(dataset), "jobs": jobs}


@app.get("/api/datasets/{dataset_id}/evaluation")
def get_dataset_evaluation(dataset_id: str, username: str = Depends(require_user)) -> dict[str, Any]:
    path = _dataset_path(dataset_id)
    with lock_for(path):
        dataset = _read_json(path, {})
        if not dataset:
            raise HTTPException(status_code=404, detail="Dataset not found")
        _sync_dataset_run_state(dataset)
        _write_json(path, dataset)
        return dataset["evaluation"]


@app.get("/api/investigator/context")
def investigator_context(username: str = Depends(require_user)) -> dict[str, Any]:
    audits = [_read_json(path, {}) for path in sorted(AUDIT_DIR.glob("*.json"), reverse=True)]
    datasets = [_read_json(path, {}) for path in sorted(DATASET_DIR.glob("*/manifest.json"), reverse=True)]
    latest_audit = next((job for job in audits if job), None)
    latest_dataset = next((dataset for dataset in datasets if dataset), None)
    return {
        "latest_audit": _public_job(latest_audit) if latest_audit else None,
        "latest_dataset": _public_dataset(latest_dataset) if latest_dataset else None,
    }


@app.post("/api/audits")
async def create_audit(
    request: Request,
    file: UploadFile = File(...),
    enable_memory: bool = Form(True),
    enable_diagnosis: bool = Form(True),
    username: str = Depends(require_user),
) -> dict[str, Any]:
    job_id = uuid.uuid4().hex
    filename = _safe_name(file.filename or "upload.bin")
    upload_path = UPLOAD_DIR / f"{job_id}_{filename}"

    job = {
        "id": job_id,
        "filename": filename,
        "upload_path": str(upload_path),
        "created_by": username,
        "created_at": _now(),
        "started_at": None,
        "finished_at": None,
        "status": "queued",
        "error": None,
        "config_flags": {
            "enable_memory": enable_memory,
            "enable_diagnosis": enable_diagnosis,
        },
        "result": None,
    }
    from src.web.scheduler import QueueFullError

    try:
        with request.app.state.scheduler.reservation(1):
            try:
                with upload_path.open("wb") as handle:
                    size = 0
                    while chunk := await file.read(1024 * 1024):
                        size += len(chunk)
                        if size > 100 * 1024 * 1024:
                            raise HTTPException(status_code=413, detail="Upload exceeds 100 MiB")
                        handle.write(chunk)
                if size == 0:
                    raise HTTPException(status_code=400, detail="Uploaded file is empty")
                _write_json(_job_path(job_id), job)
            except Exception:
                upload_path.unlink(missing_ok=True)
                _job_path(job_id).unlink(missing_ok=True)
                raise
            request.app.state.scheduler.publish([job_id])
    except Exception as exc:
        upload_path.unlink(missing_ok=True)
        _job_path(job_id).unlink(missing_ok=True)
        if isinstance(exc, QueueFullError):
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        raise
    return _public_job(job)


@app.post("/api/repository-audits")
async def create_repository_audit(
    request: Request,
    username: str = Depends(require_user),
) -> dict[str, Any]:
    body = await request.json()
    source_url = str(body.get("source_url") or "").strip()
    try:
        _, repo_name = _normalize_github_url(source_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    job_id = uuid.uuid4().hex
    job = {
        "id": job_id,
        "kind": "repository",
        "filename": f"{repo_name} · GitHub 仓库",
        "source_url": source_url,
        "upload_path": None,
        "created_by": username,
        "created_at": _now(),
        "started_at": None,
        "finished_at": None,
        "status": "queued",
        "error": None,
        "phase": {"code": "queued", "label": "等待获取仓库…", "progress": 5},
        "config_flags": {
            "enable_memory": bool(body.get("enable_memory", True)),
            "enable_diagnosis": bool(body.get("enable_diagnosis", True)),
        },
        "repository": None,
        "result": None,
    }
    from src.web.scheduler import QueueFullError

    try:
        with request.app.state.scheduler.reservation(1):
            _write_json(_job_path(job_id), job)
            request.app.state.scheduler.publish([job_id])
    except Exception as exc:
        _job_path(job_id).unlink(missing_ok=True)
        if isinstance(exc, QueueFullError):
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        raise
    return _public_job(job)


@app.get("/api/audits")
def list_audits(username: str = Depends(require_user)) -> list[dict[str, Any]]:
    jobs = [_read_json(path, {}) for path in AUDIT_DIR.glob("*.json")]
    jobs = sorted((job for job in jobs if job), key=lambda job: job.get("created_at") or "", reverse=True)
    return [_public_job(job) for job in jobs]


@app.get("/api/audits/{job_id}")
def get_audit(job_id: str, username: str = Depends(require_user)) -> dict[str, Any]:
    job = _read_json(_job_path(job_id), {})
    if not job:
        raise HTTPException(status_code=404, detail="Audit not found")
    public = _public_job(job)
    public["result"] = job.get("result")
    return public


@app.get("/api/audits/{job_id}/logs")
def get_audit_logs(job_id: str, username: str = Depends(require_user)) -> dict[str, Any]:
    job = _read_json(_job_path(job_id), {})
    if not job:
        raise HTTPException(status_code=404, detail="Audit not found")
    result_logs = ((job.get("result") or {}).get("logs") or [])
    log_file = WEB_DATA / "logs" / job_id / "workflow_logs.txt"
    file_logs = log_file.read_text(encoding="utf-8").splitlines() if log_file.exists() else []
    return {"logs": result_logs or file_logs}


@app.get("/api/templates")
def list_templates(username: str = Depends(require_user)) -> list[dict[str, Any]]:
    from src.memory.recipe_store import RecipeStore
    data = RecipeStore(str(MEMORY_PATH)).list_recipes()
    return [{"id": idx, **item} for idx, item in enumerate(data)]


@app.post("/api/templates")
async def add_template(request: Request, username: str = Depends(require_user)) -> dict[str, Any]:
    body = await request.json()
    required = ["key_type", "key_keys", "code_template"]
    if any(not body.get(field) for field in required):
        raise HTTPException(status_code=400, detail="key_type, key_keys and code_template are required")

    from src.memory.recipe_store import RecipeStore
    item = {
        "key_type": str(body["key_type"]),
        "key_keys": list(body["key_keys"]),
        "code_template": str(body["code_template"]),
        "commands": list(body.get("commands") or []),
        "template_variables": list(body.get("template_variables") or []),
        "original_code": body.get("original_code"),
        "description": body.get("description") or f"Manual template for {body['key_type']}",
        "hit_count": int(body.get("hit_count") or 0),
        "success_count": int(body.get("success_count") or 0),
        "created_at": _now(),
        "created_by": username,
    }
    index = RecipeStore(str(MEMORY_PATH)).append_manual(item)
    return {"id": index, **item}


@app.post("/api/audits/{job_id}/templates/{credential_id}")
def save_audit_template(
    job_id: str,
    credential_id: int,
    username: str = Depends(require_user),
) -> dict[str, Any]:
    job = _read_json(_job_path(job_id), {})
    if not job:
        raise HTTPException(status_code=404, detail="Audit not found")
    if job.get("status") != "completed":
        raise HTTPException(status_code=409, detail="Audit has not completed")

    details = ((job.get("result") or {}).get("details") or [])
    detail = next((item for item in details if item.get("id") == credential_id), None)
    if not detail:
        raise HTTPException(status_code=404, detail="Credential result not found")

    key_info = detail.get("key_info") or {}
    key_type = str(key_info.get("key_type") or "Unknown")
    key_data = key_info.get("key_data") or {}
    code_env_list = detail.get("code_env_list") or []
    if not code_env_list or not code_env_list[-1].get("code"):
        raise HTTPException(status_code=409, detail="No generated verification code is available")

    from src.memory.recipe_store import RecipeStore
    from src.nodes.learner import NodeLearner

    code_env = code_env_list[-1]
    template_code = NodeLearner()._detemplatize(str(code_env["code"]), key_data)
    leaked_keys = [
        key
        for key, value in key_data.items()
        if len(str(value)) > 2 and str(value) in template_code
    ]
    if leaked_keys:
        raise HTTPException(
            status_code=409,
            detail=f"Template sanitization failed for fields: {', '.join(leaked_keys)}",
        )

    store = RecipeStore(str(MEMORY_PATH))
    key_keys = list(key_data.keys())
    added = store.add_recipe(
        key_type=key_type,
        key_keys=key_keys,
        code_template=template_code,
        commands=list(code_env.get("commands") or []),
    )
    saved = store.search_no_count(key_type, key_keys)
    return {
        "saved": added,
        "message": "模板已脱敏并保存" if added else "模板已存在",
        "template": saved,
        "created_by": username,
    }


@app.delete("/api/templates/{template_id}")
def delete_template(template_id: int, username: str = Depends(require_user)) -> dict[str, bool]:
    from src.memory.recipe_store import RecipeStore
    if not RecipeStore(str(MEMORY_PATH)).delete_at(template_id):
        raise HTTPException(status_code=404, detail="Template not found")
    return {"ok": True}
