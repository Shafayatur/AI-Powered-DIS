class ProcessingError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


class UnsupportedFileTypeError(ProcessingError):
    def __init__(
        self, message: str = "This file type is not supported."
    ) -> None:
        super().__init__("UNSUPPORTED_FILE_TYPE", message)


class FileTooLargeError(ProcessingError):
    def __init__(self, message: str = "This file exceeds the upload size limit.") -> None:
        super().__init__("FILE_TOO_LARGE", message)


class EmptyFileError(ProcessingError):
    def __init__(self, message: str = "The uploaded file is empty.") -> None:
        super().__init__("EMPTY_FILE", message)


class CorruptedFileError(ProcessingError):
    def __init__(self, message: str = "The file could not be read because it is corrupted.") -> None:
        super().__init__("CORRUPTED_FILE", message)


class PasswordProtectedError(ProcessingError):
    def __init__(
        self, message: str = "The file is password-protected and cannot be processed."
    ) -> None:
        super().__init__("PASSWORD_PROTECTED", message)


class OCRError(ProcessingError):
    def __init__(
        self, message: str = "Text could not be extracted from the image."
    ) -> None:
        super().__init__("OCR_FAILED", message)
