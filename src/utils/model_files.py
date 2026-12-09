from __future__ import annotations

import os
import shutil
from pathlib import Path
import tomli

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

def _load_model_files_path_from_config() -> str | None:
    config_path = PROJECT_ROOT / "config" / "config.toml"
    if not config_path.exists():
        return None
    try:
        with open(config_path, "rb") as f:
            config = tomli.load(f)
        app_cfg = config.get("app", {})
        model_files_path = app_cfg.get("model_files_path")
        if isinstance(model_files_path, str) and model_files_path.strip():
            return model_files_path.strip()
    except Exception:
        return None
    return None


def _resolve_model_files_root() -> Path:
    path_str = os.getenv("MODEL_FILES_PATH") or _load_model_files_path_from_config() or "model_files"
    path = Path(path_str)
    if not path.is_absolute():
        path = (PROJECT_ROOT / path).resolve()
    return path


MODEL_FILES_ROOT = _resolve_model_files_root()

WHISPER_DEFAULT_CACHE = Path(os.getenv("XDG_CACHE_HOME", str(Path.home() / ".cache"))) / "whisper"
WHISPER_LOCAL_DIR = MODEL_FILES_ROOT / "whisper"

PADDLEX_DEFAULT_OFFICIAL_MODELS = Path.home() / ".paddlex" / "official_models"
PADDLEX_LOCAL_CACHE_ROOT = MODEL_FILES_ROOT / "paddlex"
PADDLEX_LOCAL_OFFICIAL_MODELS = PADDLEX_LOCAL_CACHE_ROOT / "official_models"

OCR_REQUIRED_MODELS = [
    "PP-LCNet_x1_0_doc_ori",
    "UVDoc",
    "PP-LCNet_x1_0_textline_ori",
    "PP-OCRv5_server_det",
    "PP-OCRv5_server_rec",
]

OCR_DEFAULT_DOC_ORI_MODEL = "PP-LCNet_x1_0_doc_ori"
OCR_DEFAULT_UNWARP_MODEL = "UVDoc"
OCR_DEFAULT_TEXTLINE_ORI_MODEL = "PP-LCNet_x1_0_textline_ori"
OCR_DEFAULT_DET_MODEL = "PP-OCRv5_server_det"
OCR_DEFAULT_REC_MODEL = "PP-OCRv5_server_rec"


def _copy_if_missing(src: Path, dst: Path) -> bool:
    if not src.exists() or dst.exists():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dst)
    else:
        shutil.copy2(src, dst)
    return True


def ensure_whisper_cache_copied() -> Path:
    WHISPER_LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    if WHISPER_DEFAULT_CACHE.exists():
        for file_path in WHISPER_DEFAULT_CACHE.glob("*.pt"):
            _copy_if_missing(file_path, WHISPER_LOCAL_DIR / file_path.name)
    return WHISPER_LOCAL_DIR


def ensure_paddlex_models_copied(model_names: list[str] | None = None) -> Path:
    names = model_names or OCR_REQUIRED_MODELS
    PADDLEX_LOCAL_OFFICIAL_MODELS.mkdir(parents=True, exist_ok=True)
    for model_name in names:
        _copy_if_missing(
            PADDLEX_DEFAULT_OFFICIAL_MODELS / model_name,
            PADDLEX_LOCAL_OFFICIAL_MODELS / model_name,
        )
    return PADDLEX_LOCAL_OFFICIAL_MODELS


def _collect_required_model_names(*model_names: str) -> list[str]:
    names = [name for name in model_names if isinstance(name, str) and name.strip()]
    unique: list[str] = []
    for name in names:
        if name not in unique:
            unique.append(name)
    return unique


def get_local_ocr_pipeline_config(
    limit_side_len: int = 960,
    max_side_limit: int = 4000,
    box_thresh: float = 0.5,
    unclip_ratio: float = 1.8,
    doc_ori_model: str = OCR_DEFAULT_DOC_ORI_MODEL,
    unwarp_model: str = OCR_DEFAULT_UNWARP_MODEL,
    textline_ori_model: str = OCR_DEFAULT_TEXTLINE_ORI_MODEL,
    det_model: str = OCR_DEFAULT_DET_MODEL,
    rec_model: str = OCR_DEFAULT_REC_MODEL,
) -> dict:
    required_models = _collect_required_model_names(
        doc_ori_model,
        unwarp_model,
        textline_ori_model,
        det_model,
        rec_model,
    )
    model_root = ensure_paddlex_models_copied(required_models or None)
    return {
        "pipeline_name": "OCR",
        "text_type": "general",
        "use_doc_preprocessor": True,
        "use_textline_orientation": True,
        "SubPipelines": {
            "DocPreprocessor": {
                "pipeline_name": "doc_preprocessor",
                "use_doc_orientation_classify": True,
                "use_doc_unwarping": True,
                "SubModules": {
                    "DocOrientationClassify": {
                        "module_name": "doc_text_orientation",
                        "model_name": doc_ori_model,
                        "model_dir": str(model_root / doc_ori_model),
                    },
                    "DocUnwarping": {
                        "module_name": "image_unwarping",
                        "model_name": unwarp_model,
                        "model_dir": str(model_root / unwarp_model),
                    },
                },
            }
        },
        "SubModules": {
            "TextDetection": {
                "module_name": "text_detection",
                "model_name": det_model,
                "model_dir": str(model_root / det_model),
                "limit_side_len": limit_side_len,
                "limit_type": "min",
                "max_side_limit": max_side_limit,
                "thresh": 0.3,
                "box_thresh": box_thresh,
                "unclip_ratio": unclip_ratio,
            },
            "TextLineOrientation": {
                "module_name": "textline_orientation",
                "model_name": textline_ori_model,
                "model_dir": str(model_root / textline_ori_model),
                "batch_size": 6,
            },
            "TextRecognition": {
                "module_name": "text_recognition",
                "model_name": rec_model,
                "model_dir": str(model_root / rec_model),
                "batch_size": 6,
                "score_thresh": 0.0,
            },
        },
    }
