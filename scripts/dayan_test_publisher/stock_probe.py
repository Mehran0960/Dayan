from __future__ import annotations

import json
import os
import re
from urllib.parse import urlparse

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

SENSITIVE_KEY = re.compile(r"token|auth|cookie|session|password|secret|email|phone|address|bank", re.I)
STOCK_KEY = re.compile(r"stock|inventory|availability|available|quantity|qty|count|variant|option|purchas|order|sellable|instock|outofstock|warehouse|موجود|ناموجود|انبار", re.I)
STOCK_TEXT = re.compile(r"موجود|ناموجود|اتمام موجودی|قابل سفارش|تمام شده|out of stock|in stock|unavailable|sold out|inventory|availability|quantity|stock", re.I)


def normalize_host(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        raise RuntimeError("DAYAN_STORE_HOST is missing.")
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (host.endswith(".affdn.ir") or host.endswith(".affdn.com")):
        raise RuntimeError("DAYAN_STORE_HOST must be a personal HTTPS affdn.ir/affdn.com subdomain.")
    if parsed.username or parsed.password or parsed.port or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise RuntimeError("DAYAN_STORE_HOST must contain only the personal hostname.")
    return f"https://{host}"


def safe_value(value, depth: int = 0):
    if depth > 3:
        return "[nested]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value[:100]
    if isinstance(value, list):
        return [safe_value(item, depth + 1) for item in value[:5]]
    if isinstance(value, dict):
        out = {}
        for key, item in list(value.items())[:60]:
            key_text = str(key)
            if SENSITIVE_KEY.search(key_text):
                out[key_text] = "[redacted]"
            elif STOCK_KEY.search(key_text):
                out[key_text] = safe_value(item, depth + 1)
            elif isinstance(item, (dict, list)):
                nested = safe_value(item, depth + 1)
                if nested not in ({}, []):
                    out[key_text] = nested
        return out
    return str(type(value).__name__)


def relevant_json(data):
    found = []
    def walk(value, path="$", depth=0):
        if depth > 6:
            return
        if isinstance(value, dict):
            for key, item in value.items():
                key_text = str(key)
                if SENSITIVE_KEY.search(key_text):
                    continue
                if STOCK_KEY.search(key_text):
                    found.append({"path": f"{path}.{key_text}", "value": safe_value(item)})
                elif isinstance(item, (dict, list)):
                    walk(item, f"{path}.{key_text}", depth + 1)
        elif isinstance(value, list):
            for index, item in enumerate(value[:30]):
                walk(item, f"{path}[{index}]", depth + 1)
    walk(data)
    return found[:100]


def inspect_product(page, url: str, label: str):
    responses = []
    page.on("response", lambda response: capture_response(response, responses))
    print(f"\n===== BROWSER PRODUCT PROBE {label} =====")
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
    except PlaywrightTimeoutError:
        print("Navigation reached timeout; examining whatever loaded.")
    try:
        page.wait_for_load_state("networkidle", timeout=12000)
    except PlaywrightTimeoutError:
        pass
    page.wait_for_timeout(3500)

    try:
        body_text = page.locator("body").inner_text(timeout=10000)
    except Exception:
        body_text = ""
    snippets = []
    for match in list(STOCK_TEXT.finditer(body_text))[:30]:
        start, end = match.span()
        snippet = re.sub(r"\s+", " ", body_text[max(0, start - 65):min(len(body_text), end + 100)]).strip()
        if snippet and snippet not in snippets:
            snippets.append(snippet[:220])

    controls = page.locator("button, input, select, option, [role='button'], [role='option'], [aria-disabled]")
    control_rows = []
    try:
        count = min(controls.count(), 100)
    except Exception:
        count = 0
    for index in range(count):
        node = controls.nth(index)
        try:
            row = node.evaluate("""el => ({
              tag: el.tagName.toLowerCase(),
              text: (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().slice(0, 110),
              disabled: !!el.disabled,
              ariaDisabled: el.getAttribute('aria-disabled'),
              selected: !!el.selected,
              value: (el.value || '').slice(0, 80),
              classes: (typeof el.className === 'string' ? el.className : '').slice(0, 180),
              role: el.getAttribute('role')
            })""")
            combined = " ".join(str(row.get(k) or "") for k in ("text", "value", "classes", "role"))
            if STOCK_TEXT.search(combined) or row["tag"] in {"select", "option"} or row.get("disabled") or row.get("ariaDisabled"):
                control_rows.append(row)
        except Exception:
            continue

    print("URL_PATH:", urlparse(page.url).path[:180])
    print("TITLE:", (page.title() or "")[:180])
    print("BODY_STOCK_SNIPPETS:", json.dumps(snippets[:25], ensure_ascii=False))
    print("PRODUCT_CONTROLS:", json.dumps(control_rows[:50], ensure_ascii=False))
    print("NETWORK_STOCK_FIELDS:", json.dumps([r for r in responses if r.get("stock_fields")][:35], ensure_ascii=False))
    print("NETWORK_JSON_PATHS:", json.dumps([
        {key: r.get(key) for key in ("status", "path", "content_type")}
        for r in responses if "json" in r.get("content_type", "").lower()
    ][:80], ensure_ascii=False))


def capture_response(response, captured):
    if len(captured) >= 100:
        return
    parsed = urlparse(response.url)
    if parsed.scheme not in ("https", "http"):
        return
    content_type = (response.headers.get("content-type") or "")[:80]
    item = {"status": response.status, "path": parsed.path[:180], "content_type": content_type}
    if "json" in content_type.lower():
        try:
            signals = relevant_json(response.json())
            if signals:
                item["stock_fields"] = signals
        except Exception:
            pass
    captured.append(item)


def main():
    host = normalize_host(os.getenv("DAYAN_STORE_HOST", ""))
    with open(".github/dayan-browser-stock-probe-request.json", encoding="utf-8") as stream:
        request = json.load(stream)
    codes = request.get("product_codes", [])
    if not isinstance(codes, list) or not codes:
        raise RuntimeError("No product codes supplied.")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1365, "height": 1000}, locale="fa-IR", timezone_id="Asia/Tehran")
        page = context.new_page()
        try:
            for code in codes:
                code = str(code)
                if not re.fullmatch(r"\d{4,8}", code):
                    continue
                for route in ("fastcart", "lead"):
                    inspect_product(page, f"{host}/{route}/{code}", f"{route}:{code}")
        finally:
            context.close()
            browser.close()


if __name__ == "__main__":
    main()
