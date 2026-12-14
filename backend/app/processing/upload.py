import hashlib
import os
import re
import tempfile
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from app.config import get_settings
from app.errors import (
    CorruptedFileError,
    EmptyFileError,
    FileTooLargeError,
    UnsupportedFileTypeError,
)
from app.processing.models import FileType

_CHUNK_SIZE = 64 * 1024
_SUPPORTED_EXTENSIONS = (
    ".pdf",
    ".jpg",
    ".jpeg",
    ".png",
    ".tif",
    ".tiff",
    ".xlsx",
    ".xls",
    ".csv",
)
_EXTENSION_FILE_TYPES = {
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
_OLE2_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


@dataclass(frozen=True)
class StoredFile:
    file_id: str
    stored_path: Path
    original_filename: str
    file_type: FileType
    extension: str
    size_bytes: int
    sha256: str


def save_upload(
    stream: BinaryIO,
    original_filename: str,
    upload_dir: Path | None = None,
    max_bytes: int | None = None,
) -> StoredFile:
    """Validate an upload and atomically store it under a generated name."""
    if upload_dir is None or max_bytes is None:
        settings = get_settings()
        if upload_dir is None:
            upload_dir = settings.upload_dir
        if max_bytes is None:
            max_bytes = settings.max_upload_bytes
    destination_dir = Path(upload_dir).resolve()
    size_limit = max_bytes
    destination_dir.mkdir(parents=True, exist_ok=True)

    extension = _get_extension(original_filename)
    if extension not in _SUPPORTED_EXTENSIONS:
        supported = ", ".join(_SUPPORTED_EXTENSIONS)
        raise UnsupportedFileTypeError(
            f"Unsupported file extension. Supported types are: {supported}."
        )

    temporary_path: Path | None = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".incoming-",
            suffix=".part",
            dir=destination_dir,
        )
        temporary_path = Path(temporary_name)
        digest = hashlib.sha256()
        size_bytes = 0

        with os.fdopen(descriptor, "wb") as temporary_file:
            while True:
                read_size = min(_CHUNK_SIZE, max(1, size_limit - size_bytes + 1))
                chunk = stream.read(read_size)
                if not chunk:
                    break
                size_bytes += len(chunk)
                if size_bytes > size_limit:
                    limit_mb = size_limit / (1024 * 1024)
                    raise FileTooLargeError(
                        f"The uploaded file exceeds the {limit_mb:g} MB size limit."
                    )
                temporary_file.write(chunk)
                digest.update(chunk)

        if size_bytes == 0:
            raise EmptyFileError()

        detected_type = _detect_type(temporary_path, extension)
        normalized_extension = _normalized_extension(extension)
        if detected_type.removeprefix(".") != normalized_extension:
            raise UnsupportedFileTypeError(
                "The file content does not match its extension."
            )

        file_id = uuid.uuid4().hex
        stored_path = destination_dir / f"{file_id}.{normalized_extension}"
        result = StoredFile(
            file_id=file_id,
            stored_path=stored_path,
            original_filename=_sanitize_filename(original_filename),
            file_type=_EXTENSION_FILE_TYPES[extension],
            extension=normalized_extension,
            size_bytes=size_bytes,
            sha256=digest.hexdigest(),
        )
        temporary_path.replace(stored_path)
        return result
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _get_extension(filename: str) -> str:
    basename = re.split(r"[/\\]", filename)[-1]
    if "." not in basename:
        return ""
    return f".{basename.rsplit('.', 1)[1].lower()}"


def _detect_type(path: Path, extension: str) -> str:
    # Header checks only; readers detect corruption while parsing the full file.
    with path.open("rb") as file:
        header = file.read(_CHUNK_SIZE)

    if header.startswith(b"%PDF-"):
        return ".pdf"
    if header.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if header.startswith((b"II*\x00", b"MM\x00*")):
        return ".tiff"
    if header.startswith(_OLE2_SIGNATURE):
        return ".xls"

    if zipfile.is_zipfile(path):
        try:
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
        except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile) as error:
            raise CorruptedFileError("The uploaded ZIP file is corrupted.") from error
        if {"[Content_Types].xml", "xl/workbook.xml"}.issubset(names):
            return ".xlsx"
        raise UnsupportedFileTypeError(
            "The ZIP file does not contain the required Excel workbook files."
        )
    if header.startswith(b"PK"):
        raise CorruptedFileError("The uploaded ZIP file is corrupted.")

    if extension == ".csv":
        if b"\x00" in header:
            raise UnsupportedFileTypeError(
                "CSV file content must not contain null bytes."
            )
        for encoding in ("utf-8-sig", "utf-8", "latin-1"):
            try:
                header.decode(encoding)
                return ".csv"
            except UnicodeDecodeError:
                continue
        raise UnsupportedFileTypeError("CSV file content is not valid text.")

    raise UnsupportedFileTypeError(
        "The file content does not match a supported format."
    )


def _normalized_extension(extension: str) -> str:
    if extension == ".jpeg":
        return "jpg"
    if extension == ".tif":
        return "tiff"
    return extension.removeprefix(".")


def _sanitize_filename(filename: str) -> str:
    basename = re.split(r"[/\\]", filename)[-1]
    suffix = f".{basename.rsplit('.', 1)[1]}" if "." in basename else ""
    sanitized = re.sub(r"[^\w .-]", "_", basename)
    sanitized = re.sub(r"\.{2,}", ".", sanitized)
    if len(sanitized) > 120:
        sanitized = sanitized[: 120 - len(suffix)] + suffix
    return sanitized or f"upload{suffix}"
