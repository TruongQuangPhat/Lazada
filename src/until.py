import time
import random
import re
import json
import logging
from datetime import datetime
import os

from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from webdriver_manager.chrome import ChromeDriverManager
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

logger = logging.getLogger(__name__)


def setup_driver(user_agent=None):
    """Create a Chrome webdriver instance with basic anti-detection options.

    Returns a Selenium WebDriver instance.
    """
    opts = Options()
    opts.add_argument("--start-maximized")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_experimental_option("excludeSwitches", ["enable-automation"])
    opts.add_experimental_option("useAutomationExtension", False)
    opts.add_argument("--disable-blink-features=AutomationControlled")
    if user_agent:
        opts.add_argument(f"user-agent={user_agent}")
    else:
        # sensible default UA
        opts.add_argument(
            "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
        )

    service = Service(ChromeDriverManager().install())
    driver = webdriver.Chrome(service=service, options=opts)
    try:
        # hide webdriver flag
        driver.execute_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
    except Exception:
        pass
    return driver


def _deep_get(dct, path, default=None):
    """Safely fetch nested values from dict-like structures.

    path is a list of keys; returns default if traversal fails.
    """
    cur = dct
    for k in path:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(k, default)
    return cur


def _is_captcha_present(driver):
    """Heuristic check whether a page is showing a CAPTCHA or challenge."""
    try:
        src = (driver.page_source or "").lower()
        title = (driver.title or "").lower()
    except Exception:
        return False

    tokens = ["captcha", "please verify", "are you human", "recaptcha", "h-captcha", "cloudflare", "cf-challenge"]
    for t in tokens:
        if t in src or t in title:
            return True

    try:
        if driver.find_elements(By.CSS_SELECTOR, "iframe[src*='recaptcha'], iframe[src*='hcaptcha']"):
            return True
    except Exception:
        pass
    return False


def wait_for_captcha_solved(driver, timeout=300, check_interval=3, expected_selectors=None):
    """Wait (silently) until CAPTCHA is solved or expected selectors appear.

    Returns True when recovered, False on timeout.
    """
    start = time.time()
    if not _is_captcha_present(driver):
        return True

    while True:
        if time.time() - start > timeout:
            return False

        if expected_selectors:
            for sel in expected_selectors:
                try:
                    WebDriverWait(driver, 2).until(EC.presence_of_element_located((By.CSS_SELECTOR, sel)))
                    time.sleep(0.5 + random.random())
                    return True
                except Exception:
                    pass

        try:
            if not _is_captcha_present(driver):
                time.sleep(0.5 + random.random())
                return True
        except Exception:
            pass

        time.sleep(check_interval)


def extract_price_from_dom(driver):
    """DOM fallbacks for price/list_price extraction."""
    price = None
    list_price = None
    try:
        el = driver.find_element(By.CSS_SELECTOR, "span.pdp-price, span.pd-price, span.pdp-price_title")
        if el:
            text = el.text or el.get_attribute('textContent') or ''
            price = int(re.sub(r"[^0-9]", "", text)) if re.search(r"\d", text) else None
    except Exception:
        price = price

    try:
        lp_el = driver.find_element(By.CSS_SELECTOR, "span.pdp-price_type_deleted, span.pdp-price--original, span.pdp-price__original")
        if lp_el:
            text = lp_el.text or lp_el.get_attribute('textContent') or ''
            list_price = int(re.sub(r"[^0-9]", "", text)) if re.search(r"\d", text) else None
    except Exception:
        list_price = list_price
    
    # Try Lazada v2 selectors first (from provided HTML):
    selectors_price = [
        "span.pdp-v2-product-price-content-salePrice-amount",
        "div.pdp-v2-product-price-content-salePrice span",
        # older/other variants
        "span.pdp-price, span.pd-price, span.pdp-price_title",
    ]
    selectors_list = [
        "span.pdp-v2-product-price-content-originalPrice-amount",
        "div.pdp-v2-product-price-content-originalPrice span",
        # older/other variants
        "span.pdp-price_type_deleted, span.pdp-price--original, span.pdp-price__original",
    ]
    
    def _extract_first(selectors):
        for sel in selectors:
            try:
                el = driver.find_element(By.CSS_SELECTOR, sel)
                if el:
                    text = (el.text or el.get_attribute('textContent') or '').strip()
                    if text and re.search(r"\d", text):
                        num = int(re.sub(r"[^0-9]", "", text))
                        return num
            except Exception:
                continue
        return None
    
    price = _extract_first(selectors_price)
    list_price = _extract_first(selectors_list)

    return price, list_price


def extract_product_id(module_data, url):
    pid = None
    if isinstance(module_data, dict):
        pid = _deep_get(module_data, ["data", "root", "fields", "primaryKey", "itemId"]) or _deep_get(module_data, ["data", "root", "fields", "product", "id"]) or pid
    if not pid:
        m = re.search(r"pdp-i(\d+)\.html", url)
        if m:
            pid = m.group(1)
    return pid


def scroll_page(driver, pixels=None, sleep_min=0.8, sleep_max=2.0):
    """Scroll the page down in steps to trigger lazy-loading."""
    if pixels is None:
        pixels = [400, 800, 1200, 1600]
    for p in pixels:
        try:
            driver.execute_script(f"window.scrollTo(0, {p});")
        except Exception:
            pass
        time.sleep(random.uniform(sleep_min, sleep_max))


def human_pause(min_s=1.0, max_s=3.0):
    """Sleep a randomized interval to appear human-like."""
    time.sleep(random.uniform(min_s, max_s))


def wait_for_manual_captcha(timeout=60):
    """Simple blocking wait for a human to solve captcha or press Enter (used by link crawler).

    This function is intentionally simple and prints messaging to the console.
    """
    try:
        import sys, select
        print(f"\n--- Waiting up to {timeout}s for manual CAPTCHA solve. Press Enter to continue early ---\n")
        start = time.time()
        while True:
            remaining = max(0, timeout - (time.time() - start))
            if remaining <= 0:
                print("Timeout reached, continuing...")
                return False
            r, _, _ = select.select([sys.stdin], [], [], remaining)
            if r:
                _ = sys.stdin.readline()
                print("User signaled to continue.")
                return True
    except Exception:
        # Fallback: simple sleep when select/stdin not available
        time.sleep(timeout)
        return False
