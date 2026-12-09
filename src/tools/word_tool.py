import logging
import os

logger = logging.getLogger("WordTool")

try:
    import docx
    DOCX_AVAILABLE = True
except ImportError:
    DOCX_AVAILABLE = False
    logger.warning("python-docx not installed. Word extraction unavailable. Run: uv pip install python-docx")

class WordTool:
    """
    Word document (.docx) text extraction service using python-docx.
    """
    def __init__(self):
        pass

    def extract(self, docx_path: str) -> str | None:
        if not DOCX_AVAILABLE:
            logger.error("python-docx not available. Word extraction failed.")
            return None

        if not os.path.exists(docx_path):
            logger.error(f"Word file not found: {docx_path}")
            return None

        try:
            logger.info(f"Starting Word text extraction: {docx_path}")
            document = docx.Document(docx_path)
            all_text = []

            for para in document.paragraphs:
                text = para.text.strip()
                if text:
                    all_text.append(text)

            for table in document.tables:
                for row in table.rows:
                    row_text = []
                    for cell in row.cells:
                        cell_text = cell.text.strip()
                        if cell_text:
                            row_text.append(cell_text)
                    if row_text:
                        all_text.append("\t".join(row_text))

            result = "\n".join(all_text) if all_text else None
            if result:
                logger.info(f"Word extraction success: {len(result)} chars extracted")
            else:
                logger.warning(f"No text extracted from Word file: {docx_path}")
            return result

        except Exception as e:
            logger.error(f"Error extracting text from Word file {docx_path}: {e}")
            return None


def extract_text_from_word(docx_path: str) -> str | None:
    """
    Legacy wrapper for WordTool.
    """
    tool = WordTool()
    return tool.extract(docx_path)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    test_path = "tmp/test.docx"
    logger.info(f"Testing WordTool with: {test_path}")

    if os.path.exists(test_path):
        result = extract_text_from_word(test_path)
        if result:
            logger.info(f"Word Result:\n{result}")
            os.makedirs("tmp", exist_ok=True)
            output_file = os.path.join("tmp", os.path.basename(test_path) + ".txt")
            with open(output_file, "w", encoding="utf-8") as f:
                f.write(result)
            logger.info(f"Result saved to: {output_file}")
        else:
            logger.warning("No text extracted.")
    else:
        logger.error(f"File not found: {test_path}")
