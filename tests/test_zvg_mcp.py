"""Unit tests for parser, geo index, documents (PDF/OCR/images), and cron cache."""

import io
from pathlib import Path

import pymupdf as fitz
from PIL import Image, ImageDraw

from src.client import ZvgPortalClient
from src.cron_cache import ZvgCronCache
from src.documents import (
    _is_text_unreadable,
    extract_images_from_pdf,
    extract_pdf_text,
    is_tesseract_available,
    render_pdf_pages_to_jpegs,
)
from src.geo import GeoIndex
from src.models import ZvgSummary
from src.parser import (
    parse_courts_from_search_page,
    parse_detail_page,
    parse_german_number,
    parse_german_termin,
    parse_search_results,
)

SAMPLE_SEARCH_HTML = """
<html><body>
<H2>Alle Termine, Insgesamt 2</h2>
<table border=0>
  <tr><td><nobr>Aktenzeichen</nobr></td>
      <td><strong><a href="index.php?button=showZvg&zvg_id=14395&land_abk=be">0070 K 0068/2024 (Detailansicht)</a></strong></td>
      <td><nobr>(letzte Aktualisierung 09-07-2026 09:00)</nobr></td></tr>
  <tr><td>Amtsgericht</td><td colspan=2><strong>Charlottenburg in Berlin</strong></td></tr>
  <tr><td>Objekt/Lage</td><td colspan=2><strong>Eigentumswohnung (3 bis 4 Zimmer):</strong> Kronberger Str. 2, 14193 Berlin</td></tr>
  <tr><td>Verkehrswert in &#128;</td><td colspan=2><strong><p>1.085.000,00</p></strong></td></tr>
  <tr><td>Termin</td><td colspan=2>Mittwoch, 09. Dezember 2026, 09:00 Uhr</td></tr>
  <tr><td></td><td colspan=2><a href="?button=showAnhang&land_abk=be&file_id=67131&zvg_id=14395 ">Amtliche Bekanntmachung</a><span class=kleinereSchrift>313.17 kB</span></td></tr>
  <tr><td colspan=3><hr></td></tr>
  <tr><td><nobr>Aktenzeichen</nobr></td><td>0652 K 0021/2024</td><td><nobr>(letzte Aktualisierung 29-05-2026 14:14)</nobr></td></tr>
  <tr><td>Amtsgericht</td><td colspan=2><strong>Duisburg in Nordrhein-Westfalen</strong></td></tr>
  <tr><td>Termin</td><td colspan=2>Der Termin Montag, 03. Mai 2027, 09:30 Uhr wurde aufgehoben.</td></tr>
  <tr><td colspan=3><hr></td></tr>
</table>
</body></html>
"""

SAMPLE_DETAIL_HTML = """
<html><body>
<div id="inhalt">
Amtsgericht: Charlottenburg in Berlin
<table border=0 id=anzeige>
<tr><td><strong>0070&nbsp;K&nbsp;0068/&nbsp;2024</strong></td><td><nobr>(letzte Aktualisierung: 09-07-2026 09:00)</nobr></td></tr>
<tr><td>Art der Versteigerung:</td><td>Versteigerung im Wege der Zwangsvollstreckung</td></tr>
<tr><td>Grundbuch:</td><td><p>Berlin - Grunewald Blatt 7876</p></td></tr>
<tr><td>Objekt/Lage:</td><td><strong>Eigentumswohnung (3 bis 4 Zimmer):</strong> Kronberger Str. 2, 14193 Berlin</td></tr>
<tr><td>Beschreibung:</td><td><p>Schöne Wohnung.<br />Baujahr: um 2001<br />Wohnfl&auml;che Erdgeschoss: ca. 132 m&sup2;<br />Nutzfl&auml;che Untergeschoss: ca. 62 m&sup2;</p></td></tr>
<tr><td>Verkehrswert in &#128;:</td><td><p>1.085.000,00</p></td></tr>
<tr><td>Termin:</td><td><strong>Mittwoch, 09. Dezember 2026, 09:00 Uhr</strong></td></tr>
<tr><td>Ort der Versteigerung:</td><td>Amtsgericht Charlottenburg, Saal 120</td></tr>
<tr><td>Foto:&nbsp;</td><td><a href="?button=showAnhang&land_abk=be&file_id=67134&zvg_id=14395 ">Foto1.pdf</a><span class=kleinereSchrift>377.76 kB</span></td></tr>
<tr><td>Exposee:&nbsp;</td><td><a href="?button=showAnhang&land_abk=be&file_id=67133&zvg_id=14395 ">Exposee1.pdf</a><span class=kleinereSchrift>421.53 kB</span></td></tr>
<tr><td>Gutachten:&nbsp;</td><td><a href="?button=showAnhang&land_abk=be&file_id=67132&zvg_id=14395 ">Gutachten1.pdf</a><span class=kleinereSchrift>1.61 MB</span></td></tr>
</table>
</div></body></html>
"""

SAMPLE_COURTS_HTML = """
<script>
BundeslandArray['be']=new Array('-- Alle Amtsgerichte --','Charlottenburg','Kreuzberg');
BundeslandArrayId['be']=new Array('0','F1103','F1104');
</script>
"""


def test_parsers():
    assert parse_german_number("1.085.000,00") == 1085000.0
    assert parse_german_termin("Mittwoch, 09. Dezember 2026, 09:00 Uhr") == "2026-12-09T09:00:00"

    total, items = parse_search_results(SAMPLE_SEARCH_HTML, "be")
    assert total == 2
    assert len(items) == 2
    assert items[0].zvg_id == "14395"
    assert items[0].plz == "14193"
    assert items[0].verkehrswert_eur == 1085000.0
    assert items[0].aufgehoben is False
    assert items[1].aufgehoben is True
    assert items[1].zvg_id is None

    detail = parse_detail_page(SAMPLE_DETAIL_HTML, "14395", "be")
    assert detail is not None
    assert detail.baujahr == "2001"
    assert detail.wohnflaeche_qm == 132.0
    assert detail.nutzflaeche_qm == 62.0
    assert detail.portal_search_url.endswith("button=Termine+suchen")
    assert detail.browser_lookup_hint and "Berlin" in detail.browser_lookup_hint
    assert len(detail.attachments) == 3
    assert [a.category for a in detail.attachments] == ["foto", "expose", "gutachten"]

    courts = parse_courts_from_search_page(SAMPLE_COURTS_HTML)
    assert courts["be"] == [
        {"ger_id": "F1103", "name": "Charlottenburg"},
        {"ger_id": "F1104", "name": "Kreuzberg"},
    ]

    # Mixed UTF-8 + stray cp1252 byte (0xe4) must keep valid UTF-8 umlauts & m² intact
    mixed = "Doppelhaushälfte Lüdenbacher Weg 24, Wohnfläche ca. 111 m² (im Jahre 2001 errichtet) ".encode("utf-8") + b"mit fl\xe4che"
    decoded = ZvgPortalClient._decode_html(mixed)
    assert "Lüdenbacher" in decoded
    assert "111 m²" in decoded
    assert "fläche" in decoded


def test_geo_index():
    geo = GeoIndex()
    assert geo.lookup("50667") is not None
    dist = geo.distance_between("50667", "40213")  # Cologne -> Duesseldorf (~34km)
    assert dist is not None and 25 < dist < 45
    states = geo.states_within_radius("50667", 80)
    assert "nw" in states
    assert "rp" in states


def test_pdf_text_image_extraction_and_ocr(tmp_path: Path):
    # Create PDF with native text page + embedded photo
    pdf_path = tmp_path / "sample.pdf"
    doc = fitz.open()
    page1 = doc.new_page()
    page1.insert_text((72, 72), "Gutachten Objektbeschreibung: Wohnrecht vorhanden, Sanierungsstau am Dach.")

    # Create a 300x200 image and embed it on page 2
    img = Image.new("RGB", (300, 200), color=(20, 120, 200))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    page2 = doc.new_page()
    page2.insert_image(fitz.Rect(50, 50, 250, 180), stream=buf.getvalue())
    doc.save(str(pdf_path))
    doc.close()

    res = extract_pdf_text(pdf_path, keywords=["Wohnrecht"], use_ocr=False)
    assert res["total_pages"] == 2
    assert "Wohnrecht" in res["text"]

    imgs = extract_images_from_pdf(
        pdf_path=pdf_path,
        output_dir=tmp_path / "imgs",
        land_abk="be",
        zvg_id="14395",
        source_file_id="99",
        source_filename="Foto1.pdf",
        source_category="foto",
        base_url="http://localhost:8086",
    )
    assert len(imgs) >= 1
    assert imgs[0].http_url.startswith("http://localhost:8086/images/be/14395/")
    assert Path(imgs[0].local_path).is_file()

    rendered = render_pdf_pages_to_jpegs(
        pdf_path=pdf_path,
        output_dir=tmp_path / "imgs",
        land_abk="be",
        zvg_id="14395",
        source_file_id="99",
        source_filename="Exposee1.pdf",
        source_category="expose",
        pages=[1],
        base_url="http://localhost:8086",
    )
    assert len(rendered) == 1
    assert Path(rendered[0].local_path).is_file()

    # Create scanned image PDF to test OCR path (runs OCR if tesseract installed, or warns cleanly)
    scan_pdf = tmp_path / "scan.pdf"
    scan_img = Image.new("RGB", (600, 150), color=(255, 255, 255))
    draw = ImageDraw.Draw(scan_img)
    draw.text((20, 40), "ZWANGSVERSTEIGERUNG 250000 EUR", fill=(0, 0, 0))
    scan_buf = io.BytesIO()
    scan_img.save(scan_buf, format="PNG")
    sdoc = fitz.open()
    sp = sdoc.new_page()
    sp.insert_image(fitz.Rect(0, 0, 600, 150), stream=scan_buf.getvalue())
    sdoc.save(str(scan_pdf))
    sdoc.close()

    ocr_res = extract_pdf_text(scan_pdf, use_ocr=True)
    if is_tesseract_available():
        assert 1 in ocr_res["ocr_pages"]
    else:
        assert any("OCR nicht verfügbar" in w for w in ocr_res["warnings"])

    # Verify broken Private-Use-Area (PUA) font encoding detection triggers OCR fallback
    pua_text = "".join(chr(0xE000 + (i % 40)) for i in range(400)) + " rd. 296.000,00 €"
    assert _is_text_unreadable(pua_text) is True
    assert _is_text_unreadable("Gutachten Verkehrswert Einfamilienhaus 296.000,00 EUR Wohnfläche ca. 111 m²") is False


def test_cron_cache(tmp_path: Path):
    cache = ZvgCronCache(db_path=str(tmp_path / "cron.db"))
    item1 = ZvgSummary(
        zvg_id="100",
        land_abk="nw",
        aktenzeichen="01 K 01/2025",
        letzte_aktualisierung="01-01-2026 10:00",
        termin_iso="2026-12-10T09:00:00",
        verkehrswert_eur=250000.0,
    )
    d1 = cache.diff_and_update("job1", [item1])
    assert len(d1["new"]) == 1
    assert len(d1["updated"]) == 0

    # No changes
    d2 = cache.diff_and_update("job1", [item1])
    assert len(d2["new"]) == 0
    assert len(d2["updated"]) == 0

    # Updated timestamp
    item1_upd = item1.model_copy(update={"letzte_aktualisierung": "02-01-2026 11:00"})
    d3 = cache.diff_and_update("job1", [item1_upd])
    assert len(d3["updated"]) == 1

    # Newly cancelled without zvg_id (matched via aktenzeichen)
    item1_cancelled = ZvgSummary(
        zvg_id=None,
        land_abk="nw",
        aktenzeichen="01 K 01/2025",
        aufgehoben=True,
    )
    d4 = cache.diff_and_update("job1", [item1_cancelled])
    assert len(d4["newly_cancelled"]) == 1
