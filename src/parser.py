"""HTML parsers and German text/number/date extractors for zvg-portal.de."""

import html as html_lib
import re
from typing import Optional
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from .constants import BUNDESLAENDER
from .models import ZvgAttachment, ZvgDetail, ZvgSummary

BASE_URL = "https://www.zvg-portal.de/index.php"
SEARCH_FORM_URL = f"{BASE_URL}?button=Termine+suchen"


def make_browser_lookup_hint(land_abk: str, aktenzeichen: str) -> str:
    state_name = BUNDESLAENDER.get(land_abk.lower(), land_abk)
    return (
        f"Direktlinks (?button=showZvg) zeigen im Browser ohne internen zvg-portal.de-Referer 'error'. "
        f"Im Browser stattdessen {SEARCH_FORM_URL} öffnen, Bundesland '{state_name}' und Aktenzeichen '{aktenzeichen}' eingeben."
    )

GERMAN_MONTHS = {
    "januar": 1,
    "februar": 2,
    "märz": 3,
    "maerz": 3,
    "april": 4,
    "mai": 5,
    "juni": 6,
    "juli": 7,
    "august": 8,
    "september": 9,
    "oktober": 10,
    "november": 11,
    "dezember": 12,
}


def clean_text(val: str) -> str:
    """Normalize whitespace and decode HTML entities."""
    if not val:
        return ""
    text = html_lib.unescape(val).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def parse_german_number(raw: str) -> Optional[float]:
    """Parse a German formatted number like '1.085.000,00' or '462.7' -> float."""
    if not raw:
        return None
    m = re.search(r"(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})|\d+(?:,\d{1,2})?)", raw)
    if not m:
        return None
    num_str = m.group(1).replace(".", "").replace(",", ".")
    try:
        return float(num_str)
    except ValueError:
        return None


def parse_size_kb(raw: str) -> Optional[float]:
    """Parse attachment size text like '313.17 kB' or '1.4 MB' into kB."""
    if not raw:
        return None
    m = re.search(r"([\d.,]+)\s*(kB|MB|B)", raw, re.I)
    if not m:
        return None
    val_str = m.group(1).replace(",", ".")
    try:
        val = float(val_str)
    except ValueError:
        return None
    unit = m.group(2).lower()
    if unit == "mb":
        return round(val * 1024.0, 2)
    if unit == "b":
        return round(val / 1024.0, 2)
    return round(val, 2)


def parse_german_termin(raw: str) -> Optional[str]:
    """Convert 'Mittwoch, 09. Dezember 2026, 09:00 Uhr' to ISO string '2026-12-09T09:00:00'."""
    if not raw:
        return None
    m = re.search(
        r"(\d{1,2})\.\s*([A-Za-zäöüÄÖÜ]+)\s+(\d{4})(?:,?\s*(\d{1,2}):(\d{2}))?",
        raw,
    )
    if not m:
        return None
    day = int(m.group(1))
    month = GERMAN_MONTHS.get(m.group(2).lower())
    year = int(m.group(3))
    if not month:
        return None
    hour = int(m.group(4)) if m.group(4) else 0
    minute = int(m.group(5)) if m.group(5) else 0
    return f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:00"


def extract_plz_and_ort(address: str) -> tuple[Optional[str], Optional[str]]:
    """Extract 5-digit German PLZ and city name from an address string."""
    if not address:
        return None, None
    m = re.search(r"\b(\d{5})\s+([^\d,;(\n]+)", address)
    if m:
        return m.group(1), clean_text(m.group(2))
    m_plz = re.search(r"\b(\d{5})\b", address)
    return (m_plz.group(1) if m_plz else None), None


def categorize_attachment(label: str, filename: str) -> str:
    """Classify an attachment into gutachten, expose, bekanntmachung, foto, lageplan, hinweis, other."""
    combined = f"{label} {filename}".lower()
    if "hinweis" in combined or "bietinteressent" in combined or "sicherheitsleistung" in combined:
        return "hinweis"
    if "gutachten" in combined or "wertgutachten" in combined:
        return "gutachten"
    if "expose" in combined or "exposé" in combined:
        return "expose"
    if "bekanntmachung" in combined:
        return "bekanntmachung"
    if "lageplan" in combined or "grundriss" in combined or "kataster" in combined:
        return "lageplan"
    if "foto" in combined or "bild" in combined or "ansicht" in combined:
        return "foto"
    return "other"


def parse_attachment_link(a_tag, label: str = "", size_text: str = "") -> Optional[ZvgAttachment]:
    """Build a ZvgAttachment from an anchor tag pointing to ?button=showAnhang..."""
    href = a_tag.get("href", "").strip()
    if "showAnhang" not in href:
        return None
    parsed = urlparse(href)
    qs = parse_qs(parsed.query)
    file_id = (qs.get("file_id") or [""])[0].strip()
    zvg_id = (qs.get("zvg_id") or [""])[0].strip()
    land_abk = (qs.get("land_abk") or [""])[0].strip()
    if not file_id or not zvg_id:
        return None
    filename = clean_text(a_tag.get_text()) or f"{file_id}.pdf"
    clean_label = clean_text(label).rstrip(":")
    full_url = f"{BASE_URL}?button=showAnhang&land_abk={land_abk}&file_id={file_id}&zvg_id={zvg_id}"
    return ZvgAttachment(
        file_id=file_id,
        zvg_id=zvg_id,
        land_abk=land_abk,
        filename=filename,
        label=clean_label,
        category=categorize_attachment(clean_label, filename),
        size_kb=parse_size_kb(size_text),
        url=full_url,
    )


def parse_courts_from_search_page(html: str) -> dict[str, list[dict[str, str]]]:
    """Extract court IDs and names per Bundesland from BundeslandArray JS in search page."""
    names_by_land: dict[str, list[str]] = {}
    ids_by_land: dict[str, list[str]] = {}

    for m in re.finditer(r"BundeslandArray\['([a-z0-9]+)'\]\s*=\s*new Array\((.*?)\);", html, re.S):
        land = m.group(1)
        if land == "0":
            continue
        items = re.findall(r"'([^']*)'", m.group(2))
        names_by_land[land] = [clean_text(x) for x in items]

    for m in re.finditer(r"BundeslandArrayId\['([a-z0-9]+)'\]\s*=\s*new Array\((.*?)\);", html, re.S):
        land = m.group(1)
        if land == "0":
            continue
        items = re.findall(r"'([^']*)'", m.group(2))
        ids_by_land[land] = [x.strip() for x in items]

    result: dict[str, list[dict[str, str]]] = {}
    for land, names in names_by_land.items():
        ids = ids_by_land.get(land, [])
        courts = []
        for idx, name in enumerate(names):
            ger_id = ids[idx] if idx < len(ids) else ""
            if ger_id == "0" or name.startswith("--"):
                continue
            courts.append({"ger_id": ger_id, "name": name})
        result[land] = courts
    return result


def _parse_result_block(rows: list, default_land: str) -> Optional[ZvgSummary]:
    """Parse one group of <tr> rows representing a single auction entry."""
    zvg_id: Optional[str] = None
    land_abk = default_land
    aktenzeichen = ""
    letzte_aktualisierung: Optional[str] = None
    amtsgericht = ""
    objekt_lage = ""
    objekt_art = ""
    adresse = ""
    verkehrswert_raw: Optional[str] = None
    verkehrswert_eur: Optional[float] = None
    termin_raw = ""
    aufgehoben = False
    aufgehoben_text: Optional[str] = None
    detail_url: Optional[str] = None
    bekanntmachung: Optional[ZvgAttachment] = None

    for tr in rows:
        tds = tr.find_all("td", recursive=False)
        if not tds:
            continue
        first_text = clean_text(tds[0].get_text())
        row_text = clean_text(tr.get_text(" "))

        # Check for attachments anywhere in row
        anhang_a = tr.find("a", href=re.compile(r"showAnhang", re.I))
        if anhang_a:
            size_span = tr.find("span", class_="kleinereSchrift")
            att = parse_attachment_link(
                anhang_a,
                label="Amtliche Bekanntmachung",
                size_text=size_span.get_text() if size_span else "",
            )
            if att:
                bekanntmachung = att

        if first_text.startswith("Aktenzeichen"):
            az_a = tr.find("a", href=re.compile(r"showZvg", re.I))
            if az_a:
                href = az_a.get("href", "")
                qs = parse_qs(urlparse(href).query)
                zvg_id = (qs.get("zvg_id") or [None])[0]
                land_abk = (qs.get("land_abk") or [default_land])[0]
                detail_url = f"{BASE_URL}?button=showZvg&zvg_id={zvg_id}&land_abk={land_abk}"
                aktenzeichen = clean_text(az_a.get_text()).replace("(Detailansicht)", "").strip()
            elif len(tds) >= 2:
                aktenzeichen = clean_text(tds[1].get_text())

            m_upd = re.search(r"letzte Aktualisierung\s*:?\s*([^)]+)", row_text, re.I)
            if m_upd:
                letzte_aktualisierung = clean_text(m_upd.group(1))

        elif first_text.startswith("Amtsgericht") and len(tds) >= 2:
            amtsgericht = clean_text(tds[1].get_text())

        elif first_text.startswith("Objekt/Lage") and len(tds) >= 2:
            val_td = tds[1]
            objekt_lage = clean_text(val_td.get_text(" "))
            strong = val_td.find("strong")
            if strong:
                objekt_art = clean_text(strong.get_text()).rstrip(":")
                # Remaining text after <strong> is the address
                full = clean_text(val_td.get_text(" "))
                art_with_colon = clean_text(strong.get_text())
                if full.startswith(art_with_colon):
                    adresse = full[len(art_with_colon) :].lstrip(": ").strip()
                else:
                    adresse = full
            else:
                adresse = objekt_lage

        elif first_text.startswith("Verkehrswert") and len(tds) >= 2:
            verkehrswert_raw = clean_text(tds[1].get_text())
            verkehrswert_eur = parse_german_number(verkehrswert_raw)

        elif first_text.startswith("Termin") and len(tds) >= 2:
            termin_raw = clean_text(tds[1].get_text(" "))
            if "aufgehoben" in termin_raw.lower() or "eingestellt" in termin_raw.lower():
                aufgehoben = True
                aufgehoben_text = termin_raw

    if not aktenzeichen and not zvg_id:
        return None

    plz, ort = extract_plz_and_ort(adresse or objekt_lage)
    return ZvgSummary(
        zvg_id=zvg_id,
        land_abk=land_abk,
        aktenzeichen=aktenzeichen,
        amtsgericht=amtsgericht,
        objekt_lage=objekt_lage,
        objekt_art=objekt_art,
        adresse=adresse,
        plz=plz,
        ort=ort,
        verkehrswert_eur=verkehrswert_eur,
        verkehrswert_raw=verkehrswert_raw,
        termin_raw=termin_raw,
        termin_iso=parse_german_termin(termin_raw),
        letzte_aktualisierung=letzte_aktualisierung,
        aufgehoben=aufgehoben,
        aufgehoben_text=aufgehoben_text,
        detail_url=detail_url,
        portal_search_url=SEARCH_FORM_URL,
        browser_lookup_hint=make_browser_lookup_hint(land_abk, aktenzeichen),
        bekanntmachung=bekanntmachung,
    )


def parse_search_results(html: str, land_abk: str) -> tuple[Optional[int], list[ZvgSummary]]:
    """Parse search result page HTML into (total_reported, list[ZvgSummary])."""
    soup = BeautifulSoup(html, "lxml")

    total_reported: Optional[int] = None
    h2 = soup.find("h2")
    if h2:
        m_tot = re.search(r"Insgesamt\s+(\d+)", clean_text(h2.get_text()), re.I)
        if m_tot:
            total_reported = int(m_tot.group(1))

    # Locate the table containing Aktenzeichen rows
    target_table = None
    for tbl in soup.find_all("table"):
        if "Aktenzeichen" in tbl.get_text():
            target_table = tbl
            break

    if not target_table:
        return total_reported, []

    items: list[ZvgSummary] = []
    current_rows: list = []

    for tr in target_table.find_all("tr", recursive=False):
        if tr.find("hr"):
            if current_rows:
                parsed = _parse_result_block(current_rows, land_abk)
                if parsed:
                    items.append(parsed)
                current_rows = []
            continue
        current_rows.append(tr)

    if current_rows:
        parsed = _parse_result_block(current_rows, land_abk)
        if parsed:
            items.append(parsed)

    return total_reported, items


def _extract_property_heuristics(desc: str) -> tuple[Optional[str], Optional[float], Optional[float], Optional[float]]:
    """Extract baujahr, wohnflaeche_qm, nutzflaeche_qm, grundstuecksflaeche_qm from description."""
    baujahr = None
    m_bj = re.search(
        r"(?:Baujahr[:\s]+(?:ca\.|um\s*)?(\d{4}(?:\s*/\s*\d{4})?))|(?:im\s+Jahr(?:e)?\s+(\d{4})\s+(?:[a-zäöüß]+\s+){0,3}(?:err+ichtet|erbaut|fertiggestellt))",
        desc,
        re.I,
    )
    if m_bj:
        baujahr = clean_text(m_bj.group(1) or m_bj.group(2))

    def _find_qm(pattern: str) -> Optional[float]:
        m = re.search(pattern, desc, re.I)
        if not m:
            return None
        return parse_german_number(m.group(1))

    wohn = _find_qm(r"Wohnfl[äa]che[^:\n]{0,30}[:\s]+(?:ca\.?\s*)?([\d.,]+)\s*(?:m²|qm|m2)")
    nutz = _find_qm(r"Nutzfl[äa]che[^:\n]{0,30}[:\s]+(?:ca\.?\s*)?([\d.,]+)\s*(?:m²|qm|m2)")
    grund = _find_qm(r"Grundst[üu]cks(?:fl[äa]che|gr[öo][ßs]e)[^:\n]{0,30}[:\s]+(?:ca\.?\s*)?([\d.,]+)\s*(?:m²|qm|m2)")
    return baujahr, wohn, nutz, grund


def parse_detail_page(html: str, zvg_id: str, land_abk: str) -> Optional[ZvgDetail]:
    """Parse ?button=showZvg detail page HTML into ZvgDetail."""
    if not html or html.strip().lower() == "error" or len(html.strip()) < 100:
        return None

    soup = BeautifulSoup(html, "lxml")
    table = soup.find("table", id="anzeige")
    if not table:
        return None

    amtsgericht = ""
    # Amtsgericht appears in <div id="micronavi"> above <div id="inhalt">
    micronavi = soup.find("div", id="micronavi")
    inhalt = soup.find("div", id="inhalt") or soup
    search_text = clean_text((micronavi.get_text(" ") if micronavi else "") + " " + inhalt.get_text(" "))
    m_ag = re.search(r"Amtsgericht:\s*([^<\n]+)", search_text)
    if m_ag:
        ag_raw = m_ag.group(1)
        for stop in ("Termine suchen", "Übersicht", "Hinweise", "00", "01", "02", "03", "04", "05", "06", "07", "08", "09"):
            if stop in ag_raw:
                ag_raw = ag_raw.split(stop)[0]
        amtsgericht = clean_text(ag_raw)

    aktenzeichen = ""
    letzte_aktualisierung: Optional[str] = None
    verfahrensart = ""
    grundbuch = ""
    objekt_lage = ""
    objekt_art = ""
    adresse = ""
    beschreibung = ""
    verkehrswert_raw: Optional[str] = None
    verkehrswert_eur: Optional[float] = None
    termin_raw = ""
    ort_saal = ""
    gericht_url: Optional[str] = None
    maps_url: Optional[str] = None
    attachments: list[ZvgAttachment] = []

    for tr in table.find_all("tr", recursive=False):
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 2:
            continue
        left = clean_text(tds[0].get_text())
        right_td = tds[1]
        right_text = clean_text(right_td.get_text(" "))

        # First row has Aktenzeichen + letzte Aktualisierung
        if "letzte Aktualisierung" in right_text and not aktenzeichen:
            aktenzeichen = left
            m_upd = re.search(r"letzte Aktualisierung\s*:?\s*([^)]+)", right_text, re.I)
            if m_upd:
                letzte_aktualisierung = clean_text(m_upd.group(1))
            continue

        anhang_a = right_td.find("a", href=re.compile(r"showAnhang", re.I))
        if anhang_a:
            size_span = right_td.find("span", class_="kleinereSchrift")
            att = parse_attachment_link(
                anhang_a,
                label=left,
                size_text=size_span.get_text() if size_span else "",
            )
            if att:
                attachments.append(att)
            continue

        key = left.rstrip(":").lower()
        if key == "art der versteigerung":
            verfahrensart = right_text
        elif key == "grundbuch":
            grundbuch = right_text
        elif key == "objekt/lage":
            objekt_lage = right_text
            strong = right_td.find("strong")
            if strong:
                objekt_art = clean_text(strong.get_text()).rstrip(":")
                art_txt = clean_text(strong.get_text())
                adresse = (
                    right_text[len(art_txt) :].lstrip(": ").strip()
                    if right_text.startswith(art_txt)
                    else right_text
                )
            else:
                adresse = right_text
        elif key == "beschreibung":
            # Preserve line breaks from <br> for readability
            for br in right_td.find_all("br"):
                br.replace_with("\n")
            beschreibung = html_lib.unescape(right_td.get_text()).replace("\xa0", " ").strip()
            beschreibung = re.sub(r"\n{3,}", "\n\n", beschreibung)
        elif key.startswith("verkehrswert"):
            verkehrswert_raw = right_text
            verkehrswert_eur = parse_german_number(right_text)
        elif key == "termin":
            termin_raw = right_text
        elif key == "ort der versteigerung":
            ort_saal = right_text
        elif key == "gericht":
            a = right_td.find("a", href=True)
            if a:
                gericht_url = a["href"]
        elif key == "geoserver":
            a = right_td.find("a", href=True)
            if a:
                maps_url = a["href"]

    plz, _ = extract_plz_and_ort(adresse or objekt_lage)
    baujahr, wohn, nutz, grund = _extract_property_heuristics(beschreibung)

    return ZvgDetail(
        zvg_id=zvg_id,
        land_abk=land_abk,
        aktenzeichen=aktenzeichen,
        amtsgericht=amtsgericht,
        letzte_aktualisierung=letzte_aktualisierung,
        verfahrensart=verfahrensart,
        grundbuch=grundbuch,
        objekt_lage=objekt_lage,
        objekt_art=objekt_art,
        adresse=adresse,
        plz=plz,
        beschreibung=beschreibung,
        baujahr=baujahr,
        wohnflaeche_qm=wohn,
        nutzflaeche_qm=nutz,
        grundstuecksflaeche_qm=grund,
        verkehrswert_eur=verkehrswert_eur,
        verkehrswert_raw=verkehrswert_raw,
        termin_raw=termin_raw,
        termin_iso=parse_german_termin(termin_raw),
        ort_saal=ort_saal,
        gericht_url=gericht_url,
        maps_url=maps_url,
        detail_url=f"{BASE_URL}?button=showZvg&zvg_id={zvg_id}&land_abk={land_abk}",
        portal_search_url=SEARCH_FORM_URL,
        browser_lookup_hint=make_browser_lookup_hint(land_abk, aktenzeichen),
        attachments=attachments,
    )
