"""Anti-Captcha integration helpers for solving reCAPTCHA

This module implements a small helper that uses the Anti-Captcha.com HTTP API
to solve ReCAPTCHA v2 (proxyless). It provides helpers to:

- find the sitekey on the current page (via Selenium driver)
- create a task on Anti-Captcha and poll for the solution
- inject the returned `g-recaptcha-response` token into the page so the
  page's submission can continue

Usage:
    from src.recaptcha import solve_recaptcha_on_current_page
    token = solve_recaptcha_on_current_page(driver, api_key=os.environ.get('ANTICAPTCHA_API_KEY'))

Security: keep your Anti-Captcha API key in an environment variable
(`ANTICAPTCHA_API_KEY`) and do not commit it to source control.
"""
from __future__ import annotations

import os
import re
import time
import json
import logging
from typing import Optional

import requests
from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webdriver import WebDriver

LOGGER = logging.getLogger(__name__)
API_CREATE_TASK = "https://api.anti-captcha.com/createTask"
API_GET_RESULT = "https://api.anti-captcha.com/getTaskResult"


class AntiCaptchaError(RuntimeError):
    pass


def _extract_sitekey_from_driver(driver: WebDriver) -> Optional[str]:
    """Try several strategies to extract a reCAPTCHA sitekey from the page.

    Returns the sitekey string or None if not found.
    """
    # 1) Look for elements with data-sitekey attribute
    try:
        elems = driver.find_elements(By.CSS_SELECTOR, "[data-sitekey]")
        for e in elems:
            val = e.get_attribute("data-sitekey")
            if val:
                LOGGER.debug("Found sitekey via data-sitekey attribute: %s", val)
                return val
    except Exception:
        LOGGER.debug("Error while searching [data-sitekey] elements", exc_info=True)

    # 2) Look for iframe src containing 'k=' (common for recaptcha iframe)
    try:
        iframes = driver.find_elements(By.TAG_NAME, "iframe")
        for f in iframes:
            src = f.get_attribute("src") or ""
            if "api2/anchor" in src or "api2/bframe" in src or "recaptcha" in src:
                m = re.search(r"[?&]k=([A-Za-z0-9_-]+)", src)
                if m:
                    LOGGER.debug("Found sitekey via iframe src: %s", m.group(1))
                    return m.group(1)
    except Exception:
        LOGGER.debug("Error while scanning iframes", exc_info=True)

    # 3) Fallback: search page source for sitekey patterns
    try:
        src = driver.page_source or ""
        m = re.search(r"sitekey['\"]?\s*[:=]\s*['\"]([A-Za-z0-9_-]+)['\"]", src)
        if m:
            LOGGER.debug("Found sitekey in page_source (pattern 1): %s", m.group(1))
            return m.group(1)
        m2 = re.search(r"data-sitekey=['\"]([A-Za-z0-9_-]+)['\"]", src)
        if m2:
            LOGGER.debug("Found sitekey in page_source (pattern 2): %s", m2.group(1))
            return m2.group(1)
    except Exception:
        LOGGER.debug("Error while searching page_source for sitekey", exc_info=True)

    return None


def _create_task(api_key: str, website_url: str, website_key: str) -> int:
    payload = {
        "clientKey": api_key,
        "task": {
            "type": "RecaptchaV2TaskProxyless",
            "websiteURL": website_url,
            "websiteKey": website_key,
        },
    }
    resp = requests.post(API_CREATE_TASK, json=payload, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    if data.get("errorId") and data.get("errorId") != 0:
        raise AntiCaptchaError(f"createTask error: {data.get('errorCode')} {data.get('errorDescription')}")
    task_id = data.get("taskId")
    if not task_id:
        raise AntiCaptchaError(f"createTask did not return taskId: {data!r}")
    LOGGER.debug("Anti-Captcha created task id %s", task_id)
    return int(task_id)


def _get_task_result(api_key: str, task_id: int, timeout: int = 180, poll_interval: float = 5.0) -> str:
    """Poll getTaskResult until ready or timeout. Returns gRecaptchaResponse token."""
    start = time.time()
    payload = {"clientKey": api_key, "taskId": task_id}
    while True:
        if time.time() - start > timeout:
            raise AntiCaptchaError("Timeout waiting for Anti-Captcha task result")
        try:
            resp = requests.post(API_GET_RESULT, json=payload, timeout=30)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # network or JSON error
            LOGGER.debug("Error polling task result, will retry: %s", exc, exc_info=True)
            time.sleep(poll_interval)
            continue

        if data.get("status") == "processing":
            LOGGER.debug("Anti-Captcha task %s processing", task_id)
            time.sleep(poll_interval)
            continue
        if data.get("status") == "ready":
            solution = data.get("solution") or {}
            token = solution.get("gRecaptchaResponse")
            if not token:
                raise AntiCaptchaError(f"task ready but no gRecaptchaResponse in solution: {data!r}")
            LOGGER.debug("Anti-Captcha task %s ready", task_id)
            return token
        # unexpected state
        LOGGER.debug("Unexpected Anti-Captcha response: %s", data)
        time.sleep(poll_interval)


def solve_recaptcha(site_key: str, page_url: str, api_key: Optional[str] = None, timeout: int = 180,
                    poll_interval: float = 5.0) -> str:
    """Solve a reCAPTCHA v2 via Anti-Captcha and return the g-recaptcha-response token.

    Args:
        site_key: the reCAPTCHA site key (widget key)
        page_url: the URL where the captcha appears
        api_key: Anti-Captcha API key; if None, read from env ANTICAPTCHA_API_KEY
        timeout: maximum seconds to wait for a solution
        poll_interval: seconds between polls

    Returns:
        g-recaptcha-response token string

    Raises AntiCaptchaError on failure.
    """
    api_key = api_key or os.environ.get("ANTICAPTCHA_API_KEY")
    if not api_key:
        raise AntiCaptchaError("Anti-Captcha API key not provided; set ANTICAPTCHA_API_KEY or pass api_key")

    task_id = _create_task(api_key=api_key, website_url=page_url, website_key=site_key)
    token = _get_task_result(api_key=api_key, task_id=task_id, timeout=timeout, poll_interval=poll_interval)
    return token


def inject_token_into_page(driver: WebDriver, token: str) -> None:
    """Inject the returned token into the page so forms can pick it up.

    This creates or fills the `textarea#g-recaptcha-response` and dispatches a change event.
    Many pages read that textarea when submitting.
    """
    js = r"""
    (function(token){
      var id = 'g-recaptcha-response';
      var el = document.getElementById(id);
      if(!el){
        el = document.createElement('textarea');
        el.id = id;
        el.name = 'g-recaptcha-response';
        el.style.display = 'block';
        el.style.width = '1px';
        el.style.height = '1px';
        el.style.opacity = 0;
        document.body.appendChild(el);
      }
      el.value = token;
      el.innerHTML = token;
      el.style.display = 'block';
      try{
        var ev = document.createEvent('HTMLEvents');
        ev.initEvent('change', true, true);
        el.dispatchEvent(ev);
      }catch(e){}
    })(arguments[0]);
    """
    driver.execute_script(js, token)


def solve_recaptcha_on_current_page(driver: WebDriver, api_key: Optional[str] = None,
                                   timeout: int = 180, poll_interval: float = 5.0) -> str:
    """High-level helper: extract sitekey from current page, call Anti-Captcha, inject token.

    Returns the g-recaptcha-response token.
    """
    sitekey = _extract_sitekey_from_driver(driver)
    if not sitekey:
        raise AntiCaptchaError("Could not find reCAPTCHA sitekey on the current page")
    page_url = driver.current_url
    LOGGER.info("Requesting Anti-Captcha solution for sitekey=%s url=%s", sitekey, page_url)
    token = solve_recaptcha(site_key=sitekey, page_url=page_url, api_key=api_key,
                            timeout=timeout, poll_interval=poll_interval)
    inject_token_into_page(driver, token)
    # small pause to allow page JS to pick up the change
    time.sleep(0.5)
    return token


if __name__ == '__main__':
    print("This module provides Anti-Captcha helpers for use from other scripts.")
