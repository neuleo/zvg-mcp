"""Pydantic data models for ZVG listings, attachments, and extracted content."""

from typing import Optional
from pydantic import BaseModel, Field


class ZvgAttachment(BaseModel):
    file_id: str
    zvg_id: str
    land_abk: str
    filename: str
    label: str = ""
    category: str = "other"  # gutachten, expose, bekanntmachung, foto, hinweis, other
    size_kb: Optional[float] = None
    url: str


class ZvgSummary(BaseModel):
    zvg_id: Optional[str] = None
    land_abk: str
    aktenzeichen: str
    amtsgericht: str = ""
    objekt_lage: str = ""
    objekt_art: str = ""
    adresse: str = ""
    plz: Optional[str] = None
    ort: Optional[str] = None
    verkehrswert_eur: Optional[float] = None
    verkehrswert_raw: Optional[str] = None
    termin_raw: str = ""
    termin_iso: Optional[str] = None
    letzte_aktualisierung: Optional[str] = None
    aufgehoben: bool = False
    aufgehoben_text: Optional[str] = None
    detail_url: Optional[str] = None
    portal_search_url: str = "https://www.zvg-portal.de/index.php?button=Termine+suchen"
    browser_lookup_hint: Optional[str] = None
    bekanntmachung: Optional[ZvgAttachment] = None
    distance_km: Optional[float] = None


class ZvgDetail(BaseModel):
    zvg_id: str
    land_abk: str
    aktenzeichen: str
    amtsgericht: str = ""
    letzte_aktualisierung: Optional[str] = None
    verfahrensart: str = ""
    grundbuch: str = ""
    objekt_lage: str = ""
    objekt_art: str = ""
    adresse: str = ""
    plz: Optional[str] = None
    beschreibung: str = ""
    baujahr: Optional[str] = None
    wohnflaeche_qm: Optional[float] = None
    nutzflaeche_qm: Optional[float] = None
    grundstuecksflaeche_qm: Optional[float] = None
    verkehrswert_eur: Optional[float] = None
    verkehrswert_raw: Optional[str] = None
    termin_raw: str = ""
    termin_iso: Optional[str] = None
    ort_saal: str = ""
    gericht_url: Optional[str] = None
    maps_url: Optional[str] = None
    detail_url: str
    portal_search_url: str = "https://www.zvg-portal.de/index.php?button=Termine+suchen"
    browser_lookup_hint: Optional[str] = None
    attachments: list[ZvgAttachment] = Field(default_factory=list)


class ExtractedImageInfo(BaseModel):
    image_id: str
    filename: str
    source_file_id: str
    source_filename: str
    source_category: str
    page_number: int
    width: int
    height: int
    size_bytes: int
    local_path: str
    http_url: Optional[str] = None
