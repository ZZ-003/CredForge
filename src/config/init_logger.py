import logging
import sys
from pathlib import Path


def setup_logger(name="PingKey", path: str = None) -> logging.Logger:
    # 1. 获取根记录器
    logger = logging.getLogger()
    
    # 如果已经配置过，则不再重复配置
    if not logger.handlers:
        logger.setLevel(logging.INFO)
        
        # 2. 定义统一
        formatter = logging.Formatter(
            '%(asctime)s - [%(levelname)s] - [%(name)s] - %(message)s',
            # datefmt='%Y%m%d_%H%M%S'
        )
        
        # 3. 配置控制台输出
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)
        
        # 4. 配置输出到文件
        if path:
            # 确保目录存在
            log_path = Path(path)
            log_path.parent.mkdir(parents=True, exist_ok=True)
            
            file_handler = logging.FileHandler(log_path)
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)
        
        
    return logging.getLogger(name)


class ArtifactManager:
    """Manage artifact / snapshot outputs for demos and tests.

    Responsibilities:
    - ensure base directory exists
    - write artifacts via `save_artifact`
    """
    def __init__(self, base_path: Path | str):
        self.base_path = Path(base_path)
        self.base_path.mkdir(parents=True, exist_ok=True)
        self.logger = logging.getLogger("ArtifactManager")

    @property
    def output_path(self) -> Path:
        return self.base_path

    def save_artifact(self, filename: str, content: str) -> Path:
        p = self.base_path / filename
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        self.logger.info(f"Artifact saved: {p}")
        return p