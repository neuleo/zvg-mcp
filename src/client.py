"""HTTP client for zvg-portal.de with Referer handling, throttling, and local PDF caching."""

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode

import httpx

from .constants import BUNDESLAENDER
from .models import ZvgDetail, ZvgSummary
from .parser import (
    BASE_URL,
    parse_courts_from_search_page,
    parse_detail_page,
    parse_search_results,
)

logger = logging.getLogger("zvg-mcp.client")

DEFAULT_CACHE_DIR = os.environ.get("ZVG_CACHE_DIR", os.path.expanduser("~/.cache/zvg-mcp"))


class ZvgPortalClient:
    """Async client for querying zvg-portal.de and caching downloaded PDFs."""

    def __init__(
        self,
        cache_dir: Optional[str] = None,
        min_request_interval: float = 0.7,
        timeout: float = 30.0,
    ):
        self.cache_dir = Path(cache_dir or DEFAULT_CACHE_DIR)
        self.pdf_dir = self.cache_dir / "pdfs"
        self.pdf_dir.mkdir(parents=True, exist_ok=True)
        self.min_request_interval = min_request_interval
        self.timeout = httpx.Timeout(connect=10.0, read=25.0, write=10.0, pool=10.0)
        self._last_request_ts = 0.0
        self._rate_lock = asyncio.Lock()
        self._courts_cache: Optional[dict[str, list[dict[str, str]]]] = None
        self._headers = {
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Referer": f"{BASE_URL}?button=Suchen",
            "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
        }

    async def _throttle(self) -> None:
        async with self._rate_lock:
            now = time.monotonic()
            elapsed = now - self._last_request_ts
            if elapsed < self.min_request_interval:
                await asyncio.sleep(self.min_request_interval - elapsed)
            self._last_request_ts = time.monotonic()

    async def _get(self, url: str) -> httpx.Response:
        await self._throttle()
        async with httpx.AsyncClient(
            headers=self._headers,
            timeout=self.timeout,
            follow_redirects=True,
        ) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            return resp

    async def _post(self, url: str, data: list[tuple[str, str]]) -> httpx.Response:
        await self._throttle()
        encoded = urlencode(data).encode("utf-8")
        headers = {**self._headers, "Content-Type": "application/x-www-form-urlencoded"}
        async with httpx.AsyncClient(
            headers=headers,
            timeout=self.timeout,
            follow_redirects=True,
        ) as client:
            resp = await client.post(url, content=encoded)
            resp.raise_for_status()
            return resp

    @staticmethod
    def _decode_html(raw: bytes) -> str:
        """Decode UTF-8 pages while tolerating stray cp1252/latin-1 bytes without corrupting valid UTF-8."""
        out: list[str] = []
        i = 0
        n = len(raw)
        while i < n:
            try:
                out.append(raw[i:].decode("utf-8"))
                break
            except UnicodeDecodeError as exc:
                if exc.start > 0:
                    out.append(raw[i : i + exc.start].decode("utf-8"))
                bad = raw[i + exc.start : i + exc.end]
                out.append(bad.decode("cp1252", errors="replace"))
                i += exc.end
        return "".join(out)

    async def get_courts(self, force_refresh: bool = False) -> dict[str, list[dict[str, str]]]:
        """Fetch and cache the official court lists per Bundesland."""
        if self._courts_cache is not None and not force_refresh:
            return self._courts_cache
        resp = await self._get(f"{BASE_URL}?button=Termine+suchen")
        html = self._decode_html(resp.content)
        self._courts_cache = parse_courts_from_search_page(html)
        return self._courts_cache

    async def search_state(
        self,
        land_abk: str,
        ger_id: str = "0",
        ger_name: str = "-- Alle Amtsgerichte --",
        order_by: str = "2",
        art: str = "",
        obj_types: Optional[list[str]] = None,
        obj_text: str = "",
        plz: str = "",
        ort: str = "",
        ortsteil: str = "",
        strasse: str = "",
        hnr: str = "",
        vtermin: str = "",
        btermin: str = "",
        az1: str = "",
        az2: str = "",
        az3: str = "",
        az4: str = "",
    ) -> tuple[Optional[int], list[ZvgSummary]]:
        """Run a full search for one Bundesland (using &all=1 to retrieve all matches)."""
        land = land_abk.lower().strip()
        if land not in BUNDESLAENDER:
            raise ValueError(f"Unbekanntes Bundesland '{land_abk}'. Erlaubt: {', '.join(BUNDESLAENDER)}")

        form_data: list[tuple[str, str]] = [
            ("ger_name", ger_name),
            ("order_by", order_by),
            ("land_abk", land),
            ("ger_id", ger_id or "0"),
            ("az1", az1),
            ("az2", az2),
            ("az3", az3),
            ("az4", az4),
            ("art", art),
            ("obj", obj_text),
            ("str", strasse),
            ("hnr", hnr),
            ("plz", plz),
            ("ort", ort),
            ("ortsteil", ortsteil),
            ("vtermin", vtermin),
            ("btermin", btermin),
        ]
        if obj_types:
            for o in obj_types:
                form_data.append(("obj_arr[]", str(o)))

        resp = await self._post(f"{BASE_URL}?button=Suchen&all=1", data=form_data)
        html = self._decode_html(resp.content)
        return parse_search_results(html, land)

    async def get_detail(self, zvg_id: str, land_abk: str) -> Optional[ZvgDetail]:
        """Fetch full auction details and attachment metadata."""
        land = land_abk.lower().strip()
        url = f"{BASE_URL}?button=showZvg&zvg_id={zvg_id}&land_abk={land}"
        resp = await self._get(url)
        html = self._decode_html(resp.content)
        return parse_detail_page(html, zvg_id=str(zvg_id), land_abk=land)

    def get_pdf_cache_path(self, land_abk: str, zvg_id: str, file_id: str) -> Path:
        return self.pdf_dir / f"{land_abk.lower()}_{zvg_id}_{file_id}.pdf"

    async def download_attachment(
        self,
        land_abk: str,
        zvg_id: str,
        file_id: str,
        force_refresh: bool = False,
    ) -> Path:
        """Download an attachment PDF (or return cached file if already present)."""
        land = land_abk.lower().strip()
        target = self.get_pdf_cache_path(land, str(zvg_id), str(file_id))
        if target.exists() and target.stat().st_size > 100 and not force_refresh:
            return target

        url = f"{BASE_URL}?button=showAnhang&land_abk={land}&file_id={file_id}&zvg_id={zvg_id}"
        resp = await self._get(url)
        content = resp.content
        if len(content) < 20 or content.strip().lower() == b"error":
            raise RuntimeError(f"zvg-portal.de lieferte Fehler beim Laden von Anhang file_id={file_id}")
        target.write_bytes(content)
        return target
