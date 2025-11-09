from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.wait import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

import time
import random
import sys
import select
from selenium.webdriver.common.action_chains import ActionChains
import pandas as pd
import csv
import os
import json
import re
from urllib.parse import urlparse
import logging

# --- Thiết lập Chrome ---
chrome_options = Options()
chrome_options.add_argument("--start-maximized")
chrome_options.add_argument("--no-sandbox")
chrome_options.add_argument("--disable-dev-shm-usage")

# --- Polite crawling / anti-CAPTCHA settings ---
USER_AGENTS = [
    # A small sample; extend if needed
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.1 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
]
chosen_ua = random.choice(USER_AGENTS)
chrome_options.add_argument(f"--user-agent={chosen_ua}")

# Timing configuration to crawl slowly and mimic human behavior
MIN_DELAY = 3      # seconds minimum pause between page loads
MAX_DELAY = 8      # seconds maximum pause between page loads
SCROLL_SLEEP_MIN = 0.8
SCROLL_SLEEP_MAX = 2.0



driver = webdriver.Chrome(options=chrome_options)

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

# Load categories from categories.txt in the script directory
script_dir = os.path.dirname(os.path.abspath(__file__))
categories_path = os.path.join(script_dir, "categories.txt")
logger.info(f"I. Looking for categories file at: {categories_path}")
if os.path.exists(categories_path):
    with open(categories_path, "r", encoding="utf-8") as f:
        categories = [line.strip() for line in f if line.strip()]
    logger.info(f"Found {len(categories)} categories.")
else:
    logger.warning("categories.txt not found in script directory.")
    single = input("Enter one category URL to crawl (or leave empty to exit): ")
    if not single.strip():
        logger.error("No categories provided. Exiting.")
        driver.quit()
        raise SystemExit(1)
    categories = [single.strip()]

# Chờ sản phẩm load (reused for each page)
wait = WebDriverWait(driver, 15)

# Hàm scroll để tránh bị chặn
def scroll_page(driver):
    """Scroll in steps with small random delays to mimic a human."""
    for pixels in [400, 800, 1200, 1600]:
        try:
            driver.execute_script(f"window.scrollTo(0, {pixels});")
        except Exception:
            # ignore transient JS errors
            pass
        time.sleep(random.uniform(SCROLL_SLEEP_MIN, SCROLL_SLEEP_MAX))


def human_pause(min_s=MIN_DELAY, max_s=MAX_DELAY):
    """Sleep a randomized interval and do a tiny mouse move to appear human."""
    s = random.uniform(min_s, max_s)
    logger.info("Pausing %.1fs to mimic human delay...", s)
    time.sleep(s)
    try:
        # small random mouse jitter
        ActionChains(driver).move_by_offset(random.randint(-50, 50), random.randint(-50, 50)).perform()
    except Exception:
        # ignore if ActionChains not available or move fails
        pass


def wait_for_manual_captcha(timeout=60):
    """Wait up to `timeout` seconds for user to manually solve CAPTCHA.
    The user can press Enter to continue early. Uses select on stdin so it doesn't block indefinitely.
    """
    print(f"\n--- First run: waiting up to {timeout}s for manual CAPTCHA solve. Press Enter to continue early ---\n")
    start = time.time()
    while True:
        remaining = max(0, timeout - (time.time() - start))
        if remaining <= 0:
            print("Timeout reached, continuing...")
            return False
        # wait for stdin ready or timeout
        r, _, _ = select.select([sys.stdin], [], [], remaining)
        if r:
            _ = sys.stdin.readline()
            print("User signaled to continue.")
            return True
        # loop will exit when timeout reached


# Flag to mark the very first navigation iteration
# We will wait for manual CAPTCHA only on page 1 of each category (i == 1)


# CAPTCHA checks removed per user request

# Nhập số trang muốn crawl
n = int(input("III. Nhập số trang muốn crawl (VD: 2): "))

all_results = []

for raw in categories:
    # Parse line like: '1. Mobiles https://...'
    raw = raw.strip()
    if not raw:
        continue
    try:
        left, url = raw.rsplit(" ", 1)
        name = re.sub(r"^\d+\.\s*", "", left).strip()
    except ValueError:
        url = raw
        name = urlparse(url).path.strip("/") or urlparse(url).netloc

    logger.info(f"\n=== Crawling category: '{name}' -> {url} ===")
    product_links = []

    for i in range(1, n + 1):
        # Build page URL
        if "?" in url:
            page_url = f"{url}&page={i}"
        else:
            page_url = f"{url}?page={i}"

        logger.info(f"\n----- PAGE {i}: {page_url} -----")

        # If this is page 1 for the current category, give operator up to 60s to solve CAPTCHA manually
       
        # human-like pause before navigating
        human_pause()
        driver.get(page_url)
        if i == 1:
            try:
                wait_for_manual_captcha(60)
            except Exception:
                # if select/stdin isn't available for some reason, fall back to sleep
                time.sleep(60)
        # CAPTCHA handling removed per user request; continue without automatic checks

        # Chờ sản phẩm hiện (best-effort)
        try:
            wait.until(EC.presence_of_all_elements_located((By.CSS_SELECTOR, ".Bm3ON")))
        except Exception:
            # If specific selector not found, continue and try to collect anchors
            logger.warning("Specific product selector '%s' not found on %s; trying anchors fallback.", ".Bm3ON", page_url)

        # Cuộn để load đầy đủ
        scroll_page(driver)
        time.sleep(1)

        # Lấy danh sách sản phẩm bằng selector
        products = driver.find_elements(By.CSS_SELECTOR, ".Bm3ON")
        if products:
            logger.info("Tìm thấy %d sản phẩm (cards) trên trang %d.", len(products), i)
            for idx, product in enumerate(products, start=1):
                try:
                    product_link = product.find_element(By.CSS_SELECTOR, "a").get_attribute("href")
                except Exception:
                    continue
                if product_link:
                    product_links.append(product_link)
                    logger.debug("--- Sản phẩm %d: %s", idx, product_link)
        else:
            # Fallback: collect anchors and filter
            anchors = driver.find_elements(By.TAG_NAME, "a")
            examined = 0
            candidates = []
            for a in anchors:
                try:
                    href = a.get_attribute("href")
                    text = (a.get_attribute("textContent") or "").strip().lower()
                except Exception:
                    continue
                if not href:
                    continue
                examined += 1
                # simple filters
                if href.startswith("javascript:") or href.startswith("mailto:"):
                    continue
                parsed = urlparse(href)
                if parsed.netloc and parsed.netloc != urlparse(url).netloc:
                    continue
                # heuristics: look for product-like patterns in href or anchor text
                low = href.lower()
                heuristics = ["/product", "/products", "/p/", "/item/", "/dp/"]
                if any(pat in low for pat in heuristics) or any(kw in text for kw in ["product", "item", "buy", "mua"]):
                    candidates.append(href)
                else:
                    # allow deep-paths as a weak signal (path segments >=3)
                    if len(parsed.path.split("/")) >= 3 and parsed.path.strip("/"):
                        candidates.append(href)

            # Deduplicate while preserving order
            seen = set()
            deduped = []
            for c in candidates:
                if c not in seen:
                    seen.add(c)
                    deduped.append(c)
            product_links.extend(deduped)
            logger.info("Examined %d anchors, found %d candidate product links on page %d.", examined, len(deduped), i)

    # Deduplicate and sort links for this category
    unique_links = sorted(dict.fromkeys(product_links))
    all_results.append({"category": name, "links": unique_links})

    logger.info("Category '%s' collected %d unique product links.", name, len(unique_links))

# Write JSON output
json_path = os.path.join(script_dir, "product_links.json")
with open(json_path, "w", encoding="utf-8") as jf:
    json.dump(all_results, jf, ensure_ascii=False, indent=2)

logger.info("\n✅ Hoàn tất! Đã lưu file JSON tại: %s", json_path)

driver.quit()
