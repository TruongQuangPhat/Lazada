import os
import json
import time
import random
import re
from datetime import date
import logging

try:
    from tqdm import tqdm
    TQDM = True
except Exception:
    TQDM = False

import pandas as pd
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

# Import shared helpers
from until import (
    setup_driver,
    wait_for_captcha_solved,
    extract_price_from_dom,
    extract_product_id,
)

logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


# Most helpers (driver, deep-get, captcha wait, price parsing) are provided by src/until.py


def main():
    links_path = os.path.join("Data", "product_links_test.json")
    if not os.path.exists(links_path):
        logger.error("Missing %s", links_path)
        return

    with open(links_path, 'r', encoding='utf-8') as fh:
        payload = json.load(fh)

    # flatten and dedupe URLs
    urls = []
    seen = set()
    for entry in payload:
        for u in entry.get('links', []):
            if u and u not in seen:
                seen.add(u)
                urls.append(u)

    if not urls:
        logger.info("No product links found in %s", links_path)
        return

    driver = setup_driver()
    rows = []

    iterator = urls if not TQDM else tqdm(urls, desc='Crawl prices', unit='prod')
    for url in iterator:
        try:
            driver.get(url)
            solved = wait_for_captcha_solved(driver, timeout=120, check_interval=2, expected_selectors=[".pdp-mod-product-badge-title-v2"])
            if not solved:
                # skip this URL if captcha timed out
                continue

            # Parse price only from HTML structure (DOM selectors), do not use JS module data
            price, list_price = extract_price_from_dom(driver)

            # If list_price still missing, set it equal to price so discount can be computed.
            # This ensures list_price is never None when price is present (user requested behavior).
            if list_price is None:
                list_price = price

            discount_rate = None
            try:
                if price is not None and list_price is not None and list_price > 0:
                    discount_rate = round(100.0 * (list_price - price) / list_price, 2)
            except Exception:
                discount_rate = None

            # We don't rely on module_data for product id; extract from URL when possible
            product_id = extract_product_id(None, url)
            rows.append({
                'product_id': product_id,
                'price': price,
                'list_price': list_price,
                'discount_rate': discount_rate,
            })

            # polite delay
            time.sleep(0.7 + random.random() * 1.2)
        except Exception:
            logger.exception("Error processing %s", url)
            continue

    driver.quit()

    if not rows:
        logger.warning("No price records collected.")
        return

    today = date.today().isoformat()
    out_path = os.path.join("Data", f"product_price_{today}.csv")
    df = pd.DataFrame(rows)
    try:
        df.to_csv(out_path, index=False, encoding='utf-8-sig')
        logger.info("Saved %d price records to %s", len(df), out_path)
    except Exception:
        logger.exception("Failed to save price CSV to %s", out_path)


if __name__ == '__main__':
    main()
