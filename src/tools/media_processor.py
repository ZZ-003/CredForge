import base64
import json
import logging
import os
import sys
import threading

logger = logging.getLogger("MediaProcessor")
_local_media_semaphore = threading.BoundedSemaphore(1)


class GeminiMediaFallback:
    """当本地 OCR/ASR 不可用时，使用基于大语言模型的备用方案进行媒体内容提取。"""

    _instance = None

    @classmethod
    def get(cls):
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self):
        from src.config.settings import Settings

        cfg = Settings()
        self.base_url = cfg.MEDIA_BASE_URL
        self.api_key = cfg.MEDIA_API_KEY
        self.model = cfg.MEDIA_MODEL
        self.timeout = cfg.MEDIA_TIMEOUT
        self.jpeg_quality = cfg.MEDIA_JPEG_QUALITY
        self.ocr_prompt = cfg.OCR_PROMPT
        self.transcribe_prompt = cfg.TRANSCRIBE_PROMPT
        self.video_frame_interval = cfg.VIDEO_FRAME_INTERVAL
        self._client = None

    @property
    def client(self):
        if self._client is None:
            from openai import OpenAI

            self._client = OpenAI(
                base_url=self.base_url, api_key=self.api_key, timeout=self.timeout
            )
        return self._client

    @staticmethod
    def _mime_type(file_path: str) -> str:
        ext = file_path.lower().split(".")[-1]
        mime_map = {
            "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
            "bmp": "image/bmp", "webp": "image/webp",
            "mp3": "audio/mp3", "wav": "audio/wav", "m4a": "audio/m4a",
            "flac": "audio/flac", "ogg": "audio/ogg",
            "mp4": "video/mp4", "avi": "video/x-msvideo",
            "mov": "video/quicktime", "mkv": "video/x-matroska",
            "flv": "video/x-flv",
        }
        return mime_map.get(ext, "application/octet-stream")

    def extract_image(self, image_path: str) -> str | None:
        try:
            # 参考 https://docs.bailian.console.aliyun.com/zh/model-studio/qwen-image-edit-api
            data = base64.b64encode(open(image_path, "rb").read()).decode("utf-8")
            mime = self._mime_type(image_path)
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=[{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": self.ocr_prompt},
                        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}},
                    ],
                }],
            )
            text = resp.choices[0].message.content.strip()
            logger.info(f"Gemini image OCR fallback: {len(text)} chars")
            return text or None
        except Exception as e:
            logger.error(f"Gemini image fallback failed: {e}")
            return None

    def extract_audio(self, audio_path: str) -> str | None:
        try:
            # ChatGPT（OpenAI 兼容）的多模态音频输入只支持 wav / mp3
            ext = audio_path.lower().split(".")[-1]
            if ext not in ("wav", "mp3"):
                logger.error(
                    f"Unsupported audio format for input_audio: {audio_path} "
                    "(only wav/mp3 are supported)"
                )
                return None

            data = base64.b64encode(open(audio_path, "rb").read()).decode("utf-8")
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=[{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": self.transcribe_prompt},
                        {"type": "input_audio", "input_audio": {"data": data, "format": ext}},
                    ],
                }],
            )
            text = resp.choices[0].message.content.strip()
            logger.info(f"ChatGPT audio transcription fallback: {len(text)} chars")
            return text or None
        except Exception as e:
            logger.error(f"ChatGPT audio fallback failed: {e}")
            return None

    def extract_video(self, video_path: str) -> str | None:
        try:
            import cv2
            import tempfile

            cap = cv2.VideoCapture(video_path)
            if not cap.isOpened():
                return None
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            texts = []
            for idx in range(0, total, self.video_frame_interval):
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ret, frame = cap.read()
                if not ret:
                    break
                with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
                    cv2.imwrite(f.name, frame, [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_quality])
                    tmp_path = f.name
                try:
                    data = base64.b64encode(open(tmp_path, "rb").read()).decode("utf-8")
                    resp = self.client.chat.completions.create(
                        model=self.model,
                        messages=[{
                            "role": "user",
                            "content": [
                                {"type": "text", "text": self.ocr_prompt},
                                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}"}},
                            ],
                        }],
                    )
                    text = resp.choices[0].message.content.strip()
                    if text and text not in texts:
                        texts.append(f"[frame {idx}] {text}")
                finally:
                    os.remove(tmp_path)
            cap.release()
            result = "\n".join(texts) if texts else None
            logger.info(f"Gemini video fallback: {len(texts)} frames extracted")
            return result
        except Exception as e:
            logger.error(f"Gemini video fallback failed: {e}")
            return None

NOTEBOOK_TOTAL_TEXT_LIMIT = 50000
NOTEBOOK_CELL_SOURCE_LIMIT = 4000
NOTEBOOK_OUTPUT_LIMIT = 2000
NOTEBOOK_MAX_OUTPUTS_PER_CELL = 3

# 处理运行模式下的导入问题
try:
    from .audio_tool import AudioTool
    from .image_tool import ImageTool
    from .pdf_tool import PDFTool
    from .ppt_tool import PPTTool
    from .video_tool import VideoTool
    from .word_tool import WordTool
except (ImportError, ValueError):
    # 如果直接作为脚本运行，将当前目录上级（src 的上级）加入路径
    current_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.abspath(os.path.join(current_dir, "../../"))
    if project_root not in sys.path:
        sys.path.insert(0, project_root)

    from src.tools.audio_tool import AudioTool
    from src.tools.image_tool import ImageTool
    from src.tools.pdf_tool import PDFTool
    from src.tools.ppt_tool import PPTTool
    from src.tools.video_tool import VideoTool
    from src.tools.word_tool import WordTool


def get_file_type(file_path: str) -> str:
    """
    根据文件后缀判断文件类型
    """
    ext = file_path.lower().split(".")[-1]
    if ext in ["jpg", "jpeg", "png", "bmp", "webp"]:
        return "image"
    elif ext in ["mp4", "avi", "mov", "mkv", "flv"]:
        return "video"
    elif ext in ["mp3", "wav", "m4a", "flac", "ogg"]:
        return "audio"
    elif ext == "pdf":
        return "pdf"
    elif ext in ["doc", "docx"]:
        return "word"
    elif ext in ["ppt", "pptx"]:
        return "ppt"
    elif ext in [
        "md",
        "cpp",
        "py",
        "cs",
        "txt",
        "js",
        "java",
        "ts",
        "go",
        "rs",
        "yaml",
        "toml",
        "json",
        "ipynb",
    ]:
        return "text"
    logger.warning(f"Unknown file type for: {file_path}, default to 'text'")
    return "text"


def _coerce_text(value) -> str:
    if isinstance(value, list):
        return "".join(str(item) for item in value)
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return str(value)


class MediaProcessor:
    """
    统一的媒体处理类，自动识别文件类型并提取文本
    """

    def __init__(self):
        self._image_tool = None
        self._audio_tool = None
        self._video_tool = None
        self._pdf_tool = None
        self._word_tool = None
        self._ppt_tool = None

    @property
    def image_tool(self):
        if self._image_tool is None:
            self._image_tool = ImageTool()
        return self._image_tool

    @property
    def audio_tool(self):
        if self._audio_tool is None:
            self._audio_tool = AudioTool()
        return self._audio_tool

    @property
    def video_tool(self):
        if self._video_tool is None:
            self._video_tool = VideoTool()
        return self._video_tool

    @property
    def pdf_tool(self):
        if self._pdf_tool is None:
            self._pdf_tool = PDFTool()
        return self._pdf_tool

    @property
    def word_tool(self):
        if self._word_tool is None:
            self._word_tool = WordTool()
        return self._word_tool

    @property
    def ppt_tool(self):
        if self._ppt_tool is None:
            self._ppt_tool = PPTTool()
        return self._ppt_tool

    @staticmethod
    def _truncate_text(text: str, limit: int) -> str:
        """
        把文本截断到不超过 limit 个字符，超长时在末尾追加截断标记。
        """
        if len(text) <= limit:
            return text
        suffix = "\n...[truncated]"
        if limit <= len(suffix):
            return text[:limit]
        return text[: limit - len(suffix)] + suffix

    @staticmethod
    def _append_notebook_block(
        blocks: list[str], title: str, content: str, remaining: int
    ) -> int:
        """
        在剩余预算内追加一个“标题 + 正文”文本块，并返回扣减后的预算。
        """
        content = content.strip()
        if not content or remaining <= 0:
            return remaining

        separator_len = 0 if not blocks else 2
        available = remaining - separator_len
        if available <= len(title) + 1:
            return 0

        block = f"{title}\n{content}"
        if len(block) > available:
            suffix = "\n...[truncated]"
            content_limit = available - len(title) - 1
            if content_limit <= 0:
                return 0
            if content_limit > len(suffix):
                content = content[: content_limit - len(suffix)] + suffix
            else:
                content = content[:content_limit]
            block = f"{title}\n{content}"

        blocks.append(block)
        return remaining - separator_len - len(block)

    @staticmethod
    def _extract_notebook_output_text(output: dict) -> str:
        """
        把单个 notebook 输出对象按 output_type 提取为纯文本。
        """
        if not isinstance(output, dict):
            return ""

        output_type = output.get("output_type")
        if output_type == "stream":
            return _coerce_text(output.get("text"))

        if output_type in {"execute_result", "display_data"}:
            data = output.get("data", {})
            if isinstance(data, dict):
                return _coerce_text(data.get("text/plain"))
            return ""

        if output_type == "error":
            traceback = _coerce_text(output.get("traceback"))
            if traceback:
                return traceback
            err_parts = [
                part for part in [output.get("ename"), output.get("evalue")] if part
            ]
            return ": ".join(str(part) for part in err_parts)

        return ""

    def _read_notebook_text(self, file_path: str) -> str | None:
        """
        解析 .ipynb（JSON），抽取 markdown/code 单元格源码与文本输出。
        """
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                notebook = json.load(f)
        except Exception as e:
            logger.warning(
                f"Failed to parse notebook {file_path}, fallback to raw text: {e}"
            )
            return None

        cells = notebook.get("cells")
        if not isinstance(cells, list):
            logger.warning(
                f"Notebook {file_path} has no valid cells, fallback to raw text"
            )
            return None

        # Notebook JSON is noisy; keep cell source and text outputs only.
        blocks: list[str] = []
        remaining = NOTEBOOK_TOTAL_TEXT_LIMIT
        for cell_index, cell in enumerate(cells, start=1):
            if remaining <= 0:
                break
            if not isinstance(cell, dict):
                continue

            cell_type = cell.get("cell_type")
            if cell_type not in {"markdown", "code"}:
                continue

            source = _coerce_text(cell.get("source")).strip()
            if source:
                source = self._truncate_text(source, NOTEBOOK_CELL_SOURCE_LIMIT)
                title = (
                    f"[Markdown Cell {cell_index}]"
                    if cell_type == "markdown"
                    else f"[Code Cell {cell_index}]"
                )
                remaining = self._append_notebook_block(
                    blocks, title, source, remaining
                )

            if remaining <= 0 or cell_type != "code":
                continue

            outputs = cell.get("outputs", [])
            if not isinstance(outputs, list):
                continue

            kept_outputs = 0
            for output in outputs:
                if remaining <= 0 or kept_outputs >= NOTEBOOK_MAX_OUTPUTS_PER_CELL:
                    break

                output_text = self._extract_notebook_output_text(output).strip()
                if not output_text:
                    continue

                kept_outputs += 1
                output_text = self._truncate_text(output_text, NOTEBOOK_OUTPUT_LIMIT)
                remaining = self._append_notebook_block(
                    blocks,
                    f"[Code Output {cell_index}.{kept_outputs}]",
                    output_text,
                    remaining,
                )

        return "\n\n".join(blocks)

    def _gemini_fallback(self, file_path: str, file_type: str) -> str | None:
        """Use Gemini LLM as fallback when local OCR/ASR is unavailable."""
        try:
            fb = GeminiMediaFallback.get()
            if file_type == "image":
                return fb.extract_image(file_path)
            elif file_type == "audio":
                return fb.extract_audio(file_path)
            elif file_type == "video":
                return fb.extract_video(file_path)
        except Exception as e:
            logger.error(f"Gemini fallback error for {file_type} {file_path}: {e}")
        return None

    def process(self, file_path: str):
        with _local_media_semaphore:
            return self._process(file_path)

    def _process(self, file_path: str):
        """
        处理媒体文件并返回提取的文本。
        本地 OCR/ASR 不可用时自动回退到 Gemini 多模态 API。
        """
        file_type = get_file_type(file_path)
        logger.info(f"Processing media file [{file_type}]: {file_path}")

        if file_type == "image":
            result = self.image_tool.extract(file_path)
            return result if result else self._gemini_fallback(file_path, "image")
        elif file_type == "audio":
            result = self.audio_tool.extract(file_path)
            return result if result else self._gemini_fallback(file_path, "audio")
        elif file_type == "video":
            result = self.video_tool.extract(file_path)
            return result if result else self._gemini_fallback(file_path, "video")
        elif file_type == "pdf":
            return self.pdf_tool.extract(file_path)
        elif file_type == "word":
            return self.word_tool.extract(file_path)
        elif file_type == "ppt":
            return self.ppt_tool.extract(file_path)
        elif file_type == "text":
            try:
                if file_path.lower().endswith(".ipynb"):
                    notebook_text = self._read_notebook_text(file_path)
                    if notebook_text is not None:
                        return notebook_text
                with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                    return f.read()
            except Exception as e:
                logger.error(f"Error reading text file {file_path}: {e}")
                return None
        else:
            logger.warning(f"Unsupported media file type: {file_path}")
            return f"Unsupported file type for: {file_path}"


def process_media_file(file_path: str):
    """
    快捷调用函数
    """
    return MediaProcessor().process(file_path)


if __name__ == "__main__":
    # 示例测试路径
    test_files = [
        "tmp/chat_01.png",
        "tmp/audio_001.mp3",
        "tmp/chat_1.mp4",
        "tmp/test.pdf",
        "tmp/test.docx",
        "tmp/test.pptx",
        "tmp/main.py",  # 测试文本文件类型
    ]

    logging.basicConfig(level=logging.INFO)
    processor = MediaProcessor()

    logger.info("Starting multimodal media processing test...")
    for file_path in test_files:
        logger.info(f"Processing file: {file_path}")
        if os.path.exists(file_path):
            result = processor.process(file_path)
            if result:
                # 截断显示，避免文本过长
                preview = (
                    str(result)[:100] + "..." if len(str(result)) > 100 else result
                )
                logger.info(f"Recognition succeeded! Result preview:\n{preview}")
            else:
                logger.warning("Recognition failed or no content was extracted.")
        else:
            logger.warning(f"File does not exist: {file_path}")
    logger.info("Test completed")
