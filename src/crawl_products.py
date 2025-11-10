import re
import time
import random
import json
import logging
from datetime import datetime
import os
try:
    from tqdm import tqdm
    TQDM_AVAILABLE = True
except Exception:
    TQDM_AVAILABLE = False

import pandas as pd
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from webdriver_manager.chrome import ChromeDriverManager
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, NoSuchElementException
from utils import setup_driver, _deep_get, wait_for_captcha_solved, _is_captcha_present, human_pause, handle_captcha_with_backoff, save_cookies, load_cookies

# Configure basic logging: only INFO and above will be printed
logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def parse_product_data(driver, url):
    """Parse product data from a Lazada product page.

    Logic summary (preserves your original approach):
      - load page
      - wait for and handle CAPTCHA if present
      - try to extract structured data from window.__moduleData__ or window.pdpTrackingData
      - fallback to DOM selectors and meta tags

    Returns a dict of extracted features. Uses safe defaults to avoid NameError.
    """
    # safe defaults
    product_id = None
    category_name = None

    # human-like pause before navigating
    human_pause(driver, min_s=1.0, max_s=3.0, do_mouse=True)
    driver.get(url)
    # small pause to let JS render
    human_pause(driver, min_s=1.0, max_s=3.0, do_mouse=False)

    # Wait for CAPTCHA solved if present. We consider product title / brand link as
    # signals that the real content has loaded after verification.
    solved = wait_for_captcha_solved(
        driver, timeout=300, check_interval=3,
        expected_selectors=[".pdp-mod-product-badge-title-v2", "a.pdp-product-brand-v2__brand-link"]
    )
    if not solved:
        # try exponential backoff up to N attempts (human may solve it)
        max_attempts = 3
        for attempt in range(max_attempts):
            ok = handle_captcha_with_backoff(driver, base_delay=60, max_delay=300, attempts=attempt, save_dir="Data")
            if ok:
                # re-check for content selectors quickly
                try:
                    solved = wait_for_captcha_solved(driver, timeout=300, check_interval=2, expected_selectors=[".pdp-mod-product-badge-title-v2"])
                except Exception:
                    solved = False
                if solved:
                    break
        if not solved:
            raise TimeoutException("CAPTCHA not solved within timeout. Aborting this URL.")
    if not solved:
        raise TimeoutException("CAPTCHA not solved within timeout. Aborting this URL.")

    # After CAPTCHA solved (or no captcha), give the page a moment to load product content
    try:
        WebDriverWait(driver, 15).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, ".pdp-mod-product-badge-title-v2"))
        )
    except Exception:
        # If title doesn't appear within 15s, we continue with JS-based extraction
        logger.debug("Product title did not appear within 15s; attempting JS-based extraction.")

    # Attempt to get structured JS data first (preferred)
    module_data = None
    try:
        module_data = driver.execute_script("return window.__moduleData__ || window.pdpTrackingData || null;")
    except Exception:
        module_data = None

    # If module_data is a JSON string, try to parse it to dict
    if isinstance(module_data, str):
        try:
            module_data = json.loads(module_data)
        except Exception:
            module_data = None

    # Extract from module_data if available
    product_name = ""
    brand_name = ""
    seller_name = ""
    rating_average = ""
    review_count = 0
    quantity_sold = None

    if isinstance(module_data, dict):
        # product name
        product_name = _deep_get(module_data, ["data", "root", "fields", "product", "title"]) or product_name
        # brand: try tracking->brand_name then product.brand.name
        brand_name = _deep_get(module_data, ["data", "root", "fields", "tracking", "brand_name"]) \
            or _deep_get(module_data, ["data", "root", "fields", "product", "brand", "name"]) or brand_name
        # product id candidates from module_data
        product_id = _deep_get(module_data, ["data", "root", "fields", "primaryKey", "itemId"]) \
            or _deep_get(module_data, ["data", "root", "fields", "product", "id"]) or product_id
        # review / rating
        rating_average = _deep_get(module_data, ["data", "root", "fields", "tracking", "pdt_rating"]) or rating_average
        # review count: may exist in review or tracking
        review_count = _deep_get(module_data, ["data", "root", "fields", "review", "total"]) or review_count
        # quantity/sold candidates
        quantity_sold = _deep_get(module_data, ["data", "root", "fields", "tracking", "extraInfo", "sale"]) \
            or _deep_get(module_data, ["data", "root", "fields", "tracking", "sale"]) \
            or _deep_get(module_data, ["data", "root", "fields", "primaryKey", "purchaseQuantity"]) \
            or quantity_sold

    # DOM fallbacks (if module_data incomplete or missing)
    # Use try/except to avoid raising when element missing
    try:
        if not product_name:
            el = driver.find_element(By.CLASS_NAME, "pdp-mod-product-badge-title-v2")
            product_name = el.text.strip()
    except Exception:
        pass

    try:
        if not brand_name:
            brand_name = driver.find_element(By.CSS_SELECTOR, "a.pdp-product-brand-v2__brand-link").text.strip()
    except Exception:
        pass

    try:
        # seller name may be absent on some pages
        seller_el = driver.find_element(By.CSS_SELECTOR, "a.pdp-link_size_l.pdp-link_theme_black.seller-name-v2__detail-name")
        seller_name = seller_el.text.strip() if seller_el is not None else ""
    except Exception:
        seller_name = ""

    try:
        if not rating_average:
            rating_average = driver.find_element(By.CSS_SELECTOR, "span.container-star-v2-score, span.score-average").text.strip()
    except Exception:
        rating_average = rating_average or ""

    # reviews count DOM fallback
    try:
        reviews_count_elem = WebDriverWait(driver, 5).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "span.container-star-v2-count, div.mod-title div.title-text"))
        )
        raw = reviews_count_elem.get_attribute("textContent") or reviews_count_elem.text or ""
        m = re.search(r"(\d+)", raw)
        if m:
            review_count = int(m.group(1))
    except Exception:
        # keep previous value
        pass

    # quantity_sold fallback: check meta tag first
    try:
        if quantity_sold is None:
            try:
                meta_content = driver.find_element(By.CSS_SELECTOR, 'meta[property="al:ios:url"]').get_attribute("content")
            except Exception:
                meta_content = None
            if meta_content:
                m = re.search(r"[?&]sale=(\d+)", meta_content)
                if m:
                    quantity_sold = int(m.group(1))
    except Exception:
        quantity_sold = quantity_sold

    # last-resort: search page_source
    try:
        if quantity_sold is None:
            src = driver.page_source or ""
            m = re.search(r"[?&]sale=(\d+)", src)
            if not m:
                m = re.search(r"(\d{1,7})\s*(?:sold|soldNum|đã bán|sold\\b)", src, flags=re.I)
            if m:
                quantity_sold = int(m.group(1))
    except Exception:
        quantity_sold = quantity_sold

    if quantity_sold is None:
        quantity_sold = 0

    # category_name fallback: try breadcrumb last item
    try:
        if not category_name:
            crumbs = driver.find_elements(By.CSS_SELECTOR, "span.breadcrumb_item_text a")
            if crumbs:
                category_name = crumbs[-1].text.strip()
    except Exception:
        category_name = category_name

    # Build final result dict with only requested fields
    result = {
        "product_id": product_id,
        "product_name": product_name,
        "category": category_name,
        "brand": brand_name,
        "seller": seller_name,
        "rating_avg": rating_average,
        "review_count": review_count,
        "quantity_sold": quantity_sold,
    }

    # Log minimal summary info at DEBUG level so main progress can be shown with tqdm
    logger.debug(
        "Parsed product: '%s' | Brand: '%s' | Category: '%s' | Seller: '%s' | Rating: %s | Reviews: %d | Sold: %d",
        product_name[:60],
        brand_name,
        category_name,
        seller_name,
        rating_average,
        review_count,
        quantity_sold,
    )

    return result


def main():
    # Read product links file located in Data/ and save results into Data/products_data.csv
    links_path = os.path.join("Data", "product_links.json")
    output_csv_file = os.path.join("Data", "products_data.csv")

    # Load links JSON. Expected format: [{"category": "Name", "links": [url1, url2, ...]}, ...]
    try:
        with open(links_path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except FileNotFoundError:
        logger.error("Links file not found: %s", links_path)
        return
    except Exception:
        logger.exception("Failed to read links file: %s", links_path)
        return

    # Flatten list of (url, category)
    jobs = []
    # Support multiple input formats for links file (same logic as crawl_prices):
    # - list of category objects: [{"category": "X", "links": [...]}, ...]
    # - single category object: {"category": "X", "links": [...]}
    # - list of raw URLs: ["https://...", ...]
    # - mapping category->list: {"Mobiles": ["...", ...], ...}
    if isinstance(payload, dict):
        if 'links' in payload and isinstance(payload.get('links'), list):
            cat = payload.get('category')
            for link in payload.get('links', []):
                jobs.append({'url': link, 'category': cat})
        else:
            for k, v in payload.items():
                if isinstance(v, list):
                    for link in v:
                        jobs.append({'url': link, 'category': k})
                elif isinstance(v, str):
                    jobs.append({'url': v, 'category': k})
    elif isinstance(payload, list):
        if payload and isinstance(payload[0], dict):
            for entry in payload:
                if not isinstance(entry, dict):
                    continue
                cat = entry.get('category')
                links = entry.get('links')
                if isinstance(links, list):
                    for link in links:
                        jobs.append({'url': link, 'category': cat})
                else:
                    url = entry.get('url') or entry.get('link')
                    if url:
                        jobs.append({'url': url, 'category': cat})
        else:
            for link in payload:
                if isinstance(link, str):
                    jobs.append({'url': link, 'category': None})
    else:
        logger.error('Unsupported links file format: %s', type(payload))
        return

    if not jobs:
        logger.error("No links found in %s", links_path)
        return

    logger.info("Found %d product links to crawl.", len(jobs))

    driver = setup_driver()
    results = []

    if TQDM_AVAILABLE:
        pbar = tqdm(jobs, desc="Crawling products", unit="prod")
        for job in pbar:
            url = job.get("url")
            cat = job.get("category")
            try:
                data = parse_product_data(driver, url)
                # Prefer category from the links file as authoritative
                if data is not None:
                    if cat:
                        data["category"] = cat
                    results.append(data)
                else:
                    tqdm.write(f"[WARN] parse_product_data returned no data for {url}")
                # polite delay
                time.sleep(1 + random.random() * 2)
            except Exception as e:
                tqdm.write(f"[ERROR] Failed to parse {url}: {e}")
                logger.exception("Failed to parse product %s", url)
    else:
        for job in jobs:
            url = job.get("url")
            cat = job.get("category")
            logger.info("Processing %s (category=%s)", url, cat)
            try:
                data = parse_product_data(driver, url)
                if data is not None:
                    if cat:
                        data["category"] = cat
                    results.append(data)
                else:
                    logger.warning("parse_product_data returned no data for %s", url)
                time.sleep(1 + random.random() * 2)
            except Exception:
                logger.exception("Failed to parse product %s", url)

    driver.quit()

    if not results:
        logger.warning("No product data collected.")
        return

    df = pd.DataFrame(results)
    try:
        if os.path.exists(output_csv_file):
            df.to_csv(output_csv_file, index=False, encoding="utf-8-sig", mode="a", header=False)
        else:
            df.to_csv(output_csv_file, index=False, encoding="utf-8-sig")
        logger.info("Saved %d records to %s", len(results), output_csv_file)
    except Exception:
        logger.exception("Failed to save results to CSV: %s", output_csv_file)


if __name__ == "__main__":
    main()