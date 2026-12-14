import hashlib
import io
import zipfile
from pathlib import Path

import pytest

from app.errors import (
    CorruptedFileError,
    EmptyFileError,
    FileTooLargeError,
    UnsupportedFileTypeError,
)
from app.processing.models import FileType
from app.processing.upload import StoredFile, save_upload


def make_xlsx() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("xl/workbook.xml", "<workbook/>")
    return buffer.getvalue()


VALID_UPLOADS = [
    ("document.pdf", b"%PDF-1.7\n", FileType.pdf, "pdf"),
    ("photo.jpg", b"\xff\xd8\xffimage", FileType.image, "jpg"),
    ("photo.jpeg", b"\xff\xd8\xffimage", FileType.image, "jpg"),
    ("photo.png", b"\x89PNG\r\n\x1a\nimage", FileType.image, "png"),
    ("photo.tif", b"II*\x00image", FileType.image, "tiff"),
    ("photo.tiff", b"MM\x00*image", FileType.image, "tiff"),
    ("book.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", FileType.xls, "xls"),
    ("book.xlsx", make_xlsx(), FileType.xlsx, "xlsx"),
    ("table.csv", b"name,amount\nPaper,10\n", FileType.csv, "csv"),
]


def _zip_without_excel() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", "<document/>")
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("filename", "content", "file_type", "extension"),
    VALID_UPLOADS,
)
def test_save_upload_valid_types(
    tmp_path: Path,
    filename: str,
    content: bytes,
    file_type: FileType,
    extension: str,
) -> None:
    result = save_upload(
        io.BytesIO(content),
        filename,
        upload_dir=tmp_path,
        max_bytes=1024 * 1024,
    )

    assert isinstance(result, StoredFile)
    assert result.file_type is file_type
    assert result.extension == extension
    assert result.size_bytes == len(content)
    assert result.sha256 == hashlib.sha256(content).hexdigest()
    assert result.stored_path.parent == tmp_path
    assert result.stored_path.is_file()
    assert result.stored_path.read_bytes() == content


@pytest.mark.parametrize(
    ("filename", "content", "error_type", "max_bytes"),
    [
        ("empty.pdf", b"", EmptyFileError, 100),
        ("large.pdf", b"%PDF-" + b"x" * 20, FileTooLargeError, 10),
        ("program.exe", b"data", UnsupportedFileTypeError, 100),
        ("mismatch.pdf", b"\x89PNG\r\n\x1a\nimage", UnsupportedFileTypeError, 100),
        ("not-excel.xlsx", _zip_without_excel(), UnsupportedFileTypeError, 1024),
        ("binary.csv", b"col1\x00col2", UnsupportedFileTypeError, 100),
    ],
)
def test_rejected_uploads_leave_no_files(
    tmp_path: Path,
    filename: str,
    content: bytes,
    error_type: type[Exception],
    max_bytes: int,
) -> None:
    with pytest.raises(error_type) as error:
        save_upload(
            io.BytesIO(content),
            filename,
            upload_dir=tmp_path,
            max_bytes=max_bytes,
        )

    assert list(tmp_path.iterdir()) == []
    if error_type is FileTooLargeError:
        assert "MB" in str(error.value)


def test_unsupported_extension_is_rejected_before_reading_the_stream(
    tmp_path: Path,
) -> None:
    class ExplodingStream:
        def read(self, size: int = -1) -> bytes:
            raise AssertionError("stream should not be read")

    with pytest.raises(UnsupportedFileTypeError):
        save_upload(
            ExplodingStream(),
            "malware.exe",
            upload_dir=tmp_path,
            max_bytes=100,
        )

    assert list(tmp_path.iterdir()) == []


def test_path_traversal_name_is_sanitized_and_stays_inside_upload_dir(
    tmp_path: Path,
) -> None:
    result = save_upload(
        io.BytesIO(b"%PDF-1.7\n"),
        "../../etc/passwd.pdf",
        upload_dir=tmp_path,
        max_bytes=1024,
    )

    assert result.original_filename == "passwd.pdf"
    assert result.stored_path.parent == tmp_path


def test_uppercase_extension_is_accepted(tmp_path: Path) -> None:
    result = save_upload(
        io.BytesIO(b"%PDF-1.7\n"),
        "DOCUMENT.PDF",
        upload_dir=tmp_path,
        max_bytes=1024,
    )

    assert result.extension == "pdf"
    assert result.file_type is FileType.pdf


def test_same_content_gets_unique_stored_names(tmp_path: Path) -> None:
    content = b"%PDF-1.7\n"
    first = save_upload(
        io.BytesIO(content), "first.pdf", upload_dir=tmp_path, max_bytes=1024
    )
    second = save_upload(
        io.BytesIO(content), "second.pdf", upload_dir=tmp_path, max_bytes=1024
    )

    assert first.stored_path != second.stored_path
    assert first.file_id != second.file_id
    assert first.sha256 == second.sha256 == hashlib.sha256(content).hexdigest()


def test_broken_zip_raises_corrupted_file_error_and_is_removed(tmp_path: Path) -> None:
    with pytest.raises(CorruptedFileError):
        save_upload(
            io.BytesIO(b"PK\x03\x04broken"),
            "broken.xlsx",
            upload_dir=tmp_path,
            max_bytes=1024,
        )

    assert list(tmp_path.iterdir()) == []


def test_stream_error_removes_temporary_file(tmp_path: Path) -> None:
    class BrokenStream(io.BytesIO):
        def read(self, size: int = -1) -> bytes:
            del size
            raise OSError("read failed")

    with pytest.raises(OSError, match="read failed"):
        save_upload(
            BrokenStream(),
            "document.pdf",
            upload_dir=tmp_path,
            max_bytes=1024,
        )

    assert list(tmp_path.iterdir()) == []
