"""
Scraper de banners/imagenes de promociones de Carrefour Argentina.

Estrategia:
  1. Playwright navega a /promociones y espera que cargue el JS.
  2. Extrae todos los src de <img> que apuntan a la API de VTEX Master Data.
  3. Descarga las imagenes en la carpeta banners_carrefour/.
  4. (Opcional) Analiza los nombres de archivo para extraer metadata.

Requisitos:
  pip install playwright requests pillow
  python -m playwright install chromium
"""

import re
import json
import time
import asyncio
import requests
from pathlib import Path
from datetime import datetime
from urllib.parse import urljoin, urlparse

from playwright.async_api import async_playwright

# ── Config ─────────────────────────────────────────────────────────────────────

URL_PROMOCIONES = "https://www.carrefour.com.ar/promociones"
BASE_URL        = "https://www.carrefour.com.ar"
OUTPUT_DIR      = Path("banners_carrefour")
METADATA_FILE   = Path("carrefour_promos_metadata.json")
DELAY_SEC       = 0.5   # pausa entre descargas

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
}

# Patron de URL de imagen de VTEX Master Data
IMG_PATTERN = re.compile(r"/api/dataentities/PR/documents/[^\"']+\.(?:jpg|jpeg|png|gif|webp)", re.IGNORECASE)


# ── Extraccion con Playwright ──────────────────────────────────────────────────

async def get_image_urls_playwright() -> list[str]:
    """Navega a la pagina de promociones con un browser real y extrae URLs de imagenes."""
    urls = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page    = await browser.new_page()

        # Interceptar requests de imagen para capturar URLs reales
        intercepted: list[str] = []

        async def on_request(req):
            if "dataentities/PR" in req.url and any(
                req.url.lower().endswith(ext) for ext in [".jpg", ".jpeg", ".png", ".webp"]
            ):
                intercepted.append(req.url)

        page.on("request", on_request)

        print(f"Navegando a {URL_PROMOCIONES} ...")
        await page.goto(URL_PROMOCIONES, wait_until="domcontentloaded", timeout=60000)

        # Esperar a que cargue el contenido dinamico
        await asyncio.sleep(5)

        # Scroll para activar lazy-loading
        for _ in range(6):
            await page.evaluate("window.scrollBy(0, window.innerHeight)")
            await asyncio.sleep(1.5)

        await asyncio.sleep(2)

        # Obtener todos los src de img con el patron de VTEX
        img_srcs: list[str] = await page.evaluate("""
            () => {
                const imgs = document.querySelectorAll('img');
                return Array.from(imgs)
                    .map(img => img.getAttribute('src') || '')
                    .filter(src => src.includes('dataentities/PR'));
            }
        """)

        await browser.close()

        # Combinar imagenes del DOM + interceptadas por red
        all_raw = set(img_srcs + intercepted)
        for raw in all_raw:
            full = raw if raw.startswith("http") else urljoin(BASE_URL, raw)
            urls.append(full)

    return sorted(set(urls))


# ── Fallback: API VTEX Master Data ────────────────────────────────────────────

def get_image_urls_api() -> list[str]:
    """
    Alternativa sin browser: consulta la API de VTEX Master Data.
    Puede devolver datos desactualizados si el endpoint no requiere autenticacion.
    """
    api_url = (
        f"{BASE_URL}/api/dataentities/PR/search"
        "?_fields=id,col1_image,col2_image,col3_image"
        "&_size=100"
    )
    try:
        resp = requests.get(api_url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        docs = resp.json()
    except Exception as e:
        print(f"  API fallback fallo: {e}")
        return []

    urls = []
    for doc in docs:
        doc_id = doc.get("id", "")
        for field in ["col1_image", "col2_image", "col3_image"]:
            filename = doc.get(field)
            if filename:
                url = f"{BASE_URL}/api/dataentities/PR/documents/{doc_id}/{field}/attachments/{filename}"
                urls.append(url)

    return urls


# ── Descarga ──────────────────────────────────────────────────────────────────

def download_images(urls: list[str]) -> list[dict]:
    """Descarga las imagenes y devuelve metadata de cada una."""
    OUTPUT_DIR.mkdir(exist_ok=True)
    session   = requests.Session()
    metadata  = []
    ok = fail = 0

    for url in urls:
        filename  = urlparse(url).path.split("/")[-1]
        dest_path = OUTPUT_DIR / filename

        if dest_path.exists():
            print(f"  Ya existe: {filename}")
            ok += 1
        else:
            try:
                resp = session.get(url, headers=HEADERS, timeout=20)
                resp.raise_for_status()
                dest_path.write_bytes(resp.content)
                size_kb = len(resp.content) // 1024
                print(f"  Descargada: {filename} ({size_kb} KB)")
                ok += 1
                time.sleep(DELAY_SEC)
            except Exception as e:
                print(f"  ERROR: {filename} -> {e}")
                fail += 1
                filename = None

        meta = parse_filename_metadata(filename, url)
        metadata.append(meta)

    print(f"\nDescarga: {ok} ok, {fail} errores")
    return metadata


# ── Analisis de nombre de archivo ─────────────────────────────────────────────

def parse_filename_metadata(filename: str | None, url: str) -> dict:
    """
    Extrae informacion del nombre del archivo.
    Ejemplo: 3x2marcas2_Ahorro_170326_600x280_12751161260071735944.jpg
      -> mecanica="3x2", categoria="marcas2", tipo="Ahorro", fecha="17/03/26"
    """
    if not filename:
        return {"url": url, "filename": None}

    name = filename.rsplit(".", 1)[0]  # sin extension
    parts = name.split("_")

    # Intentar parsear fecha (formato DDMMYY)
    fecha_str = None
    for part in parts:
        if re.match(r"^\d{6}$", part):
            try:
                fecha_str = datetime.strptime(part, "%d%m%y").strftime("%Y-%m-%d")
            except ValueError:
                pass
            break

    # Primera parte suele ser la mecanica (3x2, 80, 2x1, etc.)
    mecanica = parts[0] if parts else ""

    return {
        "url":          url,
        "filename":     filename,
        "path":         str(OUTPUT_DIR / filename) if filename else None,
        "mecanica":     mecanica,
        "fecha_promo":  fecha_str,
        "nombre_raw":   name,
    }


# ── Main ──────────────────────────────────────────────────────────────────────

async def main():
    print("=== Carrefour Promo Banner Scraper ===\n")

    # 1. Intentar con Playwright primero
    print("[1/3] Extrayendo URLs con Playwright ...")
    urls = await get_image_urls_playwright()
    print(f"  URLs encontradas por Playwright: {len(urls)}")

    # 2. Complementar con la API de VTEX si hace falta
    if len(urls) < 3:
        print("[1b]  Pocas URLs del browser, intentando API de VTEX ...")
        urls_api = get_image_urls_api()
        print(f"  URLs por API: {len(urls_api)}")
        urls = list(set(urls + urls_api))

    if not urls:
        print("No se encontraron URLs de imagenes. Verifica la conexion.")
        return

    print(f"\n  Total URLs unicas: {len(urls)}")
    for u in urls[:5]:
        print(f"    {u}")
    if len(urls) > 5:
        print(f"    ... y {len(urls) - 5} mas")

    # 3. Descargar
    print(f"\n[2/3] Descargando en '{OUTPUT_DIR}/' ...")
    metadata = download_images(urls)

    # 4. Guardar metadata
    print(f"\n[3/3] Guardando metadata en {METADATA_FILE} ...")
    with open(METADATA_FILE, "w", encoding="utf-8") as f:
        json.dump(metadata, f, ensure_ascii=False, indent=2)

    # Resumen
    print(f"\n=== Resumen ===================================")
    print(f"  Banners descargados: {len([m for m in metadata if m.get('path')])}")
    print(f"  Carpeta:             {OUTPUT_DIR.resolve()}")
    print(f"  Metadata:            {METADATA_FILE.resolve()}")

    # Mecanicas detectadas por nombre de archivo
    mecanicas = {}
    for m in metadata:
        key = m.get("mecanica", "?")
        mecanicas[key] = mecanicas.get(key, 0) + 1
    if mecanicas:
        print("\n  Mecanicas detectadas en nombres de archivo:")
        for mec, count in sorted(mecanicas.items(), key=lambda x: -x[1]):
            print(f"    {mec}: {count} banner(s)")


if __name__ == "__main__":
    asyncio.run(main())
