"""Safe handling of user-uploaded images (profile pictures).

* hard size limit, read in chunks so a huge upload is never held in memory
* the *content* is checked by decoding it with Pillow (extension and the
  client-sent Content-Type are ignored)
* only JPEG / PNG / WebP, bounded pixel count (decompression bombs)
* the image is re-encoded from pixels: EXIF/GPS metadata, ICC tricks,
  appended payloads (polyglots) and animation frames are dropped
* files get random names and are only ever deleted inside the upload folder
"""
from __future__ import annotations

import io
import os
import uuid
from pathlib import Path
from typing import Optional

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_UPLOAD_BYTES = int(os.getenv("MAX_PROFILE_PICTURE_BYTES", str(2 * 1024 * 1024)))
MAX_PIXELS = 25_000_000  # e.g. 5000 x 5000
OUTPUT_SIZE = (512, 512)
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}

PROFILE_PICTURE_DIR = Path("app/static/uploads/profile_pictures")
PROFILE_PICTURE_URL_PREFIX = "/static/uploads/profile_pictures/"


class UploadRejected(ValueError):
    """The upload is not acceptable; the message is user-facing."""


def declared_body_size(headers, max_body: int) -> Optional[str]:
    """Check an upload request *before* its body is parsed.

    Starlette spools a multipart file completely (to memory, then a temp file)
    while parsing the form, so the size has to be enforced from the headers:
    a request without a valid ``Content-Length`` (e.g. chunked) is refused,
    as is one whose declared size exceeds ``max_body``. The server (h11 /
    httptools) never delivers more body than the declared length.

    Returns None when acceptable, else ``"length_required"`` or ``"too_large"``.
    """
    raw = (headers.get("content-length") or "").strip()
    if headers.get("transfer-encoding") or not raw.isdigit():
        return "length_required"
    if int(raw) > max_body:
        return "too_large"
    return None


def read_limited(fileobj, limit: int = MAX_UPLOAD_BYTES) -> bytes:
    buf = io.BytesIO()
    while True:
        chunk = fileobj.read(64 * 1024)
        if not chunk:
            break
        buf.write(chunk)
        if buf.tell() > limit:
            raise UploadRejected(f"File too large. The maximum size is {limit // (1024 * 1024)} MB.")
    return buf.getvalue()


def sanitize_image(data: bytes) -> bytes:
    """Validate ``data`` as an image and return a freshly encoded PNG/JPEG."""
    if not data:
        raise UploadRejected("The uploaded file is empty.")
    try:
        with Image.open(io.BytesIO(data)) as probe:
            fmt = probe.format
            width, height = probe.size
            probe.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as err:
        raise UploadRejected("The file is not a valid image. Only JPG, PNG and WebP are allowed.") from err
    if fmt not in ALLOWED_FORMATS:
        raise UploadRejected("Invalid file type. Only JPG, PNG and WebP are allowed.")
    if width * height > MAX_PIXELS:
        raise UploadRejected("The image dimensions are too large.")

    try:
        with Image.open(io.BytesIO(data)) as img:
            img = ImageOps.exif_transpose(img)  # keep orientation, then drop EXIF
            img.thumbnail(OUTPUT_SIZE)
            has_alpha = img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)
            out = io.BytesIO()
            if has_alpha:
                img.convert("RGBA").save(out, format="PNG", optimize=True)
            else:
                img.convert("RGB").save(out, format="JPEG", quality=85)
            return out.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as err:
        raise UploadRejected("The image could not be processed.") from err


def output_extension(encoded: bytes) -> str:
    return ".png" if encoded.startswith(b"\x89PNG") else ".jpg"


def store_profile_picture(fileobj, upload_dir: Optional[Path] = None) -> str:
    """Validate, re-encode and store an upload. Returns the public URL."""
    target_dir = Path(upload_dir or PROFILE_PICTURE_DIR)
    encoded = sanitize_image(read_limited(fileobj))
    target_dir.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}{output_extension(encoded)}"
    (target_dir / name).write_bytes(encoded)
    return PROFILE_PICTURE_URL_PREFIX + name


def delete_profile_picture_file(url: Optional[str], upload_dir: Optional[Path] = None) -> bool:
    """Delete a stored profile picture, but only one inside the upload folder."""
    if not url or not url.startswith(PROFILE_PICTURE_URL_PREFIX):
        return False  # external (OAuth) avatar or foreign path: never touch the filesystem
    target_dir = Path(upload_dir or PROFILE_PICTURE_DIR).resolve()
    candidate = (target_dir / url[len(PROFILE_PICTURE_URL_PREFIX):]).resolve()
    if candidate.parent != target_dir or not candidate.is_file():
        return False
    candidate.unlink()
    return True
