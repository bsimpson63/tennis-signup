#!/usr/bin/env python3
"""
Tennis class signup script for wac.clubautomation.com.
Uses the by-date calendar view to find open "Pro on Duty" slots and register.
Checkout is completed via direct API call with a CapSolver-generated Turnstile token.
"""

import sys
import re  # used in get_cart_item_id
import datetime  # used in main() for timestamp
import time
import requests
import capsolver
import config
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    TimeoutException,
    NoSuchElementException,
    StaleElementReferenceException,
)

BASE_URL = "https://wac.clubautomation.com"

def log(msg):
    print(f"[tennis-signup] {msg}", flush=True)


def wait_for_page_load(driver):
    WebDriverWait(driver, config.TIMEOUT).until(
        lambda d: d.execute_script("return document.readyState") == "complete"
    )
    time.sleep(1)


def make_driver():
    options = webdriver.ChromeOptions()
    options.add_argument("--headless")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    if config.CHROMIUM_PATH:
        options.binary_location = config.CHROMIUM_PATH
    if config.CHROMEDRIVER_PATH:
        from selenium.webdriver.chrome.service import Service
        return webdriver.Chrome(service=Service(config.CHROMEDRIVER_PATH), options=options)
    return webdriver.Chrome(options=options)


def login(driver):
    log("Logging in...")
    driver.get(BASE_URL)
    wait_for_page_load(driver)
    driver.find_element(By.NAME, "login").send_keys(config.USERNAME)
    driver.find_element(By.NAME, "password").send_keys(config.PASSWORD)
    driver.find_element(By.CSS_SELECTOR, 'input[type="submit"], button[type="submit"]').click()
    try:
        WebDriverWait(driver, config.TIMEOUT).until(lambda d: "/member" in d.current_url)
    except TimeoutException:
        pass
    wait_for_page_load(driver)
    time.sleep(2)

    errors = driver.find_elements(By.CSS_SELECTOR, ".error, .alert-danger")
    if errors:
        log(f"Login failed: {errors[0].text}")
        sys.exit(1)

    log(f"Logged in. URL: {driver.current_url}")


def load_by_date_view(driver):
    log("Navigating to Group Activities (by-date view)...")
    driver.find_element(By.XPATH, "//a[contains(text(), 'Group Activities')]").click()
    wait_for_page_load(driver)

    try:
        tab = WebDriverWait(driver, 5).until(
            EC.visibility_of_element_located((By.CSS_SELECTOR,
                "#byDateTab, [data-tab='by-date'], a[href*='by-date']"))
        )
        driver.execute_script("arguments[0].click()", tab)
        wait_for_page_load(driver)
        time.sleep(1)
        log(f"Switched to By Date view. URL: {driver.current_url}")
    except TimeoutException:
        log("By Date tab not found, may already be active.")


def add_to_cart(driver, title):
    """Select member and add to cart (Sign Up button already clicked). Returns True on success."""
    try:
        WebDriverWait(driver, 10).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, ".members-list"))
        )
    except TimeoutException:
        log("  Popup members list not found.")
        return False

    selected = driver.execute_script("""
        const getName = el => el.querySelector('span[id$="-name"]').textContent.trim();
        const already = document.querySelector('.select-member.registered');
        if (already) return getName(already);
        const member = document.querySelector('.select-member.approved');
        if (!member) return null;
        member.click();
        return getName(member);
    """)
    if not selected:
        log("  No approved member found in popup.")
        return False
    log(f"  Selected member: {selected}")
    time.sleep(0.5)

    driver.execute_script("document.querySelector('#add-to-cart').click()")

    try:
        WebDriverWait(driver, 8).until(lambda d: d.execute_script(
            "const el = document.querySelector('.view_cart_text'); "
            "return el && !el.innerText.includes('(0)');"
        ))
    except TimeoutException:
        log("  Cart did not update after clicking Add to Cart.")
        return False

    cart_text = driver.find_element(By.CSS_SELECTOR, ".view_cart_text").text
    log(f"  Cart updated: '{cart_text}'")
    return True


def get_cart_item_id(driver):
    """Navigate to cart page and extract the cart item ID from the page HTML."""
    driver.get(f"{BASE_URL}/member/cart")
    wait_for_page_load(driver)
    time.sleep(1)

    match = re.search(r'/cart_items/(\d+)/', driver.page_source)
    if match:
        cart_item_id = match.group(1)
        log(f"  Cart item ID: {cart_item_id}")
        return cart_item_id

    log("  Could not find cart item ID in cart page HTML.")
    return None


def solve_turnstile(retries=5):
    """Use CapSolver to solve the Cloudflare Turnstile challenge.

    CapSolver occasionally fails a burst of solves in a row ("Captcha solve
    failed"), so back off progressively (10s, 20s, 30s, ...) between attempts.
    """
    capsolver.api_key = config.CAPSOLVER_API_KEY
    for attempt in range(1, retries + 1):
        try:
            log(f"  Solving Cloudflare Turnstile via CapSolver (attempt {attempt}/{retries})...")
            solution = capsolver.solve({
                "type": "AntiTurnstileTaskProxyLess",
                "websiteURL": config.CF_TURNSTILE_URL,
                "websiteKey": config.CF_TURNSTILE_SITE_KEY,
            })
            token = solution.get("token")
            if token:
                log("  Turnstile solved.")
                return token
            log(f"  CapSolver returned unexpected response: {solution}")
        except Exception as e:
            log(f"  CapSolver attempt {attempt} failed: {e}")
            if attempt < retries:
                time.sleep(10 * attempt)
    return None


def submit_payment(driver, cart_item_id, turnstile_token):
    """POST the payment directly using the session cookies from the browser."""
    cookies = {c["name"]: c["value"] for c in driver.get_cookies()}

    url = (f"{BASE_URL}/member/cart/step/1/cart_items/{cart_item_id}/"
           f"?ajax=1&ajax=true")

    headers = {
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "X-Requested-With": "XMLHttpRequest",
        "X-Prototype-Version": "1.7",
        "Origin": BASE_URL,
        "Referer": f"{BASE_URL}/member/cart",
        "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/137.0.0.0 Safari/537.36"),
    }

    payload = {
        "ajax": "1",
        "active_gateway": "CashFlow",
        "user_id": config.MEMBER_USER_ID,
        "continue": "1",
        "account": config.PAYMENT_ACCOUNT,
        "bill_street_address": config.BILL_STREET_ADDRESS,
        "bill_city": config.BILL_CITY,
        "bill_state": config.BILL_STATE,
        "captcha-site-key": config.CF_TURNSTILE_SITE_KEY,
        "cf-turnstile-response": turnstile_token,
    }

    log(f"  Submitting payment to {url}...")
    response = requests.post(url, data=payload, cookies=cookies, headers=headers, timeout=30)
    log(f"  Response: {response.status_code}")
    log(f"  Response body: {response.text[:500]}")
    return response


def parse_date_from_text(text):
    """Try to extract a date from a text string. Returns datetime.date or None."""
    month_names = {
        'january': 1, 'february': 2, 'march': 3, 'april': 4,
        'may': 5, 'june': 6, 'july': 7, 'august': 8,
        'september': 9, 'october': 10, 'november': 11, 'december': 12,
    }
    today = datetime.date.today()

    # Try "March 30, 2026" or "Monday, March 30, 2026" (with explicit year)
    m = re.search(r'\b([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})\b', text)
    if m:
        month = month_names.get(m.group(1).lower())
        if month:
            try:
                return datetime.date(int(m.group(3)), month, int(m.group(2)))
            except ValueError:
                pass

    # Try "March 30" or "Monday, March 30" (no year — pick nearest future occurrence)
    m = re.search(r'\b([A-Za-z]+)\s+(\d{1,2})\b', text)
    if m:
        month = month_names.get(m.group(1).lower())
        if month:
            for year in [today.year, today.year + 1]:
                try:
                    d = datetime.date(year, month, int(m.group(2)))
                    if d >= today:
                        return d
                except ValueError:
                    pass

    return None


def get_block_date(driver, block):
    """Find the date for a class block by checking its text and preceding DOM headings."""
    d = parse_date_from_text(block.text)
    if d:
        return d

    heading_text = driver.execute_script("""
        const block = arguments[0];
        function findDateHeading(el) {
            let sib = el.previousElementSibling;
            while (sib) {
                const t = sib.textContent.trim();
                if (t.length < 80 && /[A-Za-z]+ \\d{1,2}/.test(t)) return t;
                sib = sib.previousElementSibling;
            }
            return null;
        }
        let result = findDateHeading(block);
        if (!result && block.parentElement) result = findDateHeading(block.parentElement);
        return result;
    """, block)

    if heading_text:
        return parse_date_from_text(heading_text)

    return None


def occurrence_state(driver, event_url, class_date):
    """Return the registration state of a specific class occurrence.

    The by-date overview shows "Sign Up" even for classes you are already
    registered for, so it cannot be trusted for de-duplication. This opens the
    class's event-info page (which reports the true per-occurrence state) in a
    separate browser tab, leaving the overview page intact, and returns one of:
    'registered', 'open', 'notopen', 'full', or 'unknown' for the given date.
    """
    date_label = class_date.strftime("%B %d")  # e.g. "September 16", "October 07"
    main = driver.current_window_handle
    driver.switch_to.new_window("tab")
    try:
        driver.get(event_url)
        try:
            WebDriverWait(driver, config.TIMEOUT).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, "section.event-area li"))
            )
        except TimeoutException:
            log(f"  Could not load event page for {date_label}; treating as unknown.")
            return "unknown"
        for li in driver.find_elements(By.CSS_SELECTOR, "section.event-area li"):
            if date_label not in li.text:
                continue
            btns = li.find_elements(By.CSS_SELECTOR, ".register_button")
            if not btns:
                return "unknown"
            cls = btns[0].get_attribute("class") or ""
            if "register-button-registered" in cls:
                return "registered"
            if "register-button-now" in cls:
                return "open"
            if "register-button-closed" in cls:
                return "notopen" if "not yet" in (btns[0].text or "").lower() else "full"
            return "unknown"
        return "unknown"
    finally:
        driver.close()
        driver.switch_to.window(main)


def scan_for_matches(driver):
    """Return candidate matches for the configured classes as
    (block, btn, title, class_date, event_url, in_cart) tuples.

    The by-date calendar re-renders asynchronously right after it loads, which
    can invalidate element references mid-scan (StaleElementReferenceException).
    Wait for the block count to settle first, then re-read from scratch on any
    stale reference, up to a few attempts. Propagates TimeoutException if no
    blocks ever appear.
    """
    WebDriverWait(driver, config.TIMEOUT).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, "div.block"))
    )

    # Let the async re-render settle: wait until the block count stops changing.
    prev = -1
    for _ in range(10):
        count = len(driver.find_elements(By.CSS_SELECTOR, "div.block"))
        if count == prev:
            break
        prev = count
        time.sleep(0.5)

    attempts = 4
    for attempt in range(1, attempts + 1):
        try:
            all_blocks = driver.find_elements(By.CSS_SELECTOR, "div.block")
            open_blocks = [
                b for b in all_blocks
                if b.find_elements(By.CSS_SELECTOR, ".register_button:not(.register-button-closed)")
            ]
            log(f"Found {len(open_blocks)} class(es) with open registration.")

            # Collect all matching blocks; the caller takes the last (furthest out).
            matches = []
            for block in open_blocks:
                container_text = block.text.strip()
                matched_name = next(
                    (name for name in config.CLASS_NAMES if name.lower() in container_text.lower()),
                    None
                )
                if not matched_name:
                    continue
                title = ""
                for line in container_text.splitlines():
                    line = line.strip()
                    if matched_name.lower() in line.lower():
                        title = line
                        break
                btn = block.find_element(By.CSS_SELECTOR, ".register_button:not(.register-button-closed)")
                # A class left in the cart by an earlier run whose checkout failed
                # (e.g. CapSolver outage) is kept as a candidate so this run can
                # finish the checkout instead of skipping it.
                in_cart = "in cart" in (btn.text.strip() or "").lower()
                class_date = get_block_date(driver, block)
                today = datetime.date.today()
                if class_date is None:
                    log(f"  Skipping '{title}' — could not determine class date.")
                    continue
                days_out = (class_date - today).days
                if days_out < 6:
                    log(f"  Skipping '{title}' — {days_out} day(s) away (need at least 6).")
                    continue
                event_url = ""
                try:
                    event_url = block.find_element(
                        By.CSS_SELECTOR, "a[href*='event-info']").get_attribute("href")
                except NoSuchElementException:
                    log(f"  '{title}' — no event-info link found; cannot verify registration state.")
                log(f"  '{title}' is {days_out} day(s) away ({class_date})"
                    + (" — already in cart." if in_cart else "."))
                matches.append((block, btn, title, class_date, event_url, in_cart))
            return matches
        except StaleElementReferenceException:
            if attempt == attempts:
                raise
            log(f"  Calendar re-rendered mid-scan (attempt {attempt}/{attempts}); re-reading...")
            time.sleep(2)


def find_and_register(driver):
    if not config.CLASS_NAMES:
        log("No classes configured. Add classes via the web UI.")
        return False

    log("Searching for: " + ", ".join(config.CLASS_NAMES))

    try:
        matches = scan_for_matches(driver)
    except TimeoutException:
        log(f"No class entries found on page. URL: {driver.current_url}")
        return False

    if not matches:
        log("No open classes found today.")
        return False

    # Evaluate candidates furthest-out first. The by-date overview shows "Sign Up"
    # even for classes already registered for, so confirm each candidate's true
    # state on its event-info page and skip anything already registered (whether it
    # was booked by this script or manually) or not actually open yet.
    # A class already in the cart only needs checkout; its event page state may
    # not read as "open" (the spot is held by the cart), so only "registered"
    # rules it out.
    block = btn = title = None
    in_cart = False
    for cand_block, cand_btn, cand_title, cand_date, cand_url, cand_in_cart in reversed(matches):
        state = occurrence_state(driver, cand_url, cand_date) if cand_url else "unknown"
        if state == "registered":
            log(f"  Skipping '{cand_title}' ({cand_date}) — already registered.")
            continue
        if state == "full" and not cand_in_cart:
            log(f"  Skipping '{cand_title}' ({cand_date}) — full.")
            continue
        if state == "notopen" and not cand_in_cart:
            log(f"  Skipping '{cand_title}' ({cand_date}) — registration not open yet.")
            continue
        block, btn, title, in_cart = cand_block, cand_btn, cand_title, cand_in_cart
        log(f"  Selected '{title}' ({cand_date}) — event page state: {state}"
            + (", already in cart." if in_cart else "."))
        break

    if title is None:
        log("No eligible class to register for (already registered, full, or not open yet).")
        return False

    if config.DRY_RUN:
        log("  DRY RUN: Would register. Disable dry run via the web UI to sign up.")
        return True

    # Step 1: add to cart via popup (skipped when resuming a checkout left in
    # the cart by an earlier failed run)
    if in_cart:
        log(f"  '{title}' is already in the cart; resuming checkout.")
    else:
        driver.execute_script("arguments[0].scrollIntoView()", btn)
        driver.execute_script("arguments[0].click()", btn)
        if not add_to_cart(driver, title):
            return False

    # Step 2: get cart item ID
    cart_item_id = get_cart_item_id(driver)
    if not cart_item_id:
        return False

    # Step 3: solve Turnstile
    turnstile_token = solve_turnstile()
    if not turnstile_token:
        log("  Failed to get Turnstile token from CapSolver.")
        return False

    if config.CAPTCHA_TEST_ONLY:
        log("  CAPTCHA_TEST_ONLY: Turnstile solved successfully. Skipping payment submission.")
        log("  Clear your cart at /member/cart before running again.")
        return True

    # Step 4: submit payment directly via requests
    response = submit_payment(driver, cart_item_id, turnstile_token)

    if response.status_code == 200 and "error-field" not in response.text:
        log(f"Successfully registered for '{title}'!")
        return True
    elif response.status_code == 200:
        match = re.search(r'class="error-field[^"]*">\s*(.*?)\s*<br', response.text, re.DOTALL)
        error_msg = match.group(1).strip() if match else "Unknown error (check response body above)"
        log(f"  Registration failed: {error_msg}")
        return False
    else:
        log(f"Payment submission returned status {response.status_code}. Check your account.")
        return False


def main():
    log(datetime.datetime.now().strftime("Starting at %Y-%m-%d %H:%M:%S"))
    driver = make_driver()
    driver.implicitly_wait(config.TIMEOUT)

    try:
        login(driver)
        load_by_date_view(driver)
        find_and_register(driver)
    except Exception as e:
        log(f"Error: {e}")
        raise
    finally:
        driver.quit()


if __name__ == "__main__":
    main()
