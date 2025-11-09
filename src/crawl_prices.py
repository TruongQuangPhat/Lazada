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
from utils import (
    setup_driver,
    wait_for_captcha_solved,
    extract_price_from_dom,
    extract_product_id,
    human_pause,
    handle_captcha_with_backoff,
    _is_captcha_present,
)

logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

# Most helpers (driver, deep-get, captcha wait, price parsing) are provided by src/until.py

def main():
    links_path = os.path.join("Data", "product_links_test.json")
    if not os.path.exists(links_path):
        logger.error("Missing %s", links_path)
        return

    try:
        with open(links_path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except FileNotFoundError:
        logger.error("Links file not found: %s", links_path)
        return
    except Exception:
        logger.exception("Failed to read links file: %s", links_path)
        return

    # flatten and dedupe URLs
    jobs = []
    for entry in payload:
        cat = entry.get("category")
        for link in entry.get("links", []):
            jobs.append({"url": link, "category": cat})

    if not jobs:
        logger.error("No links found in %s", links_path)
        return

    logger.info("Found %d product links to crawl.", len(jobs))

    driver = setup_driver()
    rows = []

    iterator = jobs if not TQDM else tqdm(jobs, desc='Crawl prices', unit='prod')
    for job in iterator:
        try:
            # each job is a dict {'url': ..., 'category': ...}
            url = job.get('url') if isinstance(job, dict) else job
            # human-like pause before navigating
            human_pause(driver, min_s=1.0, max_s=3.0, do_mouse=True)
            driver.get(url)
            # short pause for rendering
            human_pause(driver, min_s=1.0, max_s=3.0, do_mouse=False)

            solved = wait_for_captcha_solved(driver, timeout=300, check_interval=2, expected_selectors=[".pdp-mod-product-badge-title-v2"])
            if not solved:
                # try exponential backoff attempts; if still not cleared, skip URL
                max_attempts = 3
                cleared = False
                for attempt in range(max_attempts):
                    cleared = handle_captcha_with_backoff(driver, base_delay=60, max_delay=300, attempts=attempt, save_dir="Data")
                    if cleared:
                        # quick re-check
                        try:
                            cleared = wait_for_captcha_solved(driver, timeout=300, check_interval=2, expected_selectors=[".pdp-mod-product-badge-title-v2"])
                        except Exception:
                            cleared = False
                    if cleared:
                        break
                if not cleared:
                    logger.warning("Skipping %s due to unresolved CAPTCHA", url)
                    continue

            # Parse price only from HTML structure (DOM selectors)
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
