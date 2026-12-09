import logging
import os

logger = logging.getLogger("PDFTool")

try:
    import pdfplumber
    PDFPLUMBER_AVAILABLE = True
except ImportError:
    PDFPLUMBER_AVAILABLE = False
    logger.warning("pdfplumber not installed. PDF extraction unavailable. Run: uv pip install pdfplumber")


class PDFTool:
    def __init__(self):
        pass

    def extract(self, pdf_path: str) -> str | None:
        if not PDFPLUMBER_AVAILABLE:
            logger.error("pdfplumber not available. PDF extraction failed.")
            return None

        if not os.path.exists(pdf_path):
            logger.error(f"PDF file not found: {pdf_path}")
            return None

        try:
            logger.info(f"Starting PDF text extraction: {pdf_path}")
            all_text = []
            with pdfplumber.open(pdf_path) as pdf:
                for i, page in enumerate(pdf.pages):
                    page_text = page.extract_text()
                    if page_text:
                        all_text.append(page_text)

            result = "\n".join(all_text) if all_text else None
            if result:
                logger.info(f"PDF extraction success: {len(result)} chars extracted from {len(all_text)} pages")
            else:
                logger.warning(f"No text extracted from PDF: {pdf_path}")
            return result

        except Exception as e:
            logger.error(f"Error extracting text from PDF {pdf_path}: {e}")
            return None


def extract_text_from_pdf(pdf_path: str) -> str | None:
    """
    Legacy wrapper for PDFTool.
    """
    tool = PDFTool()
    return tool.extract(pdf_path)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    test_path = "tmp/test.pdf"
    logger.info(f"Testing PDFTool with: {test_path}")

    if os.path.exists(test_path):
        result = extract_text_from_pdf(test_path)
        if result:
            logger.info(f"PDF Result:\n{result}")
            os.makedirs("tmp", exist_ok=True)
            output_file = os.path.join("tmp", os.path.basename(test_path) + ".txt")
            with open(output_file, "w", encoding="utf-8") as f:
                f.write(result)
            logger.info(f"Result saved to: {output_file}")
        else:
            logger.warning("No text extracted.")
    else:
        logger.error(f"File not found: {test_path}")
