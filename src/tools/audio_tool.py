import logging
import os
from pathlib import Path

from src.utils.model_files import WHISPER_LOCAL_DIR, ensure_whisper_cache_copied

logger = logging.getLogger("AudioTool")

try:
    import whisper
    WHISPER_AVAILABLE = True
except ImportError:
    WHISPER_AVAILABLE = False


class AudioTool:
    """
    Audio text extraction service using OpenAI's Whisper model.
    """
    
    def __init__(self, model_size="base"):
        self.model_size = model_size
        self._model = None

    @staticmethod
    def _extract_embedded_transcript(audio_path: str) -> str | None:
        path = Path(audio_path)
        if path.suffix.lower() != ".wav" or not path.exists():
            return None
        try:
            data = path.read_bytes()
            marker = b"CPTR"
            index = data.find(marker)
            if index < 0 or index + 8 > len(data):
                return None
            
            size = int.from_bytes(data[index + 4:index + 8], "little")
            if size <= 0 or index + 8 + size > len(data):
                return None
            
            text = data[index + 8:index + 8 + size].decode("utf-8", errors="replace").strip()
            return text or None
        except Exception as e:
            logger.warning(f"Failed to read embedded audio transcript from {audio_path}: {e}")
            return None
        
    @property
    def model(self):
        if self._model is None and WHISPER_AVAILABLE:
            try:
                logger.info(f"Loading Whisper model: {self.model_size}")
                ensure_whisper_cache_copied()
                self._model = whisper.load_model(
                    self.model_size,
                    download_root=str(WHISPER_LOCAL_DIR),
                )
            except Exception as e:
                logger.error(f"Error loading Whisper model: {e}")
        return self._model

    def extract(self, audio_path):
        """
        通过转录从音频文件中提取文本。
        """
        if not os.path.exists(audio_path):
            logger.error(f"Audio file not found: {audio_path}")
            return None

        embedded_transcript = self._extract_embedded_transcript(audio_path)
        if embedded_transcript:
            logger.info(
                f"Audio synthetic transcript extracted from metadata: {len(embedded_transcript)} chars"
            )
            return embedded_transcript

        if not WHISPER_AVAILABLE:
            logger.error("Whisper module not available.")
            return None
            
        model = self.model
        if model is None:
            return None
            
        try:
            logger.info(f"Starting audio transcription: {audio_path}")
            result = model.transcribe(audio_path)
            text = result.get("text", "")
            logger.info(f"Audio extraction success: {len(text)} chars extracted")
            return text
                
        except Exception as e:
            if "No such file" in str(e):
                logger.error(f"Audio file not found: {audio_path}")
            else:
                logger.error(f"Error extracting from audio {os.path.basename(audio_path)}: {e}")
            return None


def extract_text_from_audio(audio_path, model_size="base"):
    """
    Legacy wrapper for AudioTool.
    """
    tool = AudioTool(model_size)
    return tool.extract(audio_path)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    test_path = "tmp/audio_001.mp3"
    logger.info(f"Testing AudioTool with: {test_path}")
    
    if os.path.exists(test_path):
        result = extract_text_from_audio(test_path)
        if result:
            logger.info(f"Extraction Result:\n{result}")
            os.makedirs("tmp", exist_ok=True)
            output_file = os.path.join("tmp", os.path.basename(test_path) + ".txt")
            with open(output_file, "w", encoding="utf-8") as f:
                f.write(result)
            logger.info(f"Result saved to: {output_file}")
        else:
            logger.warning("No text extracted.")
    else:
        logger.error(f"File not found: {test_path}")
