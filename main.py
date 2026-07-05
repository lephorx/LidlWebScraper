#!/usr/bin/env python3
"""
Lidl CH Product Scraper
Scrapes all products from all 17 categories on sortiment.lidl.ch
Stores: product name, price, image URL
Output: lidl_products.json + lidl_products.csv
"""

import json
import re
import time
import logging
import sys
from datetime import datetime
from pathlib import Path

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    TimeoutException,
    NoSuchElementException,
    StaleElementReferenceException,
    ElementClickInterceptedException,
)

# ─────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────
HEADLESS = True          # Set True to run without browser window
BASE_URL  = "https://sortiment.lidl.ch"
OUTPUT_JSON = "lidl_products.json"

PAGE_LOAD_TIMEOUT   = 30   # seconds
ELEMENT_WAIT        = 10   # seconds for explicit waits
CLICK_PAUSE         = 1.5  # seconds after clicking a product
LOAD_MORE_PAUSE     = 3.0  # seconds after clicking "Weitere Produkte laden"
BETWEEN_CATEGORY    = 2.0  # seconds between categories

CATEGORIES = [
    {"name": "Milchprodukte & Eier",      "url": "https://sortiment.lidl.ch/de/milchprodukte-eier/"},
    {"name": "Früchte & Gemüse",           "url": "https://sortiment.lidl.ch/de/obst-gemuse"},
    {"name": "Brot & Backwaren",           "url": "https://sortiment.lidl.ch/de/brot-backwaren"},
    {"name": "Fleisch",                    "url": "https://sortiment.lidl.ch/de/fleisch"},
    {"name": "Fische",                     "url": "https://sortiment.lidl.ch/de/fisch/"},
    {"name": "Gewürze & Öle",             "url": "https://sortiment.lidl.ch/de/gewurze-ole/"},
    {"name": "Müesli & Brotaufstrich",    "url": "https://sortiment.lidl.ch/de/muesli-brotaufstrich"},
    {"name": "Kaffee & Tee",              "url": "https://sortiment.lidl.ch/de/kaffee-tee"},
    {"name": "Pasta & Reis",              "url": "https://sortiment.lidl.ch/de/pasta-reis/"},
    {"name": "Konserven",                  "url": "https://sortiment.lidl.ch/de/konserven/"},
    {"name": "Convenience",               "url": "https://sortiment.lidl.ch/de/convenience/"},
    {"name": "Tiefkühlprodukte",          "url": "https://sortiment.lidl.ch/de/tiefkuhlprodukte/"},
    {"name": "Süssigkeiten & Snacks",     "url": "https://sortiment.lidl.ch/de/sussigkeiten-snacks/"},
    {"name": "Alkoholfreie Getränke",     "url": "https://sortiment.lidl.ch/de/alkoholfreie-getraenke/"},
    {"name": "Wein & Sekt",               "url": "https://sortiment.lidl.ch/de/wein-sekt"},
    {"name": "Spirituosen & Liköre",      "url": "https://sortiment.lidl.ch/de/spirituosen-likoere/"},
]

# ─────────────────────────────────────────────
# LOGGING SETUP
# ─────────────────────────────────────────────
log_filename = f"lidl_scraper_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(log_filename, encoding="utf-8"),
    ],
)
log = logging.getLogger(__name__)

# Suppress selenium/urllib3 wire-level HTTP noise — only keep our own logs
for _noisy in ("urllib3", "urllib3.connectionpool", "selenium.webdriver.remote.remote_connection"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

# ─────────────────────────────────────────────
# DRIVER SETUP
# ─────────────────────────────────────────────
def build_driver() -> webdriver.Chrome:
    log.info("Building Chrome driver (headless=%s)", HEADLESS)
    opts = Options()
    if HEADLESS:
        opts.add_argument("--headless=new")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--window-size=1440,900")
    opts.add_argument("--lang=de-CH")
    opts.add_argument(
        "--user-agent=Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
    # Suppress automation flags
    opts.add_experimental_option("excludeSwitches", ["enable-automation"])
    opts.add_experimental_option("useAutomationExtension", False)

    driver = webdriver.Chrome(options=opts)
    driver.set_page_load_timeout(PAGE_LOAD_TIMEOUT)
    log.info("Driver ready, session ID: %s", driver.session_id)
    return driver


# ─────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────
def wait_for(driver, by, selector, timeout=ELEMENT_WAIT):
    return WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located((by, selector))
    )


_cookie_dismissed = False  # session-level flag — only dismiss once

def dismiss_cookie_banner(driver):
    """
    Wait up to 8s for #onetrust-accept-btn-handler and click it.
    Only runs once per session (OneTrust sets a cookie so it won't reappear).
    """
    global _cookie_dismissed
    if _cookie_dismissed:
        return
    try:
        btn = WebDriverWait(driver, 8).until(
            EC.element_to_be_clickable((By.ID, "onetrust-accept-btn-handler"))
        )
        btn.click()
        time.sleep(0.8)
        _cookie_dismissed = True
        log.info("Cookie banner dismissed (#onetrust-accept-btn-handler)")
    except TimeoutException:
        log.debug("Cookie banner not found within 8s — assuming already accepted")


def scroll_to(driver, element):
    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", element)
    time.sleep(0.3)


def safe_click(driver, element):
    """Click with JS fallback."""
    try:
        scroll_to(driver, element)
        element.click()
    except ElementClickInterceptedException:
        log.debug("Normal click intercepted, using JS click")
        driver.execute_script("arguments[0].click();", element)


# ─────────────────────────────────────────────
# PARSE ALL PRODUCTS FROM CATEGORY GRID
# ─────────────────────────────────────────────
def parse_grid(driver, cat_name: str) -> list[dict]:
    """
    Extract name, price, image, url directly from the category grid DOM.
    No product page visits needed — all data is already in the listing.
    Each <li.product-item> has two <a.product-item-link>, so we iterate
    by <li> and take the first link href to deduplicate.
    """
    products: list[dict] = []
    seen_urls: set[str] = set()

    items = driver.find_elements(By.CSS_SELECTOR, "li.product-item")
    log.info("  Parsing %d product cards from grid…", len(items))

    for item in items:
        try:
            # ── URL (first link in card) ───────
            try:
                url = item.find_element(
                    By.CSS_SELECTOR, "a.product-item-link"
                ).get_attribute("href")
            except NoSuchElementException:
                log.debug("  Card has no link — skipping")
                continue

            if not url or url in seen_urls:
                continue
            seen_urls.add(url)

            # ── Name ──────────────────────────
            try:
                name = item.find_element(
                    By.CSS_SELECTOR, "strong.product-item-name"
                ).text.strip()
            except NoSuchElementException:
                try:
                    name = item.find_element(
                        By.CSS_SELECTOR, "a.product-item-link"
                    ).text.strip()
                except NoSuchElementException:
                    log.debug("  No name found for %s — skipping", url)
                    continue

            if not name:
                continue

            # ── Price ─────────────────────────
            price = None
            try:
                raw = item.find_element(
                    By.CSS_SELECTOR, "strong.pricefield__price[itemprop='price']"
                ).get_attribute("content")
                if raw:
                    price = float(raw)
            except NoSuchElementException:
                pass

            if price is None:
                try:
                    txt = item.find_element(
                        By.CSS_SELECTOR, "strong.pricefield__price"
                    ).text
                    txt = re.sub(r"[^\d.,]", "", txt).replace(",", ".")
                    m = re.search(r"\d+\.?\d*", txt)
                    if m:
                        price = float(m.group())
                except NoSuchElementException:
                    pass

            # ── Image ─────────────────────────
            image_url = None
            for img_sel in [
                "div.product-item-photo img",
                ".slick-slide img",
                "img.product-image-photo",
            ]:
                try:
                    src = item.find_element(By.CSS_SELECTOR, img_sel).get_attribute("src")
                    if src and not src.endswith(".svg"):
                        image_url = src
                        break
                except NoSuchElementException:
                    continue

            products.append({
                "name": name,
                "price_chf": price,
                "image_url": image_url,
                "url": url,
            })
            log.debug("  + %-45s %s CHF",
                      name[:45],
                      f"{price:.2f}" if price else "n/a")

        except StaleElementReferenceException:
            log.debug("  Stale element in grid — skipping card")
            continue
        except Exception as e:
            log.warning("  Unexpected error parsing card: %s", e)
            continue

    log.info("  Parsed %d unique products from grid", len(products))
    return products


# ─────────────────────────────────────────────
# SAVE (called after every category)
# ─────────────────────────────────────────────
def save(nested: dict, total: int) -> None:
    output = {
        "scraped_at": datetime.now().isoformat(),
        "total_products": total,
        "categories": nested,
    }
    with open(OUTPUT_JSON, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    log.info("Saved %d products to %s", total, OUTPUT_JSON)


# ─────────────────────────────────────────────
# COLLECT ALL LINKS FROM CATEGORY PAGE
# ─────────────────────────────────────────────
def load_all_products(driver, cat_url: str) -> None:
    """
    Navigate to category page and click 'Weitere Produkte laden' until gone.
    All product cards will be in the DOM afterwards.
    """
    driver.get(cat_url)
    time.sleep(2)
    dismiss_cookie_banner(driver)

    round_n = 0
    while True:
        round_n += 1
        try:
            btn = WebDriverWait(driver, 4).until(
                EC.element_to_be_clickable(
                    (By.CSS_SELECTOR, "button.amscroll-load-button-new.-after")
                )
            )
            log.info("  [load-more round %d] Clicking 'Weitere Produkte laden'…", round_n)
            safe_click(driver, btn)
            time.sleep(LOAD_MORE_PAUSE)
        except TimeoutException:
            log.info("  All products loaded (%d load-more clicks)", round_n - 1)
            break


# ─────────────────────────────────────────────
# CATEGORY SCRAPER
# ─────────────────────────────────────────────
def scrape_category(driver, category: dict) -> list[dict]:
    cat_name = category["name"]
    cat_url  = category["url"]

    log.info("=" * 60)
    log.info("CATEGORY: %s", cat_name)
    log.info("URL: %s", cat_url)
    log.info("=" * 60)

    # Phase 1: stay on category page, load all product cards via load-more
    load_all_products(driver, cat_url)

    # Phase 2: parse all products directly from the grid — no page visits
    products = parse_grid(driver, cat_name)
    log.info("Category '%s' done — %d products scraped", cat_name, len(products))
    return products


# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────
def main():
    log.info("Starting Lidl CH scraper")
    log.info("Headless: %s | Categories: %d | Output: %s",
             HEADLESS, len(CATEGORIES), OUTPUT_JSON)
    log.info("Log file: %s", log_filename)

    # nested dict persists across categories — saved after each one
    nested: dict[str, list] = {}
    total_products = 0
    driver = build_driver()

    try:
        for idx, category in enumerate(CATEGORIES, 1):
            log.info("\n[%d/%d] %s", idx, len(CATEGORIES), category["name"])
            try:
                cat_products = scrape_category(driver, category)
                if cat_products:
                    nested[category["name"]] = cat_products
                    total_products += len(cat_products)
                # Save after every category — safe against Ctrl+C
                save(nested, total_products)
                log.info("[%d/%d] Total so far: %d products", idx, len(CATEGORIES), total_products)
            except Exception as e:
                log.error("Fatal error in '%s': %s", category["name"], e, exc_info=True)
                save(nested, total_products)  # save what we have even on error
            time.sleep(BETWEEN_CATEGORY)

    except KeyboardInterrupt:
        log.warning("Interrupted — saving partial results…")
        save(nested, total_products)

    finally:
        try:
            driver.quit()
        except Exception:
            pass

    log.info("\n" + "=" * 60)
    log.info("DONE — %d products across %d categories", total_products, len(nested))
    for cat, prods in nested.items():
        log.info("  %-35s %d", cat, len(prods))
    log.info("Output: %s | Log: %s", OUTPUT_JSON, log_filename)
    log.info("=" * 60)


if __name__ == "__main__":
    main()