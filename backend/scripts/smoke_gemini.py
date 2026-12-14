"""Run with: cd backend && python scripts/smoke_gemini.py"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings
from app.extraction.llm import GeminiProvider
from app.extraction.schema import LlmInvoiceExtraction


def main() -> None:
    settings = get_settings()
    provider = GeminiProvider(
        api_key=settings.gemini_api_key,
        model=settings.gemini_model,
        min_interval_seconds=settings.gemini_min_interval_seconds,
    )
    response = provider.generate_json(
        system_prompt=(
            "Extract invoice fields from the supplied text. "
            "Return only JSON matching the requested schema."
        ),
        user_prompt=(
            "INVOICE #A-1001\n"
            "Supplier: Example Supplies\n"
            "Date: 2026-12-14\n"
            "Total: 1,250.00 USD"
        ),
        response_model=LlmInvoiceExtraction,
    )
    extraction = LlmInvoiceExtraction.model_validate_json(response.text)
    print(extraction.model_dump(mode="json"))
    print(f"Model: {response.model}")
    print(f"Input tokens: {response.input_tokens}")
    print(f"Output tokens: {response.output_tokens}")


if __name__ == "__main__":
    main()
