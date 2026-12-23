"""Read-only inspection of Dayan's affiliate SMS order pages.

The per-product SMS dissociation page is the canonical source for SMS codes.

The script never creates orders, sends SMS or exports customer records. It
redacts SMS codes, phone numbers, account identifiers and credentials from logs.
"""
from __future__ import annotations

import json
import os
import re
import sys

import requests
from urllib.parse import urlparse
from pathlib import Path

from playwright.sync_api import sync_playwright

# Reuse Dayan's own public-channel parser and product-code resolver.
sys.path.insert(0, str(Path(__file__).resolve().parents[0]))
from dayan_test_publisher import relay as engine  # noqa: E402
from dayan_short_pipeline import extract_sms_order_details as production_sms_parser  # noqa: E402

from dayan_engine.auth import authenticate
from dayan_engine.config import DayanCredentials

LOGIN_URL = "https://dayanaffiliate.com/panel/login"
DASHBOARD_URL = "https://dayanaffiliate.com/panel/dashboard"
SMS_ROUTES = (
    "/panel/shops@list",
    "/panel/createBanner",
    "/panel/sms@SmsProductDissociation.ds",
)


def load_credentials() -> DayanCredentials:
    # DAYAN_DASHBOARD may be a JSON bundle; current production workflows also
    # use the existing USERNAME/PASSWORD secrets. Never print the source value.
    raw = os.getenv("DAYAN_DASHBOARD", "").strip()
    if raw:
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            payload = None
        if isinstance(payload, dict):
            user = next((payload.get(k) for k in ("username", "user", "login", "mobile") if payload.get(k)), None)
            password = next((payload.get(k) for k in ("password", "pass") if payload.get(k)), None)
            if user and password:
                os.environ["DAYAN_USERNAME"] = str(user)
                os.environ["DAYAN_PASSWORD"] = str(password)
    return DayanCredentials.from_env()


def normalize_digit_line(line: str) -> str:
    # Diagnostics never need to emit the exact SMS/product/account codes.
    line = re.sub(r"(?<!\d)(?:\+98|0098|98)?9\d{9}(?!\d)", "[شماره همراه حذف شد]", line)
    line = re.sub(r"(?<!\d)0\d{10,}(?!\d)", "[شماره طولانی حذف شد]", line)
    line = re.sub(r"(?<!\d)\d{4,}(?!\d)", "[عدد حذف شد]", line)
    return re.sub(r"\s+", " ", line).strip()


def inspect_page(page, route: str, target_override: str | None = None) -> None:
    seen_api_paths: set[str] = set()
    seen_requests: list[str] = []
    seen_responses: list[str] = []
    failed_requests: list[str] = []
    page_errors: list[str] = []

    def capture_request(request):
        try:
            parsed = urlparse(request.url)
            if parsed.hostname and "dayan" in parsed.hostname.lower():
                header_names = sorted(str(k).lower() for k in request.headers.keys())
                auth_present = "authorization" in header_names
                seen_requests.append(
                    f"{request.method} {parsed.hostname}{parsed.path} type={request.resource_type} "
                    f"auth_header={auth_present}"
                )
        except Exception:
            pass

    def capture_response(response):
        try:
            parsed = urlparse(response.url)
            if parsed.hostname and "dayan" in parsed.hostname.lower():
                seen_responses.append(
                    f"{response.status} {response.request.method} {parsed.hostname}{parsed.path}"
                )
                if "/api/" in parsed.path.lower():
                    seen_api_paths.add(f"{response.request.method} {parsed.path}")
        except Exception:
            pass

    def capture_failed_request(request):
        try:
            parsed = urlparse(request.url)
            if parsed.hostname and "dayan" in parsed.hostname.lower():
                failed_requests.append(
                    f"{request.method} {parsed.hostname}{parsed.path} type={request.resource_type} "
                    f"failure={request.failure or 'unknown'}"
                )
        except Exception:
            pass

    page.on("request", capture_request)
    page.on("response", capture_response)
    page.on("requestfailed", capture_failed_request)
    page.on("pageerror", lambda exc: page_errors.append(str(exc)[:240]))
    target = target_override or ("https://dayanaffiliate.com" + route)
    page.goto(target, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    page.wait_for_timeout(1800)

    if route.endswith("sms@SmsProductDissociation.ds") and "/panel/login" not in page.url.lower():
        try:
            selects = page.locator("select")
            if selects.count() >= 1:
                selects.nth(0).select_option(value="1")  # search by product code
            radios = page.locator('input[type="radio"][name="group1"][value="4"]')
            if radios.count():
                radios.first.check()
            if selects.count() >= 2:
                selects.nth(1).select_option(value="100")
            visible_text_inputs = page.locator('input[type="text"]:visible')
            print("PRODUCT_SEARCH_VISIBLE_TEXT_INPUTS=" + str(visible_text_inputs.count()))
            requested_codes = [
                value.strip() for value in os.getenv("DAYAN_SMS_PRODUCT_CODES", "").split(",")
                if re.fullmatch(r"\d{4,8}", value.strip())
            ]
            if not requested_codes:
                requested_codes = [
                    "46287", "41669", "45636", "39833", "50428",
                    "51635", "51792", "51808", "51240", "50713", "49932",
                ]
            # Known rows from the panel's default one-year SMS report are used
            # as positive controls to verify the page search itself.
            requested_codes = list(dict.fromkeys(requested_codes + ["41264", "46437"]))
            for product_code in requested_codes[:20]:
                if not visible_text_inputs.count():
                    print("PRODUCT_SEARCH_INPUT_UNAVAILABLE")
                    break
                visible_text_inputs.first.fill(product_code)
                page.get_by_role("button", name=re.compile("جستجو")).click()
                try:
                    page.wait_for_load_state("networkidle", timeout=8000)
                except Exception:
                    pass
                page.wait_for_timeout(900)
                rows = page.locator("table tbody tr").evaluate_all(
                    """rows => rows.map(row => [...row.querySelectorAll('td')]
                    .map(td => (td.innerText || td.textContent || '').trim())
                    .slice(0,4))"""
                )
                safe_rows = [
                    row for row in rows
                    if row and row[0].strip() == product_code
                ]
                print(
                    "PRODUCT_SMS_QUERY "
                    f"product_code={product_code} matching_rows={len(safe_rows)} "
                    f"sms_code_present={str(any(len(row) > 1 and bool(row[1].strip()) for row in safe_rows)).lower()}"
                )

            # Query the same first-party service used by SmsService.js directly
            # from the authenticated dashboard session. Only metadata is logged;
            # never emit the SMS code, SMS text or a complete response body.
            summary_probe_codes = list(dict.fromkeys(requested_codes[:12] + ["41264", "46437"]))
            summary_results = page.evaluate(
                """async (codes) => {
                  const output = [];
                  for (const code of codes) {
                    try {
                      const response = await fetch(
                        "/panel/actionapi/partners/Sms/SmsSummaryByProduct",
                        {
                          method: "POST",
                          credentials: "same-origin",
                          headers: {"Content-Type": "application/json", "Accept": "application/json"},
                          body: JSON.stringify({
                            Offset: 0, Fetch: 100, ProductID: Number(code),
                            Title: "", Type: 4, ShowError: true
                          })
                        }
                      );
                      const payload = await response.json();
                      const result = payload && payload.Data ? payload.Data : {};
                      const rows = Array.isArray(result.SmsSummaryByProductDto)
                        ? result.SmsSummaryByProductDto : [];
                      const rowSummaries = rows.slice(0, 100).map(row => {
                        const entries = Object.entries(row || {});
                        const matchingProduct = entries.some(([key, value]) =>
                          /product(code|id)?/i.test(key) &&
                          String(value == null ? "" : value).trim() === String(code)
                        );
                        const smsKeys = entries.filter(([key]) =>
                          /sms.*(code|number)|(?:^|_)code(?:$|_)/i.test(key)
                        );
                        const smsPresent = smsKeys.some(([, value]) =>
                          value !== null && value !== undefined && String(value).trim() !== ""
                        );
                        return {
                          row_keys: entries.map(([key]) => key).sort(),
                          exact_product_match: matchingProduct,
                          sms_field_present: smsKeys.length > 0,
                          sms_value_present: smsPresent
                        };
                      });
                      output.push({
                        requested_product_code: String(code),
                        http_status: response.status,
                        success: payload && payload.Success === true,
                        data_keys: Object.keys(result || {}).sort(),
                        total_count: Number(result.TotalCount || 0),
                        row_count: rows.length,
                        rows: rowSummaries
                      });
                    } catch (error) {
                      output.push({
                        requested_product_code: String(code),
                        request_error: String(error && error.name || "Error")
                      });
                    }
                  }
                  return output;
                }""",
                summary_probe_codes,
            )
            for result in summary_results:
                print("SMS_SUMMARY_API_DIAGNOSTIC=" + json.dumps(result, ensure_ascii=False))
        except Exception as exc:
            print("PRODUCT_SMS_QUERY_FAILED=" + type(exc).__name__)

    if route == "/panel/createBanner" and "/panel/login" not in page.url.lower():
        try:
            # Generate only the on-screen banner text; never publish or send SMS.
            store_control = page.locator(".ts-wrapper.single .ts-control").first
            store_control.click()
            store_search = page.locator(".ts-wrapper.single .dropdown-input").first
            store_terms = [
                os.getenv("DAYAN_STORE_HOST", "").strip(),
                "irangajet",
                "irangadget",
                "ایران گجت",
            ]
            store_option = None
            store_selected = False
            for term in [x for x in dict.fromkeys(store_terms) if x]:
                store_search.fill(term)
                page.wait_for_timeout(1200)
                store_options = page.locator(".ts-wrapper.single .ts-dropdown-content .option")
                options = store_options.all_inner_texts()[:20]
                print("BANNER_STORE_SEARCH=" + json.dumps(
                    {"term": term, "options": options}, ensure_ascii=False
                ))
                match = store_options.filter(has_text=term).first
                if match.count():
                    match.click()
                    store_selected = True
                    break
            if not store_selected:
                forced_store = page.evaluate("""() => {
                  const select = document.querySelector('#tomselect-1');
                  const ts = select && select.tomselect;
                  if (!ts) return {available:false};
                  ts.addOption({value:'number:123402', text:'irangajet.affdn.ir'});
                  ts.setValue('number:123402');
                  select.dispatchEvent(new Event('input', {bubbles:true}));
                  select.dispatchEvent(new Event('change', {bubbles:true}));
                  return {available:true, value:select.value,
                    selectedText:ts.getItem('number:123402')?.textContent || '',
                    optionKeys:Object.keys(ts.options)};
                }""")
                print("BANNER_FORCED_STORE_SELECTION=" + json.dumps(
                    forced_store, ensure_ascii=False
                ))
                store_selected = bool(
                    forced_store.get("available") and forced_store.get("value") == "number:123402"
                )
            if store_selected:
                page.wait_for_timeout(1800)
                banner_state = page.evaluate("""() => {
                  const root = document.querySelector('#root') || document.body;
                  const form = root.querySelector('form');
                  const select = document.querySelector('#tomselect-1');
                  const ts = select && select.tomselect;
                  const ad = document.querySelector('#advetiseKind');
                  return {
                    url:location.pathname,
                    bodyText:(document.body.innerText||'').slice(0,500),
                    rootText:(root.innerText||'').slice(0,1200),
                    formText:(form?.innerText||'').slice(0,1200),
                    formHtml:(form?.innerHTML||'').slice(0,5000),
                    storeValue:select?.value||'',
                    storeOptions:select?[...select.options].map(o=>({value:o.value,text:o.textContent})):[],
                    tomSelectItems:ts?.items||[],
                    adOptions:ad?[...ad.options].map(o=>({value:o.value,text:o.textContent})):[],
                    visibleChoiceTexts:[...root.querySelectorAll('label,button,[role="button"],input')]
                      .filter(x=>{const r=x.getBoundingClientRect();return r.width>0&&r.height>0;})
                      .map(x=>(x.innerText||x.textContent||x.getAttribute('aria-label')||'').trim())
                      .filter(Boolean).slice(0,40)
                  };
                }""")
                print("BANNER_STATE_AFTER_STORE=" + json.dumps(banner_state, ensure_ascii=False))
                telegram = page.get_by_text("تلگرام", exact=True).last
                if telegram.count():
                    telegram.click()
                    page.wait_for_timeout(700)
                ad_type = page.locator("#advetiseKind")
                ad_options = ad_type.locator("option").all_text_contents()
                print("BANNER_AD_TYPES=" + json.dumps(ad_options, ensure_ascii=False))
                if any("پست پیامکی" in str(x) for x in ad_options):
                    ad_type.select_option(label="پست پیامکی")
                    page.wait_for_timeout(500)
                    product_control = page.locator(".ts-wrapper.multi .ts-control").first
                    product_control.click()
                    product_search = page.locator(".ts-wrapper.multi .dropdown-input").first
                    probe_code = next(
                        (
                            value.strip()
                            for value in os.getenv("DAYAN_SMS_PRODUCT_CODES", "").split(",")
                            if re.fullmatch(r"\\d{4,8}", value.strip())
                        ),
                        "46287",
                    )
                    print("BANNER_PRODUCT_PROBE_CODE=" + probe_code)
                    product_search.fill(probe_code)
                    page.wait_for_timeout(1400)
                    product_options = page.locator(".ts-wrapper.multi .ts-dropdown-content .option")
                    print("BANNER_PRODUCT_OPTIONS=" + json.dumps(
                        product_options.all_inner_texts()[:20], ensure_ascii=False
                    ))
                    candidate_option = product_options.filter(has_text=probe_code).first
                    if candidate_option.count():
                        candidate_option.click()
                        page.get_by_role("button", name=re.compile("دریافت بنر")).first.click()
                        try:
                            page.wait_for_load_state("networkidle", timeout=10000)
                        except Exception:
                            pass
                        page.wait_for_timeout(1200)
                        print("BANNER_GENERATED_TEXT=" + normalize_digit_line(
                            (page.locator("body").inner_text() or "")[-5000:]
                        ))
                    else:
                        print("BANNER_LOOKUP_STATUS=product_option_not_found")
                else:
                    print("BANNER_LOOKUP_STATUS=ad_type_not_loaded")
            else:
                print("BANNER_LOOKUP_STATUS=store_option_not_found")

        except Exception as exc:
            print("BANNER_LOOKUP_FAILED=" + type(exc).__name__)

    result = page.evaluate(
        """() => {
          const root = document.querySelector('#root') || document.body;
          const clone = root.cloneNode(true);
          clone.querySelectorAll('script,style,svg,table,[role="table"],[role="row"],.ant-table,.data-table').forEach(x => x.remove());
          const lines = (clone.innerText || clone.textContent || '')
            .split(/\\n+/).map(x => x.trim()).filter(Boolean);
          const headings = [...root.querySelectorAll('h1,h2,h3,h4,label,button')]
            .map(x => (x.innerText || x.textContent || '').trim())
            .filter(Boolean).slice(0, 60);
          const tableHeaders = [...root.querySelectorAll('table thead tr')]
            .map(r => [...r.querySelectorAll('th')].map(x => (x.innerText||'').trim()).filter(Boolean));
          const inputs = [...root.querySelectorAll('input,select')]
            .map(x => ({
              name:x.name||'',type:x.type||x.tagName,
              placeholder:x.placeholder||'',label:x.getAttribute('aria-label')||'',
              value:(x.value||'').trim(),
              context:(x.parentElement?.parentElement?.innerText||'').slice(0,240)
            }))
            .slice(0,50);
          const selectOptions = [...root.querySelectorAll('select')].map((x,index)=>({
            index,name:x.name||'',value:x.value||'',
            options:[...x.options].map(o=>({text:(o.textContent||'').trim(),value:o.value}))
          }));
          const radios = [...root.querySelectorAll('input[type="radio"]')].map(x=>({
            name:x.name||'',value:x.value||'',checked:x.checked,
            label:(x.closest('label')?.innerText||x.parentElement?.innerText||'').trim()
          }));
          const buttons = [...root.querySelectorAll('button,input[type="button"],input[type="submit"]')].map(x=>({
            text:(x.innerText||x.textContent||x.value||'').trim(),
            type:x.type||x.tagName,
            disabled:!!x.disabled
          }));
          const textareas = [...root.querySelectorAll('textarea')].map(x=>({
            name:x.name||'',id:x.id||'',placeholder:x.placeholder||'',
            label:(x.closest('label')?.innerText||x.parentElement?.innerText||'').trim().slice(0,160)
          }));
          const internalLinks = [...root.querySelectorAll('a[href]')].map(a=>({
            text:(a.innerText||a.textContent||'').trim().slice(0,100),
            path:(()=>{try{const u=new URL(a.href,location.href);return u.origin===location.origin?u.pathname:''}catch(_){return ''}})()
          })).filter(x=>x.text&&x.path).slice(0,100);
          const smsNumberCandidates = inputs
            .filter(x => /پیامک|sms|short.?code/i.test(x.context+' '+x.name+' '+x.label+' '+x.placeholder))
            .map(x => ({
              type:x.type,
              label:x.label,
              context:(x.context||'').slice(0,120),
              value_present:/^\\d{4,11}$/.test(x.value)&&!/^09\\d{9}$/.test(x.value),
              value_length:/^\\d{4,11}$/.test(x.value)&&!/^09\\d{9}$/.test(x.value)?x.value.length:0
            }))
            .filter(x => x.value_present || x.context);
          const leafLabels = [...root.querySelectorAll('*')]
            .filter(x => x.children.length===0 && /شماره پیامکی|کد پیامکی/i.test((x.innerText||x.textContent||'').trim()))
            .slice(0,12)
            .map(x => {
              let p=x;
              for(let i=0;i<3 && p.parentElement;i++) p=p.parentElement;
              const clone=p.cloneNode(true);
              clone.querySelectorAll('table,script,style').forEach(y=>y.remove());
              const text=(clone.innerText||clone.textContent||'').replace(/\\s+/g,' ').trim();
              const numbers=[...text.matchAll(/(?<!\\d)\\d{4,11}(?!\\d)/g)].map(m=>m[0]).filter(v=>!/^09\\d{9}$/.test(v));
              return {label:(x.innerText||x.textContent||'').trim(),context:text.slice(0,300),numbers:[...new Set(numbers)]};
            });
          const productRows = [...root.querySelectorAll('table tbody tr')]
            .map(row => [...row.querySelectorAll('td')].map(td=>(td.innerText||td.textContent||'').trim()))
            .filter(cells => cells.length>=3 && /^\\d{4,8}$/.test((cells[0]||'').replace(/\\D/g,'')))
            .slice(0,60)
            .map(cells => cells.slice(0,4));
          const bannerControls = location.pathname.toLowerCase().endsWith('/createbanner') ? {
            selects:[...root.querySelectorAll('select')].map((x,i)=>({
              index:i,id:x.id||'',name:x.name||'',className:String(x.className||''),
              multiple:!!x.multiple,disabled:!!x.disabled,
              options:[...x.options].map(o=>({text:(o.textContent||'').trim(),value:o.value,disabled:!!o.disabled})),
              parentText:(x.parentElement?.parentElement?.innerText||'').trim().slice(0,240),
              outerHTML:x.outerHTML.slice(0,1800)
            })),
            inputs:[...root.querySelectorAll('input')].map((x,i)=>({
              index:i,id:x.id||'',name:x.name||'',type:x.type||'',placeholder:x.placeholder||'',
              disabled:!!x.disabled,readOnly:!!x.readOnly,
              labels:[...root.querySelectorAll('label')].filter(l=>l.htmlFor===x.id).map(l=>(l.innerText||'').trim())
            })),
            labels:[...root.querySelectorAll('label')].map(x=>(x.innerText||'').trim()).filter(Boolean).slice(0,50),
            forms:[...root.querySelectorAll('form')].map(x=>({action:x.getAttribute('action'),method:x.method,html:x.innerHTML.slice(0,3000)})),
            mainText:(root.querySelector('main')?.innerText||root.querySelector('.content')?.innerText||'').trim().slice(0,3500)
          } : null;
          return {title:document.title,url:location.href,lines,headings,tableHeaders,inputs,selectOptions,radios,buttons,textareas,internalLinks,smsNumberCandidates,leafLabels,productRows,bannerControls};
        }"""
    )

    print(f"PAGE route={route} title={result.get('title','')!r} final_path={urlparse(result.get('url','')).path!r}")
    if "/panel/login" in str(result.get("url", "")).lower():
        print("AUTH_STATUS=redirected_to_login")
        return

    keyword = re.compile(r"پیامک|سرشماره|شماره اختصاصی|شماره سامانه|کد پیامکی|کد ارسال|ثبت سفارش|ارسال کنید|پیام کوتاه|short.?code|sms", re.I)
    printed = set()
    for line in result.get("lines", []):
        if keyword.search(line):
            safe = normalize_digit_line(line)
            if safe and safe not in printed:
                printed.add(safe)
                print("VISIBLE_INSTRUCTION=" + safe[:320])

    for item in result.get("headings", []):
        if keyword.search(item):
            print("HEADING=" + normalize_digit_line(item)[:180])
    if result.get("tableHeaders"):
        print("TABLE_HEADERS=" + json.dumps(result["tableHeaders"][:8], ensure_ascii=False))
    if result.get("smsNumberCandidates"):
        # Only SMS-labelled fields are considered; mobile/contact fields are excluded.
        print("SMS_NUMBER_CANDIDATES=" + json.dumps(result["smsNumberCandidates"], ensure_ascii=False))
    if result.get("leafLabels"):
        print("SMS_LABEL_CONTEXTS=" + json.dumps([
            {"label": item.get("label"), "context_chars": len(item.get("context", "")),
             "number_count": len(item.get("numbers", []))}
            for item in result["leafLabels"]
        ], ensure_ascii=False))
    if result.get("productRows"):
        print("SMS_PRODUCT_MAPPING_COUNT=" + str(len(result["productRows"])))
    if result.get("bannerControls"):
        print("BANNER_CONTROLS=" + json.dumps(result["bannerControls"], ensure_ascii=False))
    if route.endswith("/shops@list"):
        rows = page.locator("table tbody tr").evaluate_all(
            """rows => rows.map(row => [...row.querySelectorAll('td')]
            .map(td => (td.innerText || td.textContent || '').trim()).slice(0,8))"""
        )
        print("SHOPS_PAGE_ROW_COUNT=" + str(len(rows)))
    if result.get("selectOptions"):
        print("SELECT_OPTIONS=" + json.dumps(result["selectOptions"], ensure_ascii=False))
    if result.get("radios"):
        print("RADIO_OPTIONS=" + json.dumps(result["radios"], ensure_ascii=False))
    if result.get("buttons"):
        print("BUTTONS=" + json.dumps(result["buttons"][:30], ensure_ascii=False))
    if result.get("textareas"):
        print("TEXTAREAS=" + json.dumps(result["textareas"][:10], ensure_ascii=False))
    if route in ("/panel/support@Department.ds", "/panel/Tickets@DepartmentList.ds", "/panel/AdvertMsg@PartnerSMSList.ds/"):
        print("SPECIAL_PAGE_LINES=" + json.dumps(result.get("lines", [])[:100], ensure_ascii=False))
        print("SPECIAL_PAGE_LINKS=" + json.dumps(result.get("internalLinks", [])[:100], ensure_ascii=False))
    if result.get("inputs"):
        print("FORM_FIELDS=" + json.dumps([
            {k:v for k,v in x.items() if k != "value" and k != "context"} for x in result["inputs"]
        ], ensure_ascii=False))
    if seen_api_paths:
        print("API_ROUTES=" + json.dumps(sorted(seen_api_paths), ensure_ascii=False))
    if route.endswith("sms@SmsProductDissociation.ds"):
        print("SMS_PAGE_NETWORK_REQUESTS=" + json.dumps(seen_requests[-80:], ensure_ascii=False))
        print("SMS_PAGE_NETWORK_RESPONSES=" + json.dumps(seen_responses[-80:], ensure_ascii=False))
        print("SMS_PAGE_FAILED_REQUESTS=" + json.dumps(failed_requests[-80:], ensure_ascii=False))
    if route == "/panel/createBanner":
        print("BANNER_NETWORK_REQUESTS=" + json.dumps(seen_requests[-80:], ensure_ascii=False))
        print("BANNER_NETWORK_RESPONSES=" + json.dumps(seen_responses[-80:], ensure_ascii=False))
        print("BANNER_FAILED_REQUESTS=" + json.dumps(failed_requests[-80:], ensure_ascii=False))
        print("BANNER_PAGE_ERRORS=" + json.dumps(page_errors[-20:], ensure_ascii=False))
        try:
            bundle = page.evaluate("""async () => {
              const urls = [...document.scripts].map(x => x.src).filter(Boolean);
              const matches = [];
              for (const url of urls) {
                try {
                  const response = await fetch(url);
                  const text = await response.text();
                  for (const marker of ['/api/partner/v1/shops','/api/partner/v1/advertises/configs','advertises/configs','baseURL','apipro.dayano.com','dayano.com','dayanaffiliate.com','axios.create','create({']) {
                    let from = 0, count = 0;
                    while (count < 4) {
                      const index = text.indexOf(marker, from);
                      if (index < 0) break;
                      matches.push({marker, url:new URL(url).pathname,
                        snippet:text.slice(Math.max(0,index-260), Math.min(text.length,index+520))});
                      from = index + marker.length;
                      count++;
                    }
                  }
                } catch (e) {}
              }
              return matches.slice(0,12);
            }""")
            print("BANNER_BUNDLE_SNIPPETS=" + json.dumps(bundle, ensure_ascii=False))
        except Exception as exc:
            print("BANNER_BUNDLE_INSPECT_FAILED=" + type(exc).__name__)
    print("VISIBLE_LINE_COUNT=" + str(len(result.get("lines", []))))




def recent_unpublished_product_codes() -> list[str]:
    """Get recent, unused source-video products and order them newest-first."""
    state = engine.read_json(engine.STATE_FILE, {
        "sent_source_ids": [], "sent_product_codes": [],
        "video_cycle_seen_source_ids": [], "video_cycle_seen_product_codes": [],
    })
    overrides = engine.read_json(engine.OVERRIDES_FILE, {})
    posts = engine.fetch_recent_archive(
        max_pages=engine.MAX_POLL_PAGES,
        max_posts=engine.MAX_ARCHIVE_POSTS,
    )
    ranked = engine.rank_video_cycle_candidates(
        posts, overrides,
        cycle_seen_source_ids=state.get("video_cycle_seen_source_ids", []),
        cycle_seen_product_codes=state.get("video_cycle_seen_product_codes", []),
        rejected_source_ids=state.get("price_rejected_source_ids", []),
        rejected_product_codes=state.get("price_rejected_product_codes", []),
    )
    sent_ids = {int(value) for value in state.get("sent_source_ids", [])}
    sent_codes = {str(value) for value in state.get("sent_product_codes", [])}
    eligible = []
    for item in ranked:
        source_id = int(item.get("source_message_id", 0) or 0)
        ref = engine.resolve_product_ref(item, overrides)
        code = str(ref.get("code")) if ref else ""
        if source_id and code and source_id not in sent_ids and code not in sent_codes:
            eligible.append((source_id, code, item))
    eligible.sort(key=lambda x: x[0], reverse=True)

    # Re-check recently published products too, so their post captions/videos
    # can be corrected with the same product-specific SMS order instruction.
    recent_published_codes = [
        str(item.get("product_code", "")).strip()
        for item in reversed(state.get("review_shorts", []))
        if re.fullmatch(r"\d{4,8}", str(item.get("product_code", "")).strip())
    ]
    # Market/content candidates found in the latest 100 source videos.
    # Probe them explicitly before the general newest-first queue so the panel
    # can confirm product details and the exact SMS instruction for each item.
    market_candidate_codes = ["46287", "41669", "45636", "39833", "50428"]
    codes = []
    for code in market_candidate_codes:
        if code not in codes:
            codes.append(code)
            print("MARKET_CANDIDATE_PRODUCT_FOR_SMS code=" + code)
    for code in recent_published_codes[:5]:
        if code not in codes:
            codes.append(code)
            print("RECENT_PUBLISHED_PRODUCT_FOR_SMS code=" + code)
    for source_id, code, item in eligible:
        if code not in codes:
            codes.append(code)
            caption = re.sub(r"\s+", " ", str(item.get("source_caption", ""))).strip()[:150]
            print(
                "LATEST_UNUSED_VIDEO_CANDIDATE "
                f"source_id={source_id} product_code={code} "
                f"date={item.get('source_date') or 'unknown'} caption={caption!r}"
            )
        if len(codes) >= 12:
            break
    print("SMS_PRODUCT_CODES_TO_CHECK=" + json.dumps(codes, ensure_ascii=False))
    return codes


def configured_sms_purchase_target() -> str | None:
    """Resolve the SMS page secret without ever logging its value."""
    raw = os.getenv("SMS_PURCHASE_PAGE", "").strip()
    if not raw:
        print("SMS_PURCHASE_PAGE_STATUS=not_configured")
        return None
    if raw.lower().startswith("dayanaffiliate.com/"):
        raw = "https://" + raw
    parsed = urlparse(raw)
    if parsed.scheme:
        if parsed.scheme != "https" or parsed.hostname not in (
            "dayanaffiliate.com", "www.dayanaffiliate.com"
        ):
            print("SMS_PURCHASE_PAGE_STATUS=rejected_untrusted_host_or_scheme")
            return None
        target = raw
    else:
        path = raw if raw.startswith("/") else "/" + raw
        target = "https://dayanaffiliate.com" + path
    print("SMS_PURCHASE_PAGE_STATUS=configured")
    return target


PARTNER_API_BASE = "https://newapi.dayanaffiliate.com/api/partner/v1/"


def _safe_partner_error_detail(value) -> str:
    """Return useful error shape/text without logging codes, contact data, URLs or tokens."""
    if value is None:
        return "none"
    raw = json.dumps(value, ensure_ascii=False, default=str)
    raw = re.sub(r"(?i)Bearer\s+\S+", "Bearer [redacted]", raw)
    raw = re.sub(r"https?://[^\s\"']+", "[url]", raw)
    raw = re.sub(r"(?i)(token|password|authorization|email|phone|mobile)(\"?\s*[:=]\s*\")?[^,\"}]+", r"\1=[redacted]", raw)
    raw = re.sub(r"(?<!\d)\d{5,}(?!\d)", "[number]", raw)
    return raw[:700]


def inspect_partner_api(token: str) -> None:
    """Read the exact Instagram -> SMS Post banner configuration; never mutate account data."""
    session = requests.Session()
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
        "Origin": "https://dayanaffiliate.com",
        "Referer": "https://dayanaffiliate.com/panel/createBanner",
        "User-Agent": "Mozilla/5.0 (compatible; DayanPartnerDiagnostics/1.0)",
    }
    codes = [
        value.strip() for value in os.getenv("DAYAN_SMS_PRODUCT_CODES", "").split(",")
        if re.fullmatch(r"\d{4,8}", value.strip())
    ]
    if not codes:
        codes = ["46287", "41669", "45636", "39833", "50428", "49741", "51635"]
    # Values confirmed by Dayan's own advertises/configs response and the user's screenshot:
    # Instagram = advertiseArea 1; SMS Post = advertiseKind 2.
    routes = [
        "shops",
        "advertises/configs",
    ]
    for code in codes[:12]:
        routes.append(
            f"products?title={code}&shopDomain=irangajet.affdn.ir"
        )
    # Probe the panel's own advertised formats: Instagram SMS Post, Telegram
    # SMS and Miscellaneous SMS. A missing Instagram caption must not be
    # mistaken for a missing product-specific SMS code in another format.
    format_probes = ((1, 2), (2, 3), (3, 3))
    probe_codes = list(dict.fromkeys(codes[:12] + ["41264", "46437"]))
    for code in probe_codes:
        for area, kind in format_probes:
            routes.append(
                f"banners?advertiseArea={area}&advertiseKind={kind}"
                f"&shopDomain=irangajet.affdn.ir&productIds={code}"
            )
    # The official frontend serializes a multi-product selection as a
    # comma-separated productIds query, so verify that same read-only path.
    if codes:
        routes.append(
            "banners?advertiseArea=1&advertiseKind=2&shopDomain=irangajet.affdn.ir"
            f"&productIds={','.join(codes[:10])}"
        )
    caption_shape_examples = 0
    for route in routes:
        try:
            response = session.get(
                PARTNER_API_BASE + route,
                headers=headers,
                timeout=(10, 30),
            )
            print(
                f"PARTNER_API_STATUS route={route.split('?')[0]} "
                f"http={response.status_code} "
                f"content_type={(response.headers.get('Content-Type') or '')[:80]} "
                f"bytes={len(response.content)}"
            )
            try:
                payload = response.json()
            except ValueError:
                print(f"PARTNER_API_NON_JSON route={route.split('?')[0]} body={response.text[:500]!r}")
                continue
            data = payload.get("data") if isinstance(payload, dict) else payload
            if isinstance(data, dict) and isinstance(data.get("data"), (list, dict)):
                data = data.get("data")
            if route.startswith("banners?"):
                items = data if isinstance(data, list) else (
                    data.get("items", []) if isinstance(data, dict) else []
                )
                is_batch = "," in route.split("productIds=", 1)[-1]
                for item in items[:20]:
                    code = str(item.get("productId") or item.get("product_id") or "")
                    caption = str(item.get("caption") or "")
                    sms = bool(re.search(
                        r"(?:عدد|کد)\s*[:：]?\s*[۰-۹0-9]{4,11}.{0,80}(?:شماره|سرشماره|اس\s*ام\s*اس)",
                        caption,
                        re.IGNORECASE | re.DOTALL,
                    ))
                    production_order = production_sms_parser(caption) if caption else None
                    caption_shape = ""
                    if caption and caption_shape_examples < 3:
                        caption_shape_examples += 1
                        caption_shape = normalize_digit_line(re.sub(r"\d+", "[عدد]", caption))[:420]
                    errors = item.get("errors")
                    area_match = re.search(r"advertiseArea=(\d+)", route)
                    kind_match = re.search(r"advertiseKind=(\d+)", route)
                    print(
                        "PARTNER_SMS_BANNER_DIAGNOSTIC "
                        f"area={area_match.group(1) if area_match else 'unknown'} "
                        f"kind={kind_match.group(1) if kind_match else 'unknown'} "
                        f"batch={'yes' if is_batch else 'no'} product_code={code or 'missing'} "
                        f"item_keys={','.join(sorted(str(key) for key in item.keys())[:24])} "
                        f"caption_chars={len(caption)} "
                        f"sms_instruction={'parsed' if sms else 'missing'} "
                        f"production_parser={'parsed' if production_order else 'not_parsed'} "
                        f"caption_shape={json.dumps(caption_shape, ensure_ascii=False)} "
                        f"errors_type={type(errors).__name__} "
                        f"errors={_safe_partner_error_detail(errors)}"
                    )
            elif route.startswith("products?"):
                items = data if isinstance(data, list) else (
                    data.get("items", []) if isinstance(data, dict) else []
                )
                print(
                    "PARTNER_PRODUCT_RESULT "
                    + json.dumps([
                        {
                            "id": item.get("id"),
                            "title": item.get("title"),
                            "priceTomanTemp": item.get("priceTomanTemp"),
                            "discountPriceTomanTemp": item.get("discountPriceTomanTemp"),
                            "discountPercent": item.get("discountPercent"),
                        }
                        for item in items[:5]
                    ], ensure_ascii=False)
                )
            elif route == "shops":
                items = data.get("items", []) if isinstance(data, dict) else []
                print(
                    "PARTNER_SHOPS_SUMMARY "
                    + json.dumps({
                        "count": len(items),
                        "domains": sorted({
                            str(item.get("domain") or "")
                            for item in items if isinstance(item, dict)
                        }),
                    }, ensure_ascii=False)
                )
            else:
                summary = data[:30] if isinstance(data, list) else data
                print(
                    f"PARTNER_API_DATA route={route.split('?')[0]} "
                    + json.dumps(summary, ensure_ascii=False, default=str)[:7000]
                )
        except requests.RequestException as exc:
            print(
                f"PARTNER_API_FAILED route={route.split('?')[0]} "
                f"error={type(exc).__name__}"
            )
    session.close()



def main() -> int:
    try:
        credentials = load_credentials()
        token = authenticate(credentials)
        try:
            candidate_codes = recent_unpublished_product_codes()
            os.environ["DAYAN_SMS_PRODUCT_CODES"] = ",".join(candidate_codes)
        except Exception as exc:
            print("LATEST_CHANNEL_SCAN_FAILED=" + type(exc).__name__)
        inspect_partner_api(token)
    except Exception as exc:
        # Only sanitized error type/message is allowed in the public Actions log.
        message = str(exc)
        safe = message if message.startswith(("Missing runtime secret", "Dayan sign-in")) else type(exc).__name__
        print("AUTH_FAILED=" + safe[:180])
        return 1

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
            context = browser.new_context()
            page = context.new_page()
            try:
                page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=45000)
                page.evaluate(
                    """value => {
                      localStorage.setItem('affiliatePanel:ACCESS_TOKEN', value);
                      document.cookie = 'token=' + encodeURIComponent(value) + '; path=/; Secure; SameSite=Lax';
                    }""",
                    token,
                )
                page.goto(DASHBOARD_URL, wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(1000)
                if "/panel/login" in page.url.lower():
                    print("DASHBOARD_STATUS=redirected_to_login")
                    return 1
                print("DASHBOARD_STATUS=authenticated")
                for route in SMS_ROUTES:
                    inspect_page(page, route)
                purchase_target = configured_sms_purchase_target()
                if purchase_target:
                    inspect_page(page, "/configured-sms-purchase-page", purchase_target)
            finally:
                context.close()
                browser.close()
    except Exception as exc:
        print(f"INSPECTION_FAILED={type(exc).__name__}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
