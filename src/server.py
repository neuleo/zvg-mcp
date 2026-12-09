"""
ZVG-Portal MCP Server (zvg-portal.de).
Provides foreclosure auction search (with offline German PLZ radius filtering),
full detail retrieval, PDF/OCR document reading, image extraction/rendering
for AI visual tools (both native MCP ImageContent and HTTP image URLs),
and SQLite cron diffing for automated monitoring via MCPHub / Hermes.
"""

import argparse
import asyncio
import base64
import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Optional

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ImageContent, TextContent
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse

from .client import DEFAULT_CACHE_DIR, ZvgPortalClient
from .constants import BUNDESLAENDER, OBJEKTART_ALIASES, OBJEKTARTEN, ORDER_BY_OPTIONS, VERFAHRENSARTEN
from .cron_cache import ZvgCronCache
from .documents import (
    extract_images_from_pdf,
    extract_pdf_text,
    is_tesseract_available,
    render_pdf_pages_to_jpegs,
)
from .geo import GeoIndex
from .models import ExtractedImageInfo, ZvgSummary

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("zvg-mcp")

CACHE_DIR = Path(os.environ.get("ZVG_CACHE_DIR", DEFAULT_CACHE_DIR))
IMAGES_DIR = CACHE_DIR / "images"
IMAGES_DIR.mkdir(parents=True, exist_ok=True)
PUBLIC_BASE_URL = os.environ.get("ZVG_PUBLIC_BASE_URL", "").strip()

client = ZvgPortalClient(cache_dir=str(CACHE_DIR))
cron_cache = ZvgCronCache(db_path=str(CACHE_DIR / "cron_cache.db"))
geo_index = GeoIndex()

app = MCPServer("zvg-mcp")

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


@app.custom_route("/images/{land_abk}/{zvg_id}/{filename}", methods=["GET"])
async def serve_cached_image(request: Request):
    """Serve extracted JPEG images over HTTP for external vision tools."""
    land = request.path_params.get("land_abk", "")
    zvg_id = request.path_params.get("zvg_id", "")
    filename = request.path_params.get("filename", "")

    if not (
        _SAFE_SEGMENT_RE.match(land)
        and _SAFE_SEGMENT_RE.match(zvg_id)
        and _SAFE_SEGMENT_RE.match(filename)
        and filename.lower().endswith(".jpg")
    ):
        return JSONResponse({"error": "Invalid image path"}, status_code=400)

    target = (IMAGES_DIR / f"{land.lower()}_{zvg_id}" / filename).resolve()
    base = IMAGES_DIR.resolve()
    if not str(target).startswith(str(base) + os.sep) or not target.is_file():
        return JSONResponse({"error": "Image not found"}, status_code=404)

    return FileResponse(str(target), media_type="image/jpeg")


def _resolve_object_types(obj_types: Optional[list[str]]) -> list[str]:
    if not obj_types:
        return []
    resolved: list[str] = []
    for raw in obj_types:
        val = str(raw).strip()
        if val in OBJEKTARTEN:
            resolved.append(val)
        elif val.lower() in OBJEKTART_ALIASES:
            resolved.extend(OBJEKTART_ALIASES[val.lower()])
    # Deduplicate preserving order
    return list(dict.fromkeys(resolved))


def _resolve_states(
    states: Optional[list[str]],
    center_plz: Optional[str],
    radius_km: Optional[float],
) -> list[str]:
    if states:
        normalized = [s.lower().strip() for s in states if s.strip()]
        if "all" in normalized:
            return list(BUNDESLAENDER.keys())
        for s in normalized:
            if s not in BUNDESLAENDER:
                raise ValueError(f"Unbekanntes Bundesland '{s}'. Erlaubt: {', '.join(BUNDESLAENDER)}")
        return list(dict.fromkeys(normalized))

    if center_plz and radius_km is not None:
        return geo_index.states_within_radius(center_plz, float(radius_km))

    if center_plz:
        entry = geo_index.lookup(center_plz)
        if entry and entry.get("states"):
            return entry["states"]

    raise ValueError("Bitte mindestens 'states' (z. B. ['nw']) oder 'center_plz' angeben.")


async def _execute_search(
    states: Optional[list[str]] = None,
    ger_id: Optional[str] = None,
    obj_types: Optional[list[str]] = None,
    verfahrensart: Optional[str] = None,
    center_plz: Optional[str] = None,
    radius_km: Optional[float] = None,
    ort: Optional[str] = None,
    strasse: Optional[str] = None,
    vtermin: Optional[str] = None,
    btermin: Optional[str] = None,
    min_verkehrswert: Optional[float] = None,
    max_verkehrswert: Optional[float] = None,
    include_cancelled: bool = False,
    order_by: str = "2",
) -> tuple[list[str], int, list[ZvgSummary]]:
    target_states = _resolve_states(states, center_plz, radius_km)
    resolved_obj = _resolve_object_types(obj_types)

    # Only pass exact PLZ to zvg-portal.de if NOT doing a radius search
    form_plz = center_plz.strip() if (center_plz and radius_km is None) else ""

    all_items: list[ZvgSummary] = []
    total_reported = 0

    for st in target_states:
        reported, items = await client.search_state(
            land_abk=st,
            ger_id=ger_id or "0",
            order_by=order_by if order_by in ORDER_BY_OPTIONS else "2",
            art=verfahrensart or "",
            obj_types=resolved_obj,
            plz=form_plz,
            ort=ort or "",
            strasse=strasse or "",
            vtermin=vtermin or "",
            btermin=btermin or "",
        )
        if reported:
            total_reported += reported
        all_items.extend(items)

    # Local post-filters: radius, price range, cancelled status
    filtered: list[ZvgSummary] = []
    for item in all_items:
        if item.aufgehoben and not include_cancelled:
            continue

        if min_verkehrswert is not None:
            if item.verkehrswert_eur is None or item.verkehrswert_eur < min_verkehrswert:
                continue
        if max_verkehrswert is not None:
            if item.verkehrswert_eur is None or item.verkehrswert_eur > max_verkehrswert:
                continue

        if center_plz and radius_km is not None:
            if not item.plz:
                continue
            dist = geo_index.distance_between(center_plz, item.plz)
            if dist is None or dist > radius_km:
                continue
            item.distance_km = dist

        filtered.append(item)

    return target_states, total_reported, filtered


@app.tool()
async def zvg_search(
    states: Optional[list[str]] = None,
    ger_id: Optional[str] = None,
    obj_types: Optional[list[str]] = None,
    verfahrensart: Optional[str] = None,
    center_plz: Optional[str] = None,
    radius_km: Optional[float] = None,
    ort: Optional[str] = None,
    strasse: Optional[str] = None,
    vtermin: Optional[str] = None,
    btermin: Optional[str] = None,
    min_verkehrswert: Optional[float] = None,
    max_verkehrswert: Optional[float] = None,
    include_cancelled: bool = False,
    order_by: str = "2",
    page: int = 1,
    page_size: int = 25,
) -> str:
    """
    Durchsucht zvg-portal.de nach aktuellen Zwangsversteigerungen mit optionaler
    lokaler PLZ-Umkreissuche und Verkehrswert-Filterung.
    WICHTIG für Links an den Nutzer: Rohe detail_url (?button=showZvg) zeigen im
    Browser ohne internen Portal-Referer 'error' – immer portal_search_url +
    Bundesland + Aktenzeichen (browser_lookup_hint) mitgeben.

    Argumente:
    - states: Bundesland-Kürzel, z. B. ['nw', 'rp'] oder ['all']. Optional, wenn center_plz gesetzt ist.
    - ger_id: Amtsgerichts-ID aus zvg_list_courts (Standard '0' = alle).
    - obj_types: Objektarten als IDs ('1'..'19') oder Aliase wie ['efh', 'mfh', 'etw', 'baugrundstück'].
    - verfahrensart: '' (alle), '0' (Zwangsvollstreckung), '-1' (Teilungsversteigerung), '1' (Insolvenz).
    - center_plz / radius_km: PLZ (z. B. '50667') und optional Umkreis in km (z. B. 35).
    - ort / strasse: Orts- oder Straßenfilter.
    - vtermin / btermin: Termin von/bis im Format TT.MM.JJJJ (z. B. '01.01.2027').
    - min_verkehrswert / max_verkehrswert: Verkehrswert in Euro (Von/Bis, lokal gefiltert).
    - include_cancelled: True schließt aufgehobene Termine ein.
    - order_by: '2' (Termin), '1' (Aktualisierung), '3' (Aktenzeichen).
    - page / page_size: Paginierung der Ergebnisliste.
    """
    target_states, total_reported, items = await _execute_search(
        states=states,
        ger_id=ger_id,
        obj_types=obj_types,
        verfahrensart=verfahrensart,
        center_plz=center_plz,
        radius_km=radius_km,
        ort=ort,
        strasse=strasse,
        vtermin=vtermin,
        btermin=btermin,
        min_verkehrswert=min_verkehrswert,
        max_verkehrswert=max_verkehrswert,
        include_cancelled=include_cancelled,
        order_by=order_by,
    )

    total_filtered = len(items)
    p = max(1, page)
    ps = max(1, min(100, page_size))
    start = (p - 1) * ps
    sliced = items[start : start + ps]

    return json.dumps(
        {
            "searched_states": target_states,
            "portal_total_reported": total_reported,
            "filtered_count": total_filtered,
            "page": p,
            "page_size": ps,
            "results": [item.model_dump() for item in sliced],
        },
        ensure_ascii=False,
        indent=2,
    )


@app.tool()
async def zvg_get_details(zvg_id: str, land_abk: str) -> str:
    """
    Ruft die vollständigen Objektdaten und alle Anhänge (Gutachten, Exposé,
    Amtliche Bekanntmachung, Fotos) zu einem Verfahren ab.
    WICHTIG: detail_url (?button=showZvg) lässt sich im Browser nicht direkt öffnen
    (ohne internen Portal-Referer antwortet zvg-portal.de mit 'error'); für Nutzer
    immer portal_search_url + Bundesland + Aktenzeichen (browser_lookup_hint) nennen.

    Argumente:
    - zvg_id: ID aus den Suchergebnissen (z. B. '14395').
    - land_abk: Bundesland-Kürzel (z. B. 'be', 'nw').
    """
    detail = await client.get_detail(zvg_id=zvg_id, land_abk=land_abk)
    if not detail:
        return json.dumps(
            {"error": f"Verfahren zvg_id={zvg_id} ({land_abk}) nicht gefunden oder abgelaufen."},
            ensure_ascii=False,
        )
    return json.dumps(detail.model_dump(), ensure_ascii=False, indent=2)


@app.tool()
async def zvg_read_document(
    zvg_id: str,
    land_abk: str,
    file_id: Optional[str] = None,
    category: Optional[str] = None,
    start_page: int = 1,
    end_page: Optional[int] = None,
    max_pages: int = 10,
    keywords: Optional[list[str]] = None,
    use_ocr: bool = True,
) -> str:
    """
    Lädt ein PDF-Dokument (Gutachten, Exposé, Amtliche Bekanntmachung) und extrahiert
    den Text mit automatischem deutschem Tesseract-OCR-Fallback für gescannte Seiten.

    Argumente:
    - zvg_id / land_abk: Verfahrens-ID und Bundesland.
    - file_id: Konkrete Anhangs-ID aus zvg_get_details. Optional, wenn 'category' angegeben wird.
    - category: Alternativ zu file_id: 'gutachten', 'expose' oder 'bekanntmachung' (wählt automatisch das erste passende Dokument).
    - start_page / end_page / max_pages: Seitenbereich (1-basiert) zum token-schonenden Lesen langer Gutachten.
    - keywords: Optional Liste von Suchbegriffen (z. B. ['Wohnrecht', 'Nießbrauch', 'Miete', 'Mängel', 'Sanierung']).
    - use_ocr: Aktiviert Tesseract-OCR-Fallback bei Scan-Seiten (< 40 Zeichen Textlayer).
    """
    chosen_file_id = file_id
    chosen_name = f"{file_id}.pdf" if file_id else ""

    if not chosen_file_id:
        detail = await client.get_detail(zvg_id=zvg_id, land_abk=land_abk)
        if not detail:
            return json.dumps({"error": "Verfahren nicht gefunden."}, ensure_ascii=False)
        wanted = (category or "gutachten").lower().strip()
        matches = [a for a in detail.attachments if a.category == wanted]
        if not matches and wanted == "gutachten":
            matches = [a for a in detail.attachments if a.category in ("expose", "bekanntmachung")]
        if not matches:
            return json.dumps(
                {
                    "error": f"Kein Anhang der Kategorie '{wanted}' gefunden.",
                    "available_attachments": [a.model_dump() for a in detail.attachments],
                },
                ensure_ascii=False,
                indent=2,
            )
        chosen_file_id = matches[0].file_id
        chosen_name = matches[0].filename

    pdf_path = await client.download_attachment(land_abk=land_abk, zvg_id=zvg_id, file_id=chosen_file_id)
    extracted = await asyncio.to_thread(
        extract_pdf_text,
        pdf_path=pdf_path,
        start_page=start_page,
        end_page=end_page,
        max_pages=max_pages,
        use_ocr=use_ocr,
        keywords=keywords,
    )
    extracted["zvg_id"] = zvg_id
    extracted["land_abk"] = land_abk.lower()
    extracted["file_id"] = chosen_file_id
    extracted["filename"] = chosen_name
    extracted["tesseract_available"] = is_tesseract_available()
    return json.dumps(extracted, ensure_ascii=False, indent=2)


@app.tool()
async def zvg_get_images(
    zvg_id: str,
    land_abk: str,
    file_ids: Optional[list[str]] = None,
    include_expose_and_gutachten: bool = False,
    render_pages: Optional[list[int]] = None,
    render_file_id: Optional[str] = None,
    max_images: int = 6,
    include_mcp_images: bool = True,
) -> list[TextContent | ImageContent]:
    """
    Extrahiert Objektfotos (aus Foto*.pdf sowie optional Exposé/Gutachten) oder rendert
    konkrete Seiten (z. B. Grundrisse/Lagepläne) als JPEG für Hermes' Visual Tool.
    Liefert strukturierte Metadaten inkl. HTTP-URL (/images/...) und optional direkt
    MCP-ImageContent-Blöcke.

    Argumente:
    - zvg_id / land_abk: Verfahrens-ID und Bundesland.
    - file_ids: Optionale Auswahl bestimmter Anhangs-file_ids.
    - include_expose_and_gutachten: True extrahiert zusätzlich eingebettete Bilder aus Exposé und Gutachten.
    - render_pages / render_file_id: Optional 1-basierte Seitenzahlen (z. B. [3, 4]) eines Dokuments (render_file_id) als Seiten-JPEG rendern (ideal für Grundrisse).
    - max_images: Maximale Anzahl zurückgegebener Bilder (Standard 6, schützt Kontextgröße).
    - include_mcp_images: True hängt Bilder direkt als MCP ImageContent an die Antwort an.
    """
    detail = await client.get_detail(zvg_id=zvg_id, land_abk=land_abk)
    if not detail:
        return [TextContent(type="text", text=json.dumps({"error": "Verfahren nicht gefunden."}))]

    land = land_abk.lower().strip()
    out_dir = IMAGES_DIR / f"{land}_{zvg_id}"
    base_url = PUBLIC_BASE_URL or None
    collected: list[ExtractedImageInfo] = []

    if render_pages and render_file_id:
        target_att = next((a for a in detail.attachments if a.file_id == str(render_file_id)), None)
        pdf_path = await client.download_attachment(land, zvg_id, str(render_file_id))
        rendered = await asyncio.to_thread(
            render_pdf_pages_to_jpegs,
            pdf_path=pdf_path,
            output_dir=out_dir,
            land_abk=land,
            zvg_id=str(zvg_id),
            source_file_id=str(render_file_id),
            source_filename=target_att.filename if target_att else f"{render_file_id}.pdf",
            source_category=target_att.category if target_att else "other",
            pages=render_pages,
            base_url=base_url,
        )
        collected.extend(rendered)
    else:
        if file_ids:
            wanted_ids = {str(fid) for fid in file_ids}
            atts = [a for a in detail.attachments if a.file_id in wanted_ids]
        else:
            cats = {"foto", "lageplan"}
            if include_expose_and_gutachten:
                cats.update({"expose", "gutachten"})
            atts = [a for a in detail.attachments if a.category in cats]

        for att in atts:
            if len(collected) >= max_images:
                break
            pdf_path = await client.download_attachment(land, zvg_id, att.file_id)
            imgs = await asyncio.to_thread(
                extract_images_from_pdf,
                pdf_path=pdf_path,
                output_dir=out_dir,
                land_abk=land,
                zvg_id=str(zvg_id),
                source_file_id=att.file_id,
                source_filename=att.filename,
                source_category=att.category,
                base_url=base_url,
            )
            collected.extend(imgs)

    collected = collected[: max(1, max_images)]
    metadata_payload = {
        "zvg_id": str(zvg_id),
        "land_abk": land,
        "image_count": len(collected),
        "http_route_template": f"/images/{land}/{zvg_id}/<filename>",
        "images": [img.model_dump() for img in collected],
    }

    blocks: list[TextContent | ImageContent] = [
        TextContent(type="text", text=json.dumps(metadata_payload, ensure_ascii=False, indent=2))
    ]
    if include_mcp_images:
        for img in collected:
            b64 = base64.b64encode(Path(img.local_path).read_bytes()).decode("ascii")
            blocks.append(ImageContent(type="image", data=b64, mimeType="image/jpeg"))

    return blocks


@app.tool()
async def zvg_check_new_listings(
    job_id: str,
    states: Optional[list[str]] = None,
    ger_id: Optional[str] = None,
    obj_types: Optional[list[str]] = None,
    verfahrensart: Optional[str] = None,
    center_plz: Optional[str] = None,
    radius_km: Optional[float] = None,
    min_verkehrswert: Optional[float] = None,
    max_verkehrswert: Optional[float] = None,
    auto_mark: bool = True,
) -> str:
    """
    Cronjob-Tool für Hermes: Prüft ein Suchprofil gegen den SQLite-Cache und liefert
    nur neu eingestellte, aktualisierte oder neu aufgehobene Zwangsversteigerungen zurück.

    Argumente:
    - job_id: Eindeutiger Name für das Suchprofil (z. B. 'koeln_mfh_monitor').
    - Weitere Parameter identisch zu zvg_search.
    - auto_mark: True speichert den aktuellen Stand direkt im SQLite-Cache.
    """
    target_states, _, items = await _execute_search(
        states=states,
        ger_id=ger_id,
        obj_types=obj_types,
        verfahrensart=verfahrensart,
        center_plz=center_plz,
        radius_km=radius_km,
        min_verkehrswert=min_verkehrswert,
        max_verkehrswert=max_verkehrswert,
        include_cancelled=True,
        order_by="1",
    )

    diff = cron_cache.diff_and_update(job_id=job_id, items=items, auto_mark=auto_mark)
    stats = cron_cache.get_job_stats(job_id)

    return json.dumps(
        {
            "job_id": job_id,
            "searched_states": target_states,
            "total_matching_now": len(items),
            "new_count": len(diff["new"]),
            "updated_count": len(diff["updated"]),
            "newly_cancelled_count": len(diff["newly_cancelled"]),
            "new": diff["new"],
            "updated": diff["updated"],
            "newly_cancelled": diff["newly_cancelled"],
            "cache_stats": stats,
        },
        ensure_ascii=False,
        indent=2,
    )


@app.tool()
async def zvg_list_courts(land_abk: Optional[str] = None) -> str:
    """
    Listet Bundesländer und Amtsgerichts-IDs (ger_id) direkt von zvg-portal.de auf.
    Ohne land_abk werden alle 16 Bundesland-Kürzel inkl. Gerichtsanzahl zurückgegeben.
    """
    courts = await client.get_courts()
    if land_abk:
        land = land_abk.lower().strip()
        if land not in BUNDESLAENDER:
            return json.dumps({"error": f"Unbekanntes Bundesland '{land_abk}'."}, ensure_ascii=False)
        return json.dumps(
            {
                "land_abk": land,
                "name": BUNDESLAENDER[land],
                "courts": courts.get(land, []),
            },
            ensure_ascii=False,
            indent=2,
        )
    return json.dumps(
        {
            "bundeslaender": [
                {"land_abk": code, "name": name, "court_count": len(courts.get(code, []))}
                for code, name in BUNDESLAENDER.items()
            ]
        },
        ensure_ascii=False,
        indent=2,
    )


@app.tool()
def zvg_list_object_types() -> str:
    """Listet alle 19 offiziellen Objektarten, praktische Aliase und Verfahrensarten auf."""
    return json.dumps(
        {
            "objektarten": OBJEKTARTEN,
            "aliase": OBJEKTART_ALIASES,
            "verfahrensarten": VERFAHRENSARTEN,
            "sortierung": ORDER_BY_OPTIONS,
        },
        ensure_ascii=False,
        indent=2,
    )


@app.tool()
def zvg_reset_cron_job(job_id: str) -> str:
    """Setzt den SQLite-Cache eines Cronjobs (job_id) zurück."""
    deleted = cron_cache.reset_job(job_id)
    return json.dumps({"job_id": job_id, "deleted_entries": deleted}, ensure_ascii=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="ZVG-Portal MCP Server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default="stdio",
        help="MCP Transportmodus (Standard: stdio)",
    )
    parser.add_argument("--host", default="0.0.0.0", help="Bind-Host für HTTP/SSE")
    parser.add_argument("--port", type=int, default=8086, help="Port für HTTP/SSE")
    args = parser.parse_args()

    global PUBLIC_BASE_URL
    if not PUBLIC_BASE_URL and args.transport in ("sse", "streamable-http"):
        PUBLIC_BASE_URL = f"http://localhost:{args.port}"

    logger.info("Starte zvg-mcp (%s) auf %s:%s", args.transport, args.host, args.port)
    if args.transport == "stdio":
        app.run(transport="stdio")
    else:
        allowed_hosts_env = os.environ.get("ZVG_ALLOWED_HOSTS", "").strip()
        if allowed_hosts_env:
            ts = TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=[h.strip() for h in allowed_hosts_env.split(",") if h.strip()],
            )
        else:
            # Allow Docker bridge / MCPHub hostnames (e.g. zvg-mcp:8086 or LAN IP)
            ts = TransportSecuritySettings(enable_dns_rebinding_protection=False)
        stateless = os.environ.get("ZVG_STATELESS_HTTP", "").strip().lower() in ("1", "true", "yes")
        app.run(
            transport=args.transport,
            host=args.host,
            port=args.port,
            stateless_http=stateless,
            transport_security=ts,
        )


if __name__ == "__main__":
    main()
