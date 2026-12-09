# 🏛️ ZVG-Portal MCP Server (`zvg-mcp`)

Ein nativer **Model Context Protocol (MCP) Server** für **[zvg-portal.de](https://www.zvg-portal.de/)** (amtliches Zwangsversteigerungsportal der deutschen Bundesländer) – optimiert für den Betrieb hinter **MCPHub** und KI-Agenten wie **Hermes** (inkl. Visual-Tool-Unterstützung und automatischem OCR-Fallback).

---

## ✨ Features

* **Direkte Primärdaten ohne Browser-Overhead:** Nutzt `httpx` + `BeautifulSoup` + `lxml` statt Playwright/Chromium (minimaler RAM-Verbrauch, mit `Referer`-Handling und fairem Rate-Limiting).
* **Offline PLZ-Umkreissuche (`src/geo.py`):** Integrierter GeoNames-PLZ-Index (~10.800 deutsche PLZ) für bundeslandübergreifende Umkreissuchen (`center_plz` + `radius_km`) sowie lokale Verkehrswert-Filter (`min_verkehrswert` / `max_verkehrswert`).
* **Gutachten- & Exposé-Analyse inkl. OCR-Fallback (`src/documents.py`):**
  * Extrahiert PDF-Text mit `pymupdf` (seitenweise oder gezielt per `keywords` wie *Wohnrecht, Nießbrauch, Miete, Mängel*).
  * Erkennt Scan-Seiten ohne Textlayer (`< 40` Zeichen) automatisch und liest sie über **`tesseract-ocr` (`deu`)** aus.
* **Bilder für Hermes' Visual Tool (`zvg_get_images`):**
  * Extrahiert eingebettete Objektfotos aus `Foto*.pdf`, `Exposee*.pdf` und `Gutachten*.pdf` (oder rendert Grundriss-/Lageplan-Seiten als JPEG).
  * Liefert Bilder **doppelt kompatibel**: direkt als natives MCP **`ImageContent`** (Base64-JPEG) **und** über eine eingebaute HTTP-Route (`/images/<land_abk>/<zvg_id>/<filename>.jpg`) auf Port `8086`.
* **SQLite Cronjob-Tracker (`zvg_check_new_listings`):** Erkennt neue Verfahren, Aktualisierungen (z. B. nachgereichtes Gutachten) und neu aufgehobene Termine.

---

## 🛠 Verfügbare MCP-Tools

| Tool | Beschreibung |
| :--- | :--- |
| `zvg_search` | Suche nach Bundesland, Amtsgericht, Objektart/Alias (`efh`, `mfh`, `etw`, `baugrundstück`), Verfahrensart, PLZ-Umkreis und Verkehrswert-Spanne. |
| `zvg_get_details` | Vollständige Verfahrensdaten + alle Anhänge (`Gutachten`, `Exposé`, `Amtliche Bekanntmachung`, `Fotos`). |
| `zvg_read_document` | PDF-Textextraktion mit automatischem deutschem Tesseract-OCR-Fallback, Seitenbereich und Keyword-Filter. |
| `zvg_get_images` | Extrahiert Objektfotos oder rendert ausgewählte PDF-Seiten als JPEG; liefert Metadaten + HTTP-URLs + MCP `ImageContent`. |
| `zvg_check_new_listings` | Cron-Diffing gegen SQLite (`new`, `updated`, `newly_cancelled`). |
| `zvg_list_courts` | Listet Bundesländer und alle zugehörigen Amtsgerichts-IDs (`ger_id`). |
| `zvg_list_object_types` | Zeigt die 19 offiziellen Objektarten, Aliase und Verfahrensarten. |
| `zvg_reset_cron_job` | Setzt den Cache einer `job_id` zurück. |

---

## 🚀 Installation & Betrieb

### 1. Docker Compose (Empfohlen für MCPHub)

```bash
cd /home/docker/zvg-mcp
docker compose up -d --build
```

Der Server lauscht standardmäßig auf Port **`8086`**:
* **MCP Streamable HTTP (für MCPHub):** `http://<host-ip>:8086/mcp`
* **Bild-Route für Visual Tools:** `http://<host-ip>:8086/images/<land_abk>/<zvg_id>/<filename>.jpg`

> **Tipp:** Setze in `docker-compose.yml` `ZVG_PUBLIC_BASE_URL=http://<deine-host-oder-container-ip>:8086`, damit zurückgegebene Bild-URLs für Hermes direkt erreichbar sind.

### 2. Lokal mit `uv`

```bash
cd /home/docker/zvg-mcp
uv sync
uv run python3 -m src.server --transport streamable-http --host 0.0.0.0 --port 8086
# oder stdio:
uv run python3 -m src.server --transport stdio
```

---

## 🧪 Tests

```bash
cd /home/docker/zvg-mcp
uv sync --extra dev
uv run pytest -v
```
