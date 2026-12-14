"""Run with: cd backend && python scripts/extract_sample.py <path-to-file>"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.extraction.factory import get_provider
from app.extraction.extractor import extract_raw
from app.processing.models import FileType
from app.processing.pipeline import process_file


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python scripts/extract_sample.py <path-to-file>")

    path = Path(sys.argv[1])
    suffix = path.suffix.lower()
    file_types = {
        ".pdf": FileType.pdf,
        ".jpg": FileType.image,
        ".jpeg": FileType.image,
        ".png": FileType.image,
        ".tif": FileType.image,
        ".tiff": FileType.image,
        ".xlsx": FileType.xlsx,
        ".xls": FileType.xls,
        ".csv": FileType.csv,
    }
    file_type = file_types.get(suffix)
    if file_type is None:
        raise SystemExit("Unsupported file extension.")

    document = process_file(path, file_type)
    provider = get_provider()
    run = extract_raw(document, provider)

    print(json.dumps(run.extraction.model_dump(mode="json"), indent=2))
    print("Warnings:")
    for warning in [*run.warnings, *document.warnings]:
        print(warning)
    print(f"Chunks: {run.chunks}")
    print(f"LLM calls: {run.llm_calls}")
    print(f"Model: {run.model}")
    print(f"Input tokens: {run.input_tokens}")
    print(f"Output tokens: {run.output_tokens}")
    if hasattr(provider, "hits"):
        print(f"Cache hits: {provider.hits}")
    if hasattr(provider, "misses"):
        print(f"Cache misses: {provider.misses}")


if __name__ == "__main__":
    main()
