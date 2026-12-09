# 🏛️ ZVG-Portal MCP Server (`zvg-mcp`)

Ein nativer **Model Context Protocol (MCP) Server** für **[zvg-portal.de](https://www.zvg-portal.de/)** (amtliches Zwangsversteigerungsportal der deutschen Bundesländer) – optimiert für den Betrieb in **Docker**, die zentrale Verteilung über **MCPHub** und den automatisierten Einsatz durch KI-Agenten wie **Hermes** (inkl. Visual-Tool-Unterstützung und automatischem OCR-Fallback).

---

## ✨ Features

* **Direkte Primärdaten ohne Browser-Overhead:** Nutzt `httpx` + `BeautifulSoup` + `lxml` statt Playwright/Chromium (minimaler RAM-Verbrauch, automatischer `Referer`-Header, faires Rate-Limiting).
* **Offline PLZ-Umkreissuche (`src/geo.py`):** Integrierter GeoNames-PLZ-Index (`10.815` deutsche PLZ) für bundeslandübergreifende Umkreissuchen (`center_plz` + `radius_km`) sowie lokale Verkehrswert-Filter (`min_verkehrswert` / `max_verkehrswert`).
* **Gutachten- & Exposé-Analyse inkl. OCR-Fallback (`src/documents.py`):**
  * Extrahiert PDF-Text mit `pymupdf` (seitenweise oder gezielt per `keywords` wie *Wohnrecht, Nießbrauch, Miete, Mängel, Sanierungsstau*).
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

## 🚀 Installation & Inbetriebnahme (Docker + MCPHub)

Diese Anleitung beschreibt die komplette Einrichtung für Docker und MCPHub.

### 1. Repository klonen (falls noch nicht vorhanden)

```bash
git clone https://github.com/neuleo/zvg-mcp.git /home/docker/zvg-mcp
cd /home/docker/zvg-mcp
```

### 2. Umgebungsvariablen prüfen (`docker-compose.yml`)

| Variable | Standard | Bedeutung |
| :--- | :--- | :--- |
| `ZVG_CACHE_DIR` | `/data/cache` | Speicherort für SQLite-`cron_cache.db`, PDFs und extrahierte JPEGs. |
| `ZVG_PUBLIC_BASE_URL` | `http://localhost:8086` | **Wichtig für Visual Tools:** Öffentliche/LAN-URL (z. B. `http://192.168.1.50:8086` oder `http://zvg-mcp:8086`), unter der Hermes oder andere Clients `/images/...` abrufen können. |
| `ZVG_ALLOWED_HOSTS` | *(leer = deaktiviert)* | Optional kommaseparierte Liste erlaubter `Host`-Header (z. B. `localhost:8086,zvg-mcp:8086`), falls DNS-Rebinding-Schutz explizit aktiviert werden soll. |

### 3. Container bauen und starten

```bash
cd /home/docker/zvg-mcp
docker compose up -d --build
```

Prüfen, ob der Container läuft:
```bash
docker compose ps
docker compose logs -f --tail=50
```

### 4. Inbetriebnahme-Check (Rauchtest auf Port `8086`)

```bash
curl -sS -i -X POST http://localhost:8086/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"healthcheck","version":"1.0"}}}'
```
Erwartet wird **`HTTP/1.1 200 OK`** inklusive `Mcp-Session-Id`-Header.

---

## 🔌 Einbindung in MCPHub

### Variante A: Streamable HTTP (Empfohlen für MCPHub)

In MCPHub einen neuen Server mit folgenden Daten registrieren:
* **Name:** `zvg-mcp`
* **Transport / Typ:** `streamable-http`
* **URL:**
  * Falls MCPHub auf demselben Host oder über Host-IP zugreift: `http://<host-ip>:8086/mcp`
  * Falls MCPHub im selben Docker-Bridge-Netzwerk läuft: `http://zvg-mcp:8086/mcp`

Beispiel für JSON-basierte MCPHub-/Client-Konfigurationen:
```json
{
  "mcpServers": {
    "zvg-mcp": {
      "type": "streamable-http",
      "url": "http://<host-ip>:8086/mcp"
    }
  }
}
```

> **Hinweis zu Bildern:** `zvg_get_images` liefert Bilder gleichzeitig als Base64-`ImageContent` im MCP-Response **und** als HTTP-Link unter `http://<ZVG_PUBLIC_BASE_URL>/images/<land_abk>/<zvg_id>/<datei>.jpg`.

### Variante B: `stdio` über laufenden Docker-Container

```json
{
  "mcpServers": {
    "zvg-mcp": {
      "command": "docker",
      "args": [
        "exec",
        "-i",
        "zvg-mcp",
        "python",
        "-m",
        "src.server",
        "--transport",
        "stdio"
      ]
    }
  }
}
```

### Variante C: Lokal ohne Docker (mit `uv`)

```bash
cd /home/docker/zvg-mcp
uv sync
uv run python3 -m src.server --transport streamable-http --host 0.0.0.0 --port 8086
# oder für stdio:
uv run python3 -m src.server --transport stdio
```
*(Für lokalen OCR-Fallback außerhalb des Docker-Containers muss `tesseract-ocr` + `tesseract-ocr-deu` auf dem System installiert sein.)*

---

## ⏱ Automatisierter Hermes-Workflow (Cronjob & Deal-Check)

Empfohlener Ablauf für den periodischen Hermes-Agenten:

1. **Neue/geänderte Verfahren prüfen:** `zvg_check_new_listings(job_id="nrw_mfh_monitor", center_plz="50667", radius_km=40, obj_types=["mfh", "etw"], max_verkehrswert=450000)`
2. **Details & Anhänge laden:** Für interessante Treffer `zvg_get_details(zvg_id, land_abk)` aufrufen.
3. **Gutachten/Exposé auswerten:** Mit `zvg_read_document(zvg_id, land_abk, category="gutachten", keywords=["Miete", "Wohnrecht", "Nießbrauch", "Erbbaurecht", "Mängel", "Sanierung"])` gezielt auf Risiken prüfen (OCR-Fallback greift bei Scans automatisch).
4. **Objektbilder visuell bewerten:** `zvg_get_images(zvg_id, land_abk)` aufrufen und Zustand/Umfeld per Visual Tool einschätzen.
5. **Benachrichtigung senden:** Bei guten Deals Zusammenfassung + Aktenzeichen + Verkehrswert + Termin + Link an dich pushen.

---

## 🧪 Tests

```bash
cd /home/docker/zvg-mcp
uv sync --extra dev
uv run pytest -v
```
