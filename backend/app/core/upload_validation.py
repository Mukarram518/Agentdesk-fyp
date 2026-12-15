"""Upload validation and secure storage key generation for AgentDesk.

Enforces:
- 5MB maximum file size limit.
- Rejection of 0-byte (empty) files.
- Supported file types: PDF (.pdf) and DOCX (.docx).
- Magic bytes / signature verification for PDF (%PDF-) and DOCX (PK\x03\x04 + WordML structure).
- Defense against disguised executables, invalid archives, and zip bombs.
- Cross-validation between file extension, MIME type, and binary signature.
- Server-side tenant-isolated storage key generation preventing directory traversal.
"""

from dataclasses import dataclass
import io
import re
from typing import Optional, Set, Union
import uuid
import zipfile
import zlib

from app.core.exceptions import AgentDeskException

# Constants
MAX_FILE_SIZE_BYTES: int = 5 * 1024 * 1024  # 5 MB
MAX_DOCX_UNCOMPRESSED_BYTES: int = 50 * 1024 * 1024  # 50 MB safety limit for uncompressed DOCX
MAX_DOCX_MEMBER_BYTES: int = 25 * 1024 * 1024  # 25 MB per-entry decompressed ceiling
MAX_DOCX_ENTRIES: int = 1000  # Maximum file count inside zip archive
MAX_DOCX_COMPRESSION_RATIO: float = 250.0  # Maximum uncompressed/compressed ratio for non-tiny entries
DOCX_RATIO_MIN_BYTES: int = 128 * 1024  # Enforce ratio check once decompressed size exceeds 128 KB
MAX_FILENAME_LENGTH: int = 255
_BIDI_CONTROL_CHARS: frozenset[str] = frozenset({
    "\u200e",
    "\u200f",
    "\u202a",
    "\u202b",
    "\u202c",
    "\u202d",
    "\u202e",
    "\u2066",
    "\u2067",
    "\u2068",
    "\u2069",
})

MIME_PDF: str = "application/pdf"
MIME_DOCX: str = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

ALLOWED_EXTENSIONS: Set[str] = {"pdf", "docx"}

ALLOWED_MIME_TYPES: Set[str] = {
    MIME_PDF,
    MIME_DOCX,
}

EXTENSION_TO_MIME = {
    "pdf": MIME_PDF,
    "docx": MIME_DOCX,
}

# Signatures
PDF_MAGIC_BYTES: bytes = b"%PDF-"
ZIP_MAGIC_BYTES: bytes = b"PK\x03\x04"


class UploadValidationError(ValueError, AgentDeskException):
    """Raised when an uploaded file violates security policies, format rules, or size limits."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class ValidatedUpload:
    """Immutable metadata container for a validated file upload."""

    filename: str
    extension: str
    mime_type: str
    size_bytes: int


def sanitize_uploaded_filename(filename: str) -> str:
    """Sanitizes a client-supplied filename and rejects path traversal or unsafe control chars."""
    if not isinstance(filename, str) or not filename.strip():
        raise UploadValidationError("Filename cannot be empty.")

    if "\x00" in filename:
        raise UploadValidationError("Invalid filename: null bytes are not permitted.")

    for ch in filename:
        code = ord(ch)
        if code < 32 or code == 127 or (128 <= code <= 159) or ch in _BIDI_CONTROL_CHARS:
            raise UploadValidationError("Invalid filename: unsafe control characters are not permitted.")

    raw_segments = re.split(r"[/\\]+", filename.strip())
    if any(seg == ".." for seg in raw_segments):
        raise UploadValidationError("Invalid filename: path traversal is not permitted.")

    clean_filename = raw_segments[-1].strip() if raw_segments else ""
    if not clean_filename or clean_filename in {".", ".."} or clean_filename.startswith("."):
        raise UploadValidationError("Invalid filename.")

    if len(clean_filename) > MAX_FILENAME_LENGTH:
        if "." in clean_filename:
            stem, ext = clean_filename.rsplit(".", 1)
            max_stem_len = MAX_FILENAME_LENGTH - len(ext) - 1
            if max_stem_len <= 0:
                raise UploadValidationError("Invalid filename.")
            truncated_stem = stem[:max_stem_len].rstrip(". ")
            if not truncated_stem:
                raise UploadValidationError("Invalid filename.")
            clean_filename = f"{truncated_stem}.{ext}"
        else:
            clean_filename = clean_filename[:MAX_FILENAME_LENGTH]

    return clean_filename


def validate_docx_zip_package(data: bytes) -> None:
    """Verifies DOCX ZIP integrity using bounded streaming decompression (never trusting headers alone)."""
    compressed_archive_size = max(len(data), 1)
    chunk_size = 65536

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infolist = zf.infolist()
            if not infolist:
                raise UploadValidationError("Invalid DOCX: archive contains no entries.")
            if len(infolist) > MAX_DOCX_ENTRIES:
                raise UploadValidationError(
                    f"Invalid DOCX: archive contains too many files ({len(infolist)} > {MAX_DOCX_ENTRIES})."
                )

            total_decompressed = 0
            names: Set[str] = set()

            for info in infolist:
                member_name = info.filename
                if (
                    not member_name
                    or "\x00" in member_name
                    or member_name.startswith("/")
                    or member_name.startswith("\\")
                    or ":" in member_name
                    or "\\" in member_name
                    or ".." in member_name
                ):
                    raise UploadValidationError("Invalid DOCX: archive contains unsafe file paths.")

                if info.file_size > MAX_DOCX_MEMBER_BYTES:
                    raise UploadValidationError(
                        f"Invalid DOCX: archive member exceeds limit of {MAX_DOCX_MEMBER_BYTES} bytes."
                    )

                entry_decompressed = 0
                compressed_entry_size = max(int(getattr(info, "compress_size", 0) or 0), 1)

                with zf.open(info, "r") as member_stream:
                    while True:
                        chunk = member_stream.read(chunk_size)
                        if not chunk:
                            break
                        chunk_len = len(chunk)
                        entry_decompressed += chunk_len
                        total_decompressed += chunk_len

                        if entry_decompressed > MAX_DOCX_MEMBER_BYTES:
                            raise UploadValidationError(
                                f"Invalid DOCX: archive member exceeds limit of {MAX_DOCX_MEMBER_BYTES} bytes."
                            )

                        if total_decompressed > MAX_DOCX_UNCOMPRESSED_BYTES:
                            raise UploadValidationError(
                                f"Invalid DOCX: uncompressed size exceeds limit of {MAX_DOCX_UNCOMPRESSED_BYTES} bytes."
                            )

                        if (
                            entry_decompressed > DOCX_RATIO_MIN_BYTES
                            and (entry_decompressed / compressed_entry_size) > MAX_DOCX_COMPRESSION_RATIO
                        ):
                            raise UploadValidationError(
                                "Invalid DOCX: archive compression ratio exceeds safety limit."
                            )

                        if (
                            total_decompressed > DOCX_RATIO_MIN_BYTES
                            and (total_decompressed / compressed_archive_size) > MAX_DOCX_COMPRESSION_RATIO
                        ):
                            raise UploadValidationError(
                                "Invalid DOCX: archive compression ratio exceeds safety limit."
                            )

                if info.file_size != entry_decompressed:
                    raise UploadValidationError(
                        "Invalid DOCX: archive entry size mismatch."
                    )

                names.add(member_name)

            # OpenXML DOCX packages MUST contain [Content_Types].xml and word/document.xml
            if "[Content_Types].xml" not in names:
                raise UploadValidationError("Invalid DOCX: missing '[Content_Types].xml' manifest.")

            if "word/document.xml" not in names:
                raise UploadValidationError("Invalid DOCX: missing 'word/document.xml' content stream.")

    except UploadValidationError:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, zlib.error, EOFError, OSError):
        raise UploadValidationError("Invalid DOCX: corrupted or invalid ZIP archive.")


def _validate_docx_zip_structure(data: bytes) -> None:
    """Backward-compatible wrapper for DOCX package verification."""
    validate_docx_zip_package(data)


def validate_upload(
    data: bytes,
    filename: str,
    content_type: Optional[str] = None,
) -> ValidatedUpload:
    """Validates an uploaded file against size, extension, MIME, and magic-byte constraints.

    Args:
        data: Raw file byte content.
        filename: Original file name provided by the client.
        content_type: Optional MIME type reported in the HTTP upload header.

    Returns:
        ValidatedUpload dataclass with verified metadata.

    Raises:
        UploadValidationError: If validation fails.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise UploadValidationError("Uploaded file content must be bytes.")

    size_bytes = len(data)

    # 1. Size Validation
    if size_bytes == 0:
        raise UploadValidationError("Uploaded file is empty (0 bytes).")

    if size_bytes > MAX_FILE_SIZE_BYTES:
        raise UploadValidationError(
            f"File size ({size_bytes} bytes) exceeds maximum allowed limit of 5 MB ({MAX_FILE_SIZE_BYTES} bytes)."
        )

    # 2. Filename & Extension Validation
    clean_filename = sanitize_uploaded_filename(filename)

    # Extract extension (after final period)
    if "." not in clean_filename:
        raise UploadValidationError(f"File '{clean_filename}' is missing an extension.")

    raw_ext = clean_filename.rsplit(".", 1)[-1].lower()
    if raw_ext not in ALLOWED_EXTENSIONS:
        allowed_list = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise UploadValidationError(
            f"Unsupported file extension '.{raw_ext}'. Allowed extensions are: {allowed_list}."
        )

    expected_mime = EXTENSION_TO_MIME[raw_ext]

    # 3. Content Type Cross-Validation
    if content_type:
        normalized_mime = content_type.lower().split(";")[0].strip()
        # Disallow explicit mismatch (e.g., claiming image/png or text/plain for a pdf)
        generic_mimes = {"application/octet-stream", "binary/octet-stream"}
        if normalized_mime not in generic_mimes and normalized_mime != expected_mime:
            raise UploadValidationError(
                f"MIME type mismatch: extension '.{raw_ext}' expects '{expected_mime}', "
                f"but received '{normalized_mime}'."
            )

    # 4. Binary Signature / Magic Bytes Validation
    if raw_ext == "pdf":
        if not data.startswith(PDF_MAGIC_BYTES):
            raise UploadValidationError("Invalid PDF: missing '%PDF-' header signature.")
    elif raw_ext == "docx":
        if not data.startswith(ZIP_MAGIC_BYTES):
            raise UploadValidationError("Invalid DOCX: missing standard ZIP header signature.")
        _validate_docx_zip_structure(data)

    return ValidatedUpload(
        filename=clean_filename,
        extension=raw_ext,
        mime_type=expected_mime,
        size_bytes=size_bytes,
    )


def generate_storage_key(
    business_id: Union[uuid.UUID, str],
    file_id: Union[uuid.UUID, str],
    extension: str,
) -> str:
    """Generates a secure, tenant-scoped storage key for an uploaded file.

    Format:
        business/{business_id}/knowledge/{file_id}/{random_uuid}.{extension}

    Security guarantees:
    - Never embeds user-supplied original filenames in keys.
    - Validates business_id and file_id as valid UUIDs.
    - Validates extension against approved types ('pdf', 'docx').
    - Produces normalized POSIX-style relative path.

    Args:
        business_id: UUID of the owning business.
        file_id: UUID of the KnowledgeFile database record.
        extension: File extension ('pdf' or 'docx').

    Returns:
        Safe relative storage key string.

    Raises:
        ValueError: If UUIDs are invalid or extension is not allowed.
    """
    # Validate business_id UUID
    try:
        biz_uuid = uuid.UUID(str(business_id))
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"Invalid business_id: '{business_id}' is not a valid UUID.")

    # Validate file_id UUID
    try:
        file_uuid = uuid.UUID(str(file_id))
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"Invalid file_id: '{file_id}' is not a valid UUID.")

    # Validate extension
    if not isinstance(extension, str):
        raise ValueError(f"Invalid extension: expected string, got {type(extension)}.")

    norm_ext = extension.lstrip(".").lower().strip()
    if norm_ext not in ALLOWED_EXTENSIONS:
        allowed_list = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise ValueError(f"Unsupported file extension '{extension}'. Allowed: {allowed_list}.")

    random_filename = uuid.uuid4().hex

    return f"business/{biz_uuid}/knowledge/{file_uuid}/{random_filename}.{norm_ext}"
