"""PDF text extraction with Tesseract OCR fallback and JPEG image extraction/rendering."""

import hashlib
import io
import logging
import os
import re
import shutil
from pathlib import Path
from typing import Optional

import pymupdf as fitz
from PIL import Image

from .models import ExtractedImageInfo

logger = logging.getLogger("zvg-mcp.documents")

try:
    import pytesseract
except ImportError:  # pragma: no cover
    pytesseract = None


def is_tesseract_available() -> bool:
    return pytesseract is not None and shutil.which("tesseract") is not None


def _is_text_unreadable(text: str, min_chars: int = 40) -> bool:
    """Detect empty scans OR broken font encodings (e.g. Unicode Private-Use-Area glyphs)."""
    stripped = (text or "").strip()
    if len(stripped) < min_chars:
        return True
    non_ws = [ch for ch in stripped if not ch.isspace()]
    if not non_ws:
        return True
    total = len(non_ws)
    garbled = sum(
        1
        for ch in non_ws
        if (0xE000 <= ord(ch) <= 0xF8FF) or ch == "\ufffd" or (ord(ch) < 32)
    )
    if garbled / total > 0.10:
        return True
    readable_alnum = sum(
        1
        for ch in non_ws
        if ("a" <= ch.lower() <= "z") or ("0" <= ch <= "9") or ch in "äöüßÄÖÜ"
    )
    return (readable_alnum / total) < 0.35


def _ocr_page(page: fitz.Page, dpi: int = 150, lang: str = "deu") -> tuple[str, Optional[str]]:
    """Render a PDF page to an image and run Tesseract OCR. Returns (text, warning)."""
    if not is_tesseract_available():
        return "", "OCR nicht verfügbar (tesseract binary nicht installiert)"
    pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csRGB)
    img = Image.open(io.BytesIO(pix.tobytes("png")))
    try:
        text = pytesseract.image_to_string(img, lang=lang)
        return text.strip(), None
    except Exception as exc:
        if lang != "eng":
            try:
                text = pytesseract.image_to_string(img, lang="eng")
                return text.strip(), f"OCR-Fallback auf 'eng' ({exc})"
            except Exception as exc2:
                return "", f"OCR fehlgeschlagen: {exc2}"
        return "", f"OCR fehlgeschlagen: {exc}"


def extract_pdf_text(
    pdf_path: Path,
    start_page: int = 1,
    end_page: Optional[int] = None,
    max_pages: int = 10,
    use_ocr: bool = True,
    ocr_min_chars: int = 40,
    max_ocr_pages: int = 10,
    keywords: Optional[list[str]] = None,
) -> dict:
    """
    Extract text from a PDF page-by-page with automatic OCR fallback for scanned pages.
    If keywords are given, returns only pages/snippets matching any keyword.
    """
    doc = fitz.open(str(pdf_path))
    try:
        total_pages = len(doc)
        if total_pages == 0:
            return {
                "total_pages": 0,
                "pages_read": [],
                "ocr_pages": [],
                "warnings": ["PDF enthält 0 Seiten."],
                "text": "",
            }

        s_idx = max(0, start_page - 1)
        if end_page is not None:
            e_idx = min(total_pages - 1, end_page - 1)
        else:
            e_idx = min(total_pages - 1, s_idx + max(1, max_pages) - 1)

        ocr_pages: list[int] = []
        pages_read: list[int] = []
        warnings: list[str] = []
        ocr_count = 0
        chunks: list[str] = []
        kw_lower = [k.strip().lower() for k in (keywords or []) if k.strip()]

        for idx in range(s_idx, e_idx + 1):
            page_num = idx + 1
            page = doc[idx]
            raw_text = (page.get_text("text") or "").strip()
            used_ocr = False

            if _is_text_unreadable(raw_text, min_chars=ocr_min_chars) and use_ocr:
                if ocr_count < max_ocr_pages:
                    ocr_text, warn = _ocr_page(page)
                    ocr_count += 1
                    if warn and warn not in warnings:
                        warnings.append(warn)
                    if ocr_text:
                        raw_text = ocr_text
                        used_ocr = True
                        ocr_pages.append(page_num)
                else:
                    msg = f"OCR-Limit ({max_ocr_pages} Seiten) erreicht; weitere Scan-Seiten übersprungen."
                    if msg not in warnings:
                        warnings.append(msg)

            pages_read.append(page_num)
            tag = " [OCR]" if used_ocr else ""

            if kw_lower:
                low = raw_text.lower()
                matched = [k for k in kw_lower if k in low]
                if not matched:
                    continue
                # Extract focused context windows around matches
                snippets = []
                for k in matched:
                    for m in re.finditer(re.escape(k), low):
                        start = max(0, m.start() - 250)
                        end = min(len(raw_text), m.end() + 400)
                        snippets.append(raw_text[start:end].strip())
                merged = "\n...\n".join(dict.fromkeys(snippets))
                chunks.append(f"--- Seite {page_num}{tag} (Treffer: {', '.join(matched)}) ---\n{merged}")
            else:
                chunks.append(f"--- Seite {page_num}{tag} ---\n{raw_text}")

        next_start = (e_idx + 2) if (e_idx + 1) < total_pages else None
        return {
            "total_pages": total_pages,
            "start_page": s_idx + 1,
            "end_page": e_idx + 1,
            "next_start_page": next_start,
            "pages_read": pages_read,
            "ocr_pages": ocr_pages,
            "warnings": warnings,
            "text": "\n\n".join(chunks),
        }
    finally:
        doc.close()


def _save_jpeg_resized(img: Image.Image, target_path: Path, max_dim: int = 1280, quality: int = 85) -> tuple[int, int, int]:
    """Convert to RGB, downscale if needed, save as JPEG, return (w, h, bytes)."""
    if img.mode not in ("RGB",):
        img = img.convert("RGB")
    w, h = img.size
    if max(w, h) > max_dim:
        scale = max_dim / float(max(w, h))
        new_size = (max(1, int(w * scale)), max(1, int(h * scale)))
        img = img.resize(new_size, Image.Resampling.LANCZOS)
        w, h = img.size
    target_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(target_path), format="JPEG", quality=quality, optimize=True)
    return w, h, target_path.stat().st_size


def extract_images_from_pdf(
    pdf_path: Path,
    output_dir: Path,
    land_abk: str,
    zvg_id: str,
    source_file_id: str,
    source_filename: str,
    source_category: str,
    min_dim: int = 150,
    max_dim: int = 1280,
    render_fallback_if_empty: bool = True,
    base_url: Optional[str] = None,
) -> list[ExtractedImageInfo]:
    """
    Extract embedded photos from a PDF (or render pages if fallback enabled and no embedded photos found).
    Deduplicates identical images by SHA-256 hash.
    """
    doc = fitz.open(str(pdf_path))
    results: list[ExtractedImageInfo] = []
    seen_hashes: set[str] = set()
    output_dir.mkdir(parents=True, exist_ok=True)

    try:
        for page_idx in range(len(doc)):
            page_num = page_idx + 1
            page = doc[page_idx]
            img_list = page.get_images(full=True)
            page_extracted = 0

            for img_idx, img_info in enumerate(img_list):
                xref = img_info[0]
                try:
                    extracted = doc.extract_image(xref)
                except Exception:
                    continue
                if not extracted or not extracted.get("image"):
                    continue
                w = extracted.get("width", 0)
                h = extracted.get("height", 0)
                if w < min_dim or h < min_dim:
                    continue

                raw_bytes = extracted["image"]
                digest = hashlib.sha256(raw_bytes).hexdigest()[:12]
                if digest in seen_hashes:
                    continue
                seen_hashes.add(digest)

                try:
                    pil_img = Image.open(io.BytesIO(raw_bytes))
                except Exception:
                    continue

                fname = f"f{source_file_id}_p{page_num}_i{img_idx + 1}_{digest}.jpg"
                out_path = output_dir / fname
                if not out_path.exists():
                    rw, rh, fsize = _save_jpeg_resized(pil_img, out_path, max_dim=max_dim)
                else:
                    with Image.open(out_path) as existing:
                        rw, rh = existing.size
                    fsize = out_path.stat().st_size

                http_url = (
                    f"{base_url.rstrip('/')}/images/{land_abk}/{zvg_id}/{fname}"
                    if base_url
                    else None
                )
                results.append(
                    ExtractedImageInfo(
                        image_id=digest,
                        filename=fname,
                        source_file_id=source_file_id,
                        source_filename=source_filename,
                        source_category=source_category,
                        page_number=page_num,
                        width=rw,
                        height=rh,
                        size_bytes=fsize,
                        local_path=str(out_path),
                        http_url=http_url,
                    )
                )
                page_extracted += 1

            # Fallback for Foto*.pdf pages without extractable image streams
            if page_extracted == 0 and render_fallback_if_empty and source_category == "foto":
                pix = page.get_pixmap(dpi=150, colorspace=fitz.csRGB)
                raw_png = pix.tobytes("png")
                digest = hashlib.sha256(raw_png).hexdigest()[:12]
                if digest not in seen_hashes:
                    seen_hashes.add(digest)
                    pil_img = Image.open(io.BytesIO(raw_png))
                    fname = f"f{source_file_id}_p{page_num}_render_{digest}.jpg"
                    out_path = output_dir / fname
                    if not out_path.exists():
                        rw, rh, fsize = _save_jpeg_resized(pil_img, out_path, max_dim=max_dim)
                    else:
                        with Image.open(out_path) as existing:
                            rw, rh = existing.size
                        fsize = out_path.stat().st_size
                    http_url = (
                        f"{base_url.rstrip('/')}/images/{land_abk}/{zvg_id}/{fname}"
                        if base_url
                        else None
                    )
                    results.append(
                        ExtractedImageInfo(
                            image_id=digest,
                            filename=fname,
                            source_file_id=source_file_id,
                            source_filename=source_filename,
                            source_category=source_category,
                            page_number=page_num,
                            width=rw,
                            height=rh,
                            size_bytes=fsize,
                            local_path=str(out_path),
                            http_url=http_url,
                        )
                    )
    finally:
        doc.close()

    return results


def render_pdf_pages_to_jpegs(
    pdf_path: Path,
    output_dir: Path,
    land_abk: str,
    zvg_id: str,
    source_file_id: str,
    source_filename: str,
    source_category: str,
    pages: list[int],
    dpi: int = 150,
    max_dim: int = 1400,
    base_url: Optional[str] = None,
) -> list[ExtractedImageInfo]:
    """Render specific 1-based PDF pages (e.g. floor plans / site maps) as JPEGs."""
    doc = fitz.open(str(pdf_path))
    output_dir.mkdir(parents=True, exist_ok=True)
    results: list[ExtractedImageInfo] = []
    try:
        total = len(doc)
        for page_num in pages:
            if page_num < 1 or page_num > total:
                continue
            page = doc[page_num - 1]
            pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csRGB)
            pil_img = Image.open(io.BytesIO(pix.tobytes("png")))
            fname = f"f{source_file_id}_page_{page_num}_dpi{dpi}.jpg"
            out_path = output_dir / fname
            if not out_path.exists():
                rw, rh, fsize = _save_jpeg_resized(pil_img, out_path, max_dim=max_dim)
            else:
                with Image.open(out_path) as existing:
                    rw, rh = existing.size
                fsize = out_path.stat().st_size
            http_url = (
                f"{base_url.rstrip('/')}/images/{land_abk}/{zvg_id}/{fname}"
                if base_url
                else None
            )
            results.append(
                ExtractedImageInfo(
                    image_id=f"page_{source_file_id}_{page_num}",
                    filename=fname,
                    source_file_id=source_file_id,
                    source_filename=source_filename,
                    source_category=source_category,
                    page_number=page_num,
                    width=rw,
                    height=rh,
                    size_bytes=fsize,
                    local_path=str(out_path),
                    http_url=http_url,
                )
            )
    finally:
        doc.close()
    return results
