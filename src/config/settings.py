import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import tomli
from dotenv import load_dotenv

from src.config.init_logger import setup_logger
from src.config.prompt_loader import PromptLoader


class Settings:
    def __init__(self):
        # BASE_PATH
        self.BASE_PATH = self._resolve_base_path()
        load_dotenv(self.BASE_PATH / ".env", override=True)
        self.LOG_PATH = self.BASE_PATH / "logs"
        # Use ISO format with microseconds for run_id (used for logs naming)
        # Replace colons to keep the value valid as a Windows directory name.
        self.run_id = datetime.now().isoformat().replace(":", "-")
        setup_logger(path=self.LOG_PATH / self.run_id / "app.log")
        self.MEMORY_PATH = self.BASE_PATH / "memory" / "memory_store.json"
        self.PKG_MAPPING_PATH = self.BASE_PATH / "config" / "pkg_mapping.json"
        self.AGENTS_CONFIG: dict[str, Any] = self._load_toml_config()
        self.PROMPTS: dict[str, Any] = PromptLoader(self.BASE_PATH / "config" / "prompts").prompts

        # App-level config
        self._app_config = self._load_app_config()
        self.MODEL_FILES_PATH = self._app_config.get("model_files_path", "model_files")
        self.CUDA_DEVICE = self._app_config.get("cuda_device", "0")
        self.BASE_IMAGE = self._app_config.get("base_image", "argus_runtime:0.2.0")
        self.MAX_FIX_RETRIES = int(self._app_config.get("max_fix_retries", 3))
        self.CLEAR_MEMORY_ON_START = self._app_config.get("clear_memory_on_start", False)
        if self.CLEAR_MEMORY_ON_START:
            raise ValueError("SQLite memory requires clear_memory_on_start=false")
        self.MAX_CONCURRENT_AUDITS = int(self._app_config.get("max_concurrent_audits", 2))
        self.MAX_QUEUED_AUDITS = int(self._app_config.get("max_queued_audits", 500))
        if self.MAX_CONCURRENT_AUDITS < 1 or self.MAX_QUEUED_AUDITS < 1:
            raise ValueError("Audit concurrency and queue capacity must be positive")
        os.environ["CUDA_VISIBLE_DEVICES"] = self.CUDA_DEVICE

        # Media extraction config (Gemini API)
        self._media_config = self._load_section_config("media")
        self.MEDIA_BASE_URL = self._media_config.get("base_url", "https://api.v36.cm/v1")
        self.MEDIA_NATIVE_BASE_URL = self._media_config.get("native_base_url", "https://api.v36.cm")
        self.MEDIA_MODEL = self._media_config.get("model", "gemini-2.5-pro")
        self.MEDIA_TIMEOUT = float(self._media_config.get("timeout", 120.0))  # 调用 API 的超时秒数
        self.MEDIA_JPEG_QUALITY = int(self._media_config.get("jpeg_quality", 85)) # 视频抽帧写成 JPEG 时的压缩质量
        self.VIDEO_FRAME_INTERVAL = int(self._media_config.get("video_frame_interval", 30)) # 每隔多少帧抽一帧
        self.VIDEO_PIXEL_DIFF_THRESHOLD = float(self._media_config.get("video_pixel_diff_threshold", 0.005))
        self.VIDEO_TEXT_SIMILARITY = float(self._media_config.get("video_text_similarity", 0.85))

        # Media prompts loaded from config/prompts/*.yaml (English versions)
        self.OCR_PROMPT = self.PROMPTS.get("ocr_prompt", {}).get("template", "")
        self.TRANSCRIBE_PROMPT = self.PROMPTS.get("transcribe_prompt", {}).get("template", "")

        # Resolve media API key from env
        media_api_key_name = self._media_config.get("api_key_name", "ZHOULIU1_API_KEY")
        self.MEDIA_API_KEY = os.getenv(media_api_key_name, "")
        if not self.MEDIA_API_KEY:
            logging.getLogger("Configuration").warning(
                f"[media] api_key_name='{media_api_key_name}' not found in environment. "
                "Image/Video/Audio extraction will fail."
            )

        # Container sandbox & proxy config
        self._container_config = self._load_section_config("container")
        self.CONTAINER_PROXY_ENABLED = self._container_config.get("proxy_enabled", False)
        self.CONTAINER_PROXY_HOST = self._container_config.get("proxy_host", "host.docker.internal")
        self.CONTAINER_PROXY_PORT = str(self._container_config.get("proxy_port", "7894"))
        self.CONTAINER_NO_PROXY = self._container_config.get("no_proxy", "localhost,127.0.0.1,host.docker.internal")
        self.CONTAINER_HF_ENDPOINT = self._container_config.get("hf_endpoint", "https://hf-mirror.com")
        self.CONTAINER_PIP_MIRROR = self._container_config.get("pip_mirror", "https://pypi.tuna.tsinghua.edu.cn/simple")
        self.CONTAINER_SSL_VERIFY = self._container_config.get("ssl_verify", True)
        self.CONTAINER_CODE_TIMEOUT = int(self._container_config.get("code_timeout", 30))
        self.CONTAINER_MEMORY_LIMIT = self._container_config.get("memory_limit", "1g")
        self.CONTAINER_NANO_CPUS = int(self._container_config.get("nano_cpus", 1000000000))
        self.CONTAINER_PIDS_LIMIT = int(self._container_config.get("pids_limit", 128))

    # 返回 CredForge-Source code\CredForge（项目根目录）
    def _resolve_base_path(self) -> Path:
        configured = os.getenv("CREDPROBE_APP_ROOT")
        if configured:
            return Path(configured).expanduser().resolve()
        # 使用 exe 时，会使用下面这个 if 判断，返回 exe 所在目录
        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve().parent
        return Path(__file__).resolve().parent.parent.parent

    def _load_toml_config(self):
        config_path = self.BASE_PATH / "config" / "config.toml"

        if not config_path.exists():
            raise FileNotFoundError(f"Configuration file not found: {config_path}")
        try:
            with open(config_path, "rb") as f:
                raw_config = tomli.load(f)
        except tomli.TOMLDecodeError as e:
            raise ValueError(f"Configuration file config.toml parsing error: {e}")

        processed_config = {}

        for agent_key, config in raw_config.items():
            if not isinstance(config, dict):
                continue

            is_agent_section = agent_key.endswith("_agent") or "agent_name" in config
            if not is_agent_section:
                continue

            agent_name = self._get_required(config, "agent_name", agent_key)
            base_url = self._get_required(config, "base_url", agent_key)
            model = self._get_required(config, "model", agent_key)
            api_key_var_name = self._get_required(config, "api_key_name", agent_key)
            temperature = self._get_required(config, "temperature", agent_key)
            top_p = self._get_required(config, "top_p", agent_key)

            real_api_key = os.getenv(api_key_var_name)

            if not real_api_key:
                raise ValueError(
                    f"Configuration error: [{agent_key}] has api_key_name pointing to '{api_key_var_name}',"
                    f"but the value was not found in the .env file or system environment variables."
                )   
            processed_config[agent_key] = {
                "name": agent_name,
                "base_url": base_url,
                "api_key": real_api_key,
                "model": model,
                "temperature": temperature,
                "top_p": top_p,
            }
        return processed_config

    def _load_app_config(self) -> dict:
        config_path = self.BASE_PATH / "config" / "config.toml"
        try:
            with open(config_path, "rb") as f:
                raw_config = tomli.load(f)
            return raw_config.get("app", {})
        except Exception:
            return {}

    def _load_section_config(self, section: str) -> dict:
        """Load an arbitrary top-level section from config.toml."""
        config_path = self.BASE_PATH / "config" / "config.toml"
        try:
            with open(config_path, "rb") as f:
                raw_config = tomli.load(f)
            return raw_config.get(section, {})
        except Exception:
            return {}

    def _get_required(self, config_dict, field_name, section_name):
        value = config_dict.get(field_name)
        if value is None:
            raise ValueError(
                f"Configuration file config.toml error: "
                f"Section [{section_name}] is missing required field '{field_name}'"
            )
        return value

logger = logging.getLogger("Configuration")
logger.info("Settings initialized.")
settings = Settings()
