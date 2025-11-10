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
from selenium.webdriver.common.action_chains import ActionChains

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
    """Wait until CAPTCHA is cleared or expected selectors appear.

    Behavior changes:
      - If ``timeout`` is None the function will wait indefinitely until the
        page shows one of the ``expected_selectors`` or the CAPTCHA is no
        longer detected (manual solve by operator).
      - If ``timeout`` is a number, the function keeps the previous behavior
        and returns False after the timeout elapses.

    Returns True when recovered, False on timeout.
    """
    start = time.time()
    # If we don't detect a captcha at all, return immediately
    try:
        if not _is_captcha_present(driver):
            return True
    except Exception:
        # If detection fails, be conservative and continue waiting
        pass

    # Use DEBUG here so ordinary runs at INFO level don't show a repetitive captcha prompt.
    logger.debug("CAPTCHA/challenge detected - waiting for manual solve (timeout=%s)",
                 "infinite" if timeout is None else f"{timeout}s")

    start = time.time()
    loop_count = 0
    while True:
        # Enforce timeout only when it's a number; None == wait forever
        if timeout is not None and (time.time() - start) > float(timeout):
            logger.warning("Timed out waiting for CAPTCHA to be solved after %.0f seconds", time.time() - start)
            return False

        # If the page shows any expected selector, assume captcha cleared
        if expected_selectors:
            for sel in expected_selectors:
                try:
                    # Use a slightly longer per-selector wait to avoid false negatives
                    per_sel_wait = 5 if timeout is None else min(5, max(2, int(float(timeout) / 10)))
                    WebDriverWait(driver, per_sel_wait).until(EC.presence_of_element_located((By.CSS_SELECTOR, sel)))
                    elapsed = time.time() - start
                    time.sleep(0.5 + random.random())
                    logger.debug("Detected expected selector '%s' after %.1fs - assuming CAPTCHA cleared", sel, elapsed)
                    return True
                except Exception:
                    # not present yet, continue polling
                    pass

        # If captcha heuristic no longer detects a challenge, assume solved
        try:
            if not _is_captcha_present(driver):
                elapsed = time.time() - start
                time.sleep(0.5 + random.random())
                logger.debug("CAPTCHA no longer detected after %.1fs - continuing", elapsed)
                return True
        except Exception:
            # transient error checking captcha presence; ignore and retry
            pass
        loop_count += 1
        logger.debug("Waiting for CAPTCHA: loop=%d elapsed=%.1fs", loop_count, time.time() - start)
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


def human_pause(driver=None, min_s=1.0, max_s=3.0, do_mouse=True, click=False):
    """Sleep a randomized interval and optionally perform light mouse movements.

    - driver: Selenium webdriver instance (optional). If provided and do_mouse True,
      the function will attempt small ActionChains movements to mimic human jitter.
    - min_s, max_s: sleep interval in seconds (random uniform)
    - do_mouse: enable/disable ActionChains-based movements
    - click: if True, perform a very small harmless click at the end (disabled by default)
    """
    s = random.uniform(min_s, max_s)
    time.sleep(s)

    if not driver or not do_mouse:
        return

    try:
        ac = ActionChains(driver)
        # small sequence of jitter moves
        moves = random.randint(1, 3)
        for _ in range(moves):
            dx = random.randint(-60, 60)
            dy = random.randint(-40, 40)
            # perform a small relative move and pause briefly
            try:
                ac.move_by_offset(dx, dy).pause(0.05 + random.random() * 0.15)
            except Exception:
                # some drivers require starting from an element; try moving to body then offset
                try:
                    body = driver.find_element(By.TAG_NAME, 'body')
                    ac.move_to_element(body).move_by_offset(dx, dy).pause(0.05 + random.random() * 0.15)
                except Exception:
                    # if still failing, skip this move
                    pass
        if click:
            try:
                # perform a tiny harmless click near current position
                ac.click().pause(0.05)
            except Exception:
                pass
        ac.perform()
    except Exception:
        # ignore ActionChains failures (non-fatal)
        pass


def handle_captcha_with_backoff(driver, base_delay=30, max_delay=600, attempts=0, save_dir="Data"):
    """Handle CAPTCHA by saving evidence and waiting with exponential backoff.

    - base_delay: initial wait in seconds (int)
    - max_delay: maximum wait in seconds
    - attempts: number of previous attempts (0 for first)
    - save_dir: directory to save screenshot and HTML for debugging

    Returns True if CAPTCHA seems cleared after waiting, False otherwise.
    """
    try:
        os.makedirs(save_dir, exist_ok=True)
    except Exception:
        pass

    ts = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    screenshot_path = os.path.join(save_dir, f"captcha_screenshot_{ts}.png")
    html_path = os.path.join(save_dir, f"captcha_page_{ts}.html")
    try:
        driver.save_screenshot(screenshot_path)
    except Exception:
        logger.debug("Failed to save captcha screenshot")
    try:
        with open(html_path, "w", encoding="utf-8") as fh:
            fh.write(driver.page_source or "")
    except Exception:
        logger.debug("Failed to save captcha page source")

    delay = min(max_delay, int(base_delay * (2 ** attempts)))
    logger.info("CAPTCHA detected — entering backoff window %ds (attempt %d). Evidence: %s, %s", delay, attempts + 1, screenshot_path, html_path)

    # Use the centralized wait_for_captcha_solved to poll for a manual solve during
    # the backoff window. This gives more consistent behavior (same heuristics
    # and logging) and avoids a single blind sleep followed by a one-time check.
    try:
        solved = wait_for_captcha_solved(driver, timeout=delay, check_interval=min(5, max(1, int(delay // 10))))
        return solved
    except Exception:
        # As a conservative fallback, perform a blocking sleep and then one quick re-check.
        try:
            time.sleep(delay)
        except Exception:
            pass
        try:
            present = _is_captcha_present(driver)
            return not present
        except Exception:
            return False


def save_cookies(driver, path):
    """Save cookies to path (JSON)."""
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(driver.get_cookies(), fh)
        return True
    except Exception:
        logger.exception("Failed to save cookies to %s", path)
        return False


def load_cookies(driver, path, domain_url=None):
    """Load cookies from path. If domain_url provided, navigate there first.

    Returns True on success.
    """
    try:
        if domain_url:
            driver.get(domain_url)
        with open(path, "r", encoding="utf-8") as fh:
            cookies = json.load(fh)
        for c in cookies:
            try:
                # remove expiry where not allowed
                c.pop('sameSite', None)
                driver.add_cookie(c)
            except Exception:
                continue
        return True
    except Exception:
        logger.exception("Failed to load cookies from %s", path)
        return False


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
