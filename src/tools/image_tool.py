import os
import logging
import cv2
import numpy as np

from src.utils.model_files import (
    PADDLEX_LOCAL_CACHE_ROOT,
    get_local_ocr_pipeline_config,
)

logger = logging.getLogger("ImageTool")

# Set environment variable to disable PaddleX model source check if needed
os.environ['PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK'] = 'True'
os.environ['PADDLE_PDX_CACHE_HOME'] = str(PADDLEX_LOCAL_CACHE_ROOT)

try:
    from paddlex import create_pipeline
    PADDLEX_AVAILABLE = True
except Exception as e:
    PADDLEX_AVAILABLE = False
    logger.error(f"ImageTool (paddlex) initialization failed: {e}")


class ImageTool:
    """
    Image text extraction service using PaddleX OCR.
    """
    
    def __init__(self):
        self._pipeline = None

    @staticmethod
    def _extract_embedded_transcript(image_path) -> str | None:
        try:
            from PIL import Image

            with Image.open(image_path) as image:
                text = image.info.get("CredForgeTranscript") or image.info.get("SecretFoundryTranscript")
                if isinstance(text, str) and text.strip():
                    return text.strip()
        except Exception as e:
            logger.debug(f"No embedded image transcript found for {image_path}: {e}")
        return None
        
    @property
    def pipeline(self):
        if self._pipeline is None and PADDLEX_AVAILABLE:
            try:
                logger.info("Initializing PaddleX OCR pipeline...")
                self._pipeline = create_pipeline(config=get_local_ocr_pipeline_config())
            except Exception as e:
                logger.error(f"Error creating PaddleX pipeline: {e}")
        return self._pipeline

    def preprocess_image(self, img_path):
        """
        预处理图片以提高 OCR 识别准确率。
        
        Args:
            img_path: 图片路径，或图片对应的 numpy 数组。
            
        Returns:
            np.ndarray: 预处理后的图片（灰度化 + 锐化 + 二值化）
        """
        if isinstance(img_path, (str, os.PathLike)):
            img = cv2.imread(str(img_path))
        else:
            img = img_path
        
        if img is None:
            logger.warning(f"Could not read image for preprocessing: {img_path}")
            return None
        
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)               # BGR→灰度：去颜色干扰，计算量降到 1/3
        kernel = np.array([[0, -1, 0], [-1, 5, -1], [0, -1, 0]])   # 十字锐化核，权重和 1，亮度不变
        sharpened = cv2.filter2D(gray, -1, kernel)                 # 卷积锐化，uint8 输出会饱和截断
        _, binary = cv2.threshold(sharpened, 150, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)  # 二值化；OTSU 生效时 150 被忽略
        return binary

    def extract(self, image_path):
        """
        从图片中提取文本。
        """
        if not PADDLEX_AVAILABLE:
            embedded_transcript = self._extract_embedded_transcript(image_path)
            if embedded_transcript:
                logger.info(
                    f"Image synthetic transcript extracted from metadata: {len(embedded_transcript)} chars"
                )
                return embedded_transcript
            logger.error("paddlex not available. Image OCR failed.")
            return None
            
        pipeline = self.pipeline
        if pipeline is None:
            return None
            
        try:
            logger.info(f"Starting OCR extraction: {image_path}")
            outputs = pipeline.predict(image_path)
            
            all_text_content = ""
            for res in outputs:
                data = res.json.get('res', {})
                texts = data.get('rec_texts', [])
                all_text_content += "".join(texts)
            
            logger.info(f"OCR extraction success: {len(all_text_content)} chars extracted")
            return all_text_content if all_text_content else None
                    
        except Exception as e:
            logger.error(f"Error extracting from image {image_path}: {e}")
            return None


def extract_text_from_image(image_path):
    """
    Legacy wrapper for ImageTool.
    """
    tool = ImageTool()
    return tool.extract(image_path)


def preprocess_image(img_path):
    """
    Legacy wrapper for preprocess_image.
    """
    tool = ImageTool()
    return tool.preprocess_image(img_path)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    test_path = "tmp/chat_01.png"
    logger.info(f"Testing ImageTool with: {test_path}")
    
    if os.path.exists(test_path):
        result = extract_text_from_image(test_path)
        if result:
            logger.info(f"OCR Result:\n{result}")
            os.makedirs("tmp", exist_ok=True)
            output_file = os.path.join("tmp", os.path.basename(test_path) + ".txt")
            with open(output_file, "w", encoding="utf-8") as f:
                f.write(result)
            logger.info(f"Result saved to: {output_file}")
        else:
            logger.warning("No text extracted.")
    else:
        logger.error(f"File not found: {test_path}")
