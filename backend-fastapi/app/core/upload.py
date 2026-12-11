"""FileInterceptor('file', { limits: { fileSize: 10 MB } }) — multer single-file uploads, as NestJS wires them.

* multipart/form-data: text parts become the body (strings); the part named `file` becomes the file; a file part
  under any other name, or a second `file`, fails with 400 "Unexpected field - <name>"; a file over the limit fails
  with 413 "File too large" (approved code FILE_TOO_LARGE).
* any other content type: no file, and the body comes from the JSON / urlencoded body parsers.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import Request
from starlette.datastructures import UploadFile

from app.core.body import read_body
from app.core.errors import bad_request, payload_too_large

MAX_FILE_BYTES = 10 * 1024 * 1024


@dataclass
class UploadedFile:
    buffer: bytes
    originalname: str
    mimetype: str


async def read_upload(
    request: Request, field: str = "file", max_bytes: int | None = MAX_FILE_BYTES
) -> tuple[dict[str, Any], UploadedFile | None]:
    """max_bytes=None: FileInterceptor without limits (no 413)."""
    ctype = (request.headers.get("content-type") or "").lower()
    if not ctype.startswith("multipart/form-data"):
        body = await read_body(request)
        return (body if isinstance(body, dict) else {}), None
    form = await request.form()
    fields: dict[str, Any] = {}
    upload: UploadedFile | None = None
    for name, value in form.multi_items():
        if isinstance(value, UploadFile):
            if name != field or upload is not None:
                # multer LIMIT_UNEXPECTED_FILE carries the part's field name; Nest's transformException appends it
                raise bad_request(f"Unexpected field - {name}")
            data = await value.read()
            if max_bytes is not None and len(data) > max_bytes:
                raise payload_too_large()
            upload = UploadedFile(data, value.filename or "", value.content_type or "application/octet-stream")
        else:
            fields[name] = value
    return fields, upload
