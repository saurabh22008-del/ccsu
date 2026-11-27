from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

from PIL import Image
from playwright.async_api import BrowserContext, Page, TimeoutError as PlaywrightTimeoutError

from .config import PORTAL_URL, SEARCH_TIMEOUT_MS


@dataclass(frozen=True)
class PortalInspection:
    form_present: bool
    captcha_present: bool
    options: dict[str, str]
    form_action: str
    form_method: str


@dataclass(frozen=True)
class ResultEvidence:
    verified: bool
    page_text: str
    table_text: list[str]
    reason: str


async def inspect_ccsu_website(page: Page) -> PortalInspection:
    """Read the current portal form without submitting it."""
    await page.locator("#roll").wait_for(state="visible", timeout=60_000)
    form_present = await page.locator("#form1").count() == 1
    captcha_present = (
        await page.locator("#CaptchaImage").is_visible()
        and await page.locator("#CaptchaInputText").is_visible()
    )
    option_rows = await page.locator("#buttonClicked option").evaluate_all(
        "els => els.map(e => ({label: e.textContent.trim(), value: e.value}))"
    )
    options = {item["label"]: item["value"] for item in option_rows if item["value"] and item["value"] != "-1"}
    form_action = await page.locator("#form1").get_attribute("action") or PORTAL_URL
    form_method = (await page.locator("#form1").get_attribute("method") or "get").upper()
    return PortalInspection(form_present, captcha_present, options, form_action, form_method)


async def detect_captcha(page: Page) -> bool:
    return (
        await page.locator("#CaptchaImage").count() > 0
        and await page.locator("#CaptchaImage").is_visible()
        and await page.locator("#CaptchaInputText").count() > 0
        and await page.locator("#CaptchaInputText").is_visible()
    )


async def captcha_image(page: Page) -> bytes:
    image = page.locator("#CaptchaImage")
    await image.wait_for(state="visible", timeout=15_000)
    return await image.screenshot(type="png", timeout=15_000)


async def enter_enrollment_number(page: Page, enrollment_number: str) -> None:
    await page.locator("#roll").fill(enrollment_number)


async def select_marksheet_type(page: Page, option_value: str) -> None:
    await page.locator("#buttonClicked").select_option(option_value)


async def submit_search(page: Page, captcha_text: str | None) -> None:
    if captcha_text is not None:
        await page.locator("#CaptchaInputText").fill(captcha_text.strip())
    search = page.locator('button[onclick="SearchSelected()"]')
    await search.wait_for(state="visible", timeout=10_000)
    try:
        await search.click(timeout=SEARCH_TIMEOUT_MS)
        await page.wait_for_load_state("domcontentloaded", timeout=SEARCH_TIMEOUT_MS)
    except PlaywrightTimeoutError:
        # Some server validation responses do not trigger a full document load.
        # The caller inspects the current page and decides whether to retry.
        pass


async def is_captcha_rejection(page: Page) -> bool:
    try:
        text = (await page.locator("body").inner_text(timeout=5_000)).casefold()
    except PlaywrightTimeoutError:
        return False
    patterns = (
        "invalid captcha",
        "incorrect captcha",
        "wrong captcha",
        "captcha does not match",
        "captcha not match",
        "please enter valid captcha",
        "please enter correct captcha",
        "please enter captcha",
        "captcha expired",
        "captcha verification failed",
        "invalid verification code",
    )
    return any(pattern in text for pattern in patterns)


async def detect_result_page(page: Page, expected_enrollment: str) -> ResultEvidence:
    """Require the requested enrollment to appear in result content outside notices."""
    try:
        body = await page.locator("body").inner_text(timeout=10_000)
    except PlaywrightTimeoutError:
        return ResultEvidence(False, "", [], "The portal page did not become readable.")

    notice = page.locator("#notification")
    notice_text = await notice.inner_text(timeout=2_000) if await notice.count() else ""
    result_text = body.replace(notice_text, " ") if notice_text else body
    table_text: list[str] = []
    tables = page.locator("table")
    for table in await tables.all():
        if await table.get_attribute("id") == "notification":
            continue
        text = (await table.inner_text(timeout=2_000)).strip()
        if text:
            table_text.append(text)

    normalized = " ".join(result_text.split())
    requested = expected_enrollment.strip()
    has_requested_roll = requested.casefold() in normalized.casefold()
    lower_text = normalized.casefold()
    has_result_content = bool(table_text) or any(
        term in lower_text
        for term in ("marks", "subject", "result", "student name", "roll no", "division", "grand total")
    )

    not_found_phrases = (
        "result not found",
        "record not found",
        "no record found",
        "invalid roll number",
        "no result available",
    )
    if any(phrase in lower_text for phrase in not_found_phrases):
        return ResultEvidence(False, result_text, table_text, "The portal reported that no result was found.")
    if has_requested_roll and has_result_content:
        return ResultEvidence(True, result_text, table_text, "The requested enrollment appears in result content.")
    if not has_requested_roll:
        reason = "The response did not identify the requested enrollment number."
    else:
        reason = "The response contained the enrollment number but no recognizable result content."
    return ResultEvidence(False, result_text, table_text, reason)


def _verify_png_with_pillow(path: Path) -> None:
    with Image.open(path) as image:
        image.verify()


async def _download_official_pdf(context: BrowserContext, page: Page, destination: Path) -> bool:
    links = page.locator("a[href]")
    for link in await links.all():
        href = await link.get_attribute("href")
        if not href:
            continue
        full_url = urljoin(page.url, href)
        parsed = urlparse(full_url)
        if parsed.netloc.casefold() != urlparse(page.url).netloc.casefold():
            continue
        try:
            label = (await link.inner_text(timeout=1_000)).casefold()
        except Exception:
            label = ""
        download_name = await link.get_attribute("download")
        looks_official = parsed.path.casefold().endswith(".pdf") or download_name is not None or any(
            term in label for term in ("download", "pdf", "marksheet", "print")
        )
        if not looks_official:
            continue
        try:
            response = await context.request.get(full_url, timeout=20_000)
        except Exception:
            continue
        content_type = response.headers.get("content-type", "").casefold()
        if response.ok and ("application/pdf" in content_type or parsed.path.casefold().endswith(".pdf")):
            data = await response.body()
            if data.startswith(b"%PDF-"):
                destination.write_bytes(data)
                return True
    return False


async def save_result_files(
    context: BrowserContext,
    page: Page,
    folder: Path,
    enrollment_number: str,
    marksheet_type: str,
    evidence: ResultEvidence,
) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    pdf_path = folder / "Result.pdf"
    image_path = folder / "Result.png"
    json_path = folder / "Result_Data.json"

    got_official_pdf = await _download_official_pdf(context, page, pdf_path)
    if not got_official_pdf:
        await page.pdf(path=str(pdf_path), format="A4", print_background=True, prefer_css_page_size=True)
    if not pdf_path.is_file() or pdf_path.stat().st_size < 5 or not pdf_path.read_bytes().startswith(b"%PDF-"):
        raise RuntimeError("PDF generation did not produce a valid PDF file.")

    await page.screenshot(path=str(image_path), full_page=True, type="png", timeout=30_000)
    _verify_png_with_pillow(image_path)
    if not image_path.is_file() or image_path.stat().st_size == 0:
        raise RuntimeError("Image capture did not produce a PNG file.")

    import json

    payload = {
        "enrollment_number": enrollment_number,
        "marksheet_type": marksheet_type,
        "captured_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_url": page.url,
        "page_title": await page.title(),
        "verification": evidence.reason,
        "page_text": evidence.page_text,
        "tables": evidence.table_text,
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

