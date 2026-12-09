import logging
import os
import tempfile

logger = logging.getLogger("PPTTool")

try:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    PPTX_AVAILABLE = True
except ImportError:
    PPTX_AVAILABLE = False
    logger.warning("python-pptx not installed. PPT extraction unavailable. Run: uv pip install python-pptx")


class PPTTool:
    """
    PowerPoint (.pptx) text extraction service using python-pptx.
    Supports extracting text from slides, shapes, tables, grouped shapes,
    and embedded pictures (via OCR).
    """

    def __init__(self):
        self._image_tool = None

    @property
    def image_tool(self):
        if self._image_tool is None:
            from src.tools.image_tool import ImageTool
            self._image_tool = ImageTool()
        return self._image_tool

    def _extract_picture_text(self, shape) -> list[str]:
        try:
            image = shape.image
            suffix = f".{image.ext}" if image.ext else ".png"
            blob = image.blob
        except Exception as e:
            logger.warning(f"Skip picture without readable image data: {e}")
            return []

        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                tmp.write(blob)
                tmp_path = tmp.name
            text = self.image_tool.extract(tmp_path)
            if not text:
                from src.tools.media_processor import GeminiMediaFallback
                text = GeminiMediaFallback.get().extract_image(tmp_path)
            text = (text or "").strip()
            return [text] if text else []
        except Exception as e:
            logger.warning(f"Picture OCR failed: {e}")
            return []
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.remove(tmp_path)

    def _extract_shape_text(self, shape) -> list[str]:
        """
        递归提取形状中的文本（处理组合形状、表格与文本框）。
        """
        texts = []

        # Handle grouped shapes
        if shape.shape_type == 6:  # MSO_SHAPE_TYPE.GROUP
            for child_shape in shape.shapes:
                texts.extend(self._extract_shape_text(child_shape))
            return texts

        # Handle embedded pictures
        if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
            return self._extract_picture_text(shape)

        # Handle tables
        if shape.has_table:
            for row in shape.table.rows:
                row_text = []
                for cell in row.cells:
                    cell_text = cell.text.strip()
                    if cell_text:
                        row_text.append(cell_text)
                if row_text:
                    texts.append("\t".join(row_text))
            return texts

        # Handle text frames
        if shape.has_text_frame:
            for paragraph in shape.text_frame.paragraphs:
                para_text = paragraph.text.strip()
                if para_text:
                    texts.append(para_text)

        return texts

    def extract(self, pptx_path: str) -> str | None:
        """
        Extract text from a PowerPoint (.pptx) file.
        """
        if not PPTX_AVAILABLE:
            logger.error("python-pptx not available. PPT extraction failed.")
            return None

        if not os.path.exists(pptx_path):
            logger.error(f"PPT file not found: {pptx_path}")
            return None

        try:
            logger.info(f"Starting PPT text extraction: {pptx_path}")
            prs = Presentation(pptx_path)
            all_text = []

            for slide_idx, slide in enumerate(prs.slides, 1):
                slide_texts = []
                for shape in slide.shapes:
                    slide_texts.extend(self._extract_shape_text(shape))

                if slide_texts:
                    all_text.append(f"[Slide {slide_idx}]\n" + "\n".join(slide_texts))

            result = "\n\n".join(all_text) if all_text else None
            if result:
                logger.info(f"PPT extraction success: {len(result)} chars extracted from {len(prs.slides)} slides")
            else:
                logger.warning(f"No text extracted from PPT: {pptx_path}")
            return result

        except Exception as e:
            logger.error(f"Error extracting text from PPT {pptx_path}: {e}")
            return None


def extract_text_from_ppt(pptx_path: str) -> str | None:
    """
    Legacy wrapper for PPTTool.
    """
    tool = PPTTool()
    return tool.extract(pptx_path)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    test_path = "tmp/test.pptx"
    logger.info(f"Testing PPTTool with: {test_path}")

    if os.path.exists(test_path):
        result = extract_text_from_ppt(test_path)
        if result:
            logger.info(f"PPT Result:\n{result}")
            os.makedirs("tmp", exist_ok=True)
            output_file = os.path.join("tmp", os.path.basename(test_path) + ".txt")
            with open(output_file, "w", encoding="utf-8") as f:
                f.write(result)
            logger.info(f"Result saved to: {output_file}")
        else:
            logger.warning("No text extracted.")
    else:
        logger.error(f"File not found: {test_path}")
