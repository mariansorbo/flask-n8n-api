"""
Scraper de ofertas de Vea Supermercado
Usa la API VTEX interna para extraer productos del cluster de ofertas.
"""

import requests
import json
import csv
import time
from datetime import datetime
from pathlib import Path

# ── Configuración ──────────────────────────────────────────────────────────────

CLUSTER_ID = "55706"          # ID del cluster "Fin de semana de ofertas"
PAGE_SIZE   = 50              # Máx permitido por VTEX (0-49 = 50 items)
DELAY_SEC   = 1.0             # Pausa entre requests para no sobrecargar el servidor
OUTPUT_DIR  = Path(".")

BASE_URL = (
    "https://www.vea.com.ar/api/catalog_system/pub/products/search"
    f"?fq=productClusterIds:{CLUSTER_ID}"
    "&_from={from_}&_to={to_}"
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}

# ── Funciones ──────────────────────────────────────────────────────────────────

def fetch_page(from_: int, to_: int, session: requests.Session) -> list[dict]:
    """Descarga una página de productos y devuelve la lista raw de VTEX."""
    url = BASE_URL.format(from_=from_, to_=to_)
    resp = session.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return resp.json()


def parse_product(p: dict) -> dict:
    """Extrae los campos relevantes de un producto VTEX."""
    # Precio y precio de lista del primer seller disponible
    price      = None
    list_price = None
    available  = False

    items = p.get("items", [])
    for item in items:
        for seller in item.get("sellers", []):
            offer = seller.get("commertialOffer", {})
            if offer.get("AvailableQuantity", 0) > 0:
                price      = offer.get("Price")
                list_price = offer.get("ListPrice")
                available  = True
                break
        if available:
            break

    # Si no encontramos seller disponible, tomamos el primero
    if price is None and items:
        offer      = items[0].get("sellers", [{}])[0].get("commertialOffer", {})
        price      = offer.get("Price")
        list_price = offer.get("ListPrice")

    # Descuento calculado
    discount_pct = None
    if list_price and price and list_price > 0:
        discount_pct = round((1 - price / list_price) * 100, 1)

    # Badges/etiquetas de promoción (clusterHighlights)
    promos = list(p.get("clusterHighlights", {}).values())

    # Categoría más específica (última del breadcrumb)
    categories = p.get("categories", [])
    category = categories[0].strip("/").split("/")[-1] if categories else ""

    return {
        "fecha_extraccion": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "product_id":       p.get("productId"),
        "nombre":           p.get("productName", "").strip(),
        "marca":            p.get("brand", "").strip(),
        "categoria":        category,
        "precio_oferta":    price,
        "precio_lista":     list_price,
        "descuento_pct":    discount_pct,
        "disponible":       available,
        "promociones":      " | ".join(promos) if promos else "",
        "url":              f"https://www.vea.com.ar/{p.get('linkText', '')}",
        "ean":              items[0].get("ean", "") if items else "",
    }


def scrape_all() -> list[dict]:
    """Itera todas las páginas hasta agotar los resultados."""
    session  = requests.Session()
    products = []
    from_    = 0

    print(f"Iniciando scraping de cluster {CLUSTER_ID} …")

    while True:
        to_ = from_ + PAGE_SIZE - 1
        print(f"  Descargando productos {from_} – {to_} …", end=" ")

        try:
            raw = fetch_page(from_, to_, session)
        except requests.HTTPError as e:
            print(f"ERROR HTTP: {e}")
            break

        if not raw:
            print("sin más resultados.")
            break

        batch = [parse_product(p) for p in raw]
        products.extend(batch)
        print(f"{len(batch)} obtenidos (total acumulado: {len(products)})")

        if len(raw) < PAGE_SIZE:
            # Última página (parcial)
            break

        from_ += PAGE_SIZE
        time.sleep(DELAY_SEC)

    return products


def save_csv(products: list[dict], path: Path) -> None:
    if not products:
        print("No hay productos para guardar.")
        return
    fieldnames = list(products[0].keys())
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(products)
    print(f"CSV guardado en: {path}")


def save_json(products: list[dict], path: Path) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(products, f, ensure_ascii=False, indent=2)
    print(f"JSON guardado en: {path}")


# ── Main ───────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    timestamp = datetime.now().strftime("%Y%m%d_%H%M")

    products = scrape_all()

    if products:
        save_csv(products,  OUTPUT_DIR / f"vea_ofertas_{timestamp}.csv")
        save_json(products, OUTPUT_DIR / f"vea_ofertas_{timestamp}.json")

        # Resumen rápido en consola
        print(f"\n=== Resumen ===================================")
        print(f"  Total productos:     {len(products)}")
        con_descuento = [p for p in products if p["descuento_pct"] and p["descuento_pct"] > 0]
        print(f"  Con descuento real:  {len(con_descuento)}")
        if con_descuento:
            mejor = max(con_descuento, key=lambda x: x["descuento_pct"])
            print(f"  Mayor descuento:     {mejor['descuento_pct']}% -> {mejor['nombre']}")

        # Filtra solo promos de "2do al 80%" o similares
        especiales = [p for p in products if "80%" in p["promociones"] or "2do" in p["promociones"].lower()]
        if especiales:
            print(f"\n  Promos '2do al 80%': {len(especiales)} productos")
            for p in especiales[:5]:
                print(f"    * {p['nombre']} - {p['promociones'][:80]}")
    else:
        print("No se obtuvieron productos.")
