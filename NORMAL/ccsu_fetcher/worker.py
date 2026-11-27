from __future__ import annotations

import asyncio
from pathlib import Path
import queue
import threading
import time
from typing import Any

from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError, async_playwright

from .config import (
    MAX_ATTEMPTS_PER_RUN,
    MIN_SECONDS_BETWEEN_SEARCHES,
    NAVIGATION_TIMEOUT_MS,
    PORTAL_FORM_TIMEOUT_MS,
    PORTAL_URL,
)
from .database import QueueDatabase
from .portal import (
    captcha_image,
    detect_captcha,
    detect_result_page,
    enter_enrollment_number,
    inspect_ccsu_website,
    is_captcha_rejection,
    save_result_files,
    select_marksheet_type,
    submit_search,
)
from .reports import batch_directory, create_final_zip, safe_folder_name


class BatchWorker:
    """Single-threaded queue consumer with a manual CAPTCHA handoff."""

    def __init__(self, db: QueueDatabase, batch_id: str):
        self.db = db
        self.batch_id = batch_id
        self.events: queue.Queue[dict[str, Any]] = queue.Queue()
        self._condition = threading.Condition()
        self._captcha_answer: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._current_record_id: int | None = None

    def start(self) -> None:
        if self.is_alive:
            return
        self._stop.clear()
        self.db.reset_interrupted(self.batch_id)
        self._thread = threading.Thread(
            target=self._thread_main,
            name=f"ccsu-batch-{self.batch_id[:8]}",
            daemon=True,
        )
        self._thread.start()

    @property
    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def submit_captcha(self, answer: str) -> None:
        with self._condition:
            self._captcha_answer = answer.strip()
            self._condition.notify_all()

    def stop(self) -> None:
        self._stop.set()
        with self._condition:
            self._condition.notify_all()

    def drain_events(self) -> list[dict[str, Any]]:
        drained: list[dict[str, Any]] = []
        while True:
            try:
                drained.append(self.events.get_nowait())
            except queue.Empty:
                break
        return drained

    def _emit(self, event_type: str, message: str = "", **values: Any) -> None:
        self.events.put({"type": event_type, "message": message, **values})

    def _wait_for_captcha(self) -> str | None:
        with self._condition:
            while self._captcha_answer is None and not self._stop.is_set():
                self._condition.wait(timeout=0.5)
            answer = self._captcha_answer
            self._captcha_answer = None
            return answer

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._run_async())
        except Exception as exc:
            message = f"Batch worker stopped: {type(exc).__name__}: {exc}"
            if self._current_record_id is not None:
                self.db.update_record(
                    self._current_record_id,
                    "RETRY_REQUIRED",
                    error_message=message,
                )
            self._emit("error", message)
        finally:
            self._current_record_id = None

    async def _run_async(self) -> None:
        batch = self.db.get_batch(self.batch_id)
        if not batch:
            raise RuntimeError("Batch not found in the processing database.")
        output_root = Path(batch["output_dir"])
        batch_dir = batch_directory(output_root, self.batch_id)
        batch_dir.mkdir(parents=True, exist_ok=True)

        # A batch containing only invalid/duplicate records still gets a report
        # and ZIP without opening a browser.
        if self.db.next_record(self.batch_id) is None:
            self._finish_if_complete()
            return

        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=False)
            context = await browser.new_context(accept_downloads=True)
            page = await context.new_page()
            page.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)
            page.set_default_timeout(PORTAL_FORM_TIMEOUT_MS)
            try:
                await page.goto(PORTAL_URL, wait_until="domcontentloaded", timeout=NAVIGATION_TIMEOUT_MS)
                try:
                    inspection = await inspect_ccsu_website(page)
                except PlaywrightTimeoutError as exc:
                    body = ""
                    try:
                        body = (await page.locator("body").inner_text(timeout=3_000)).casefold()
                    except Exception:
                        pass
                    if "just a moment" in body or "security verification" in body:
                        message = (
                            "The portal is still showing its security verification page. "
                            "No verification was bypassed; wait for the portal to become available, then resume."
                        )
                    else:
                        message = "The portal form did not load before the timeout; resume after checking the connection."
                    self._emit("portal_blocked", message)
                    return

                self._emit(
                    "status",
                    f"Portal form loaded. CAPTCHA displayed: {'yes' if inspection.captcha_present else 'no'}. "
                    f"{inspection.form_method} {inspection.form_action}",
                )
                last_search_started = 0.0
                while not self._stop.is_set():
                    record = self.db.next_record(self.batch_id)
                    if record is None:
                        break
                    self._current_record_id = int(record["id"])
                    self.db.update_record(
                        self._current_record_id,
                        "PROCESSING",
                        error_message=None,
                    )
                    self._emit(
                        "status",
                        f"Preparing row {record['excel_row']}: {record['enrollment_number']} ({record['marksheet_type']}).",
                        record_id=self._current_record_id,
                    )

                    try:
                        if not record["option_value"]:
                            self.db.update_record(
                                self._current_record_id,
                                "FAILED",
                                error_message="No valid marksheet option was assigned during workbook validation.",
                            )
                            self._current_record_id = None
                            continue

                        await page.goto(PORTAL_URL, wait_until="domcontentloaded", timeout=NAVIGATION_TIMEOUT_MS)
                        current = await inspect_ccsu_website(page)
                        if record["option_value"] not in current.options.values():
                            self.db.update_record(
                                self._current_record_id,
                                "FAILED",
                                error_message=(
                                    "Marksheet dropdown changed on the live portal. "
                                    "Review the current dropdown options and update the workbook."
                                ),
                            )
                            self._emit("error", "Live marksheet dropdown no longer matches the workbook.")
                            self._current_record_id = None
                            continue

                        await enter_enrollment_number(page, record["enrollment_number"])
                        await select_marksheet_type(page, record["option_value"])
                        submission_count = 0
                        completed = False

                        while submission_count < MAX_ATTEMPTS_PER_RUN and not self._stop.is_set():
                            requires_captcha = await detect_captcha(page)
                            captcha_text = None
                            if requires_captcha:
                                image_data = await captcha_image(page)
                                self.db.update_record(
                                    self._current_record_id,
                                    "WAITING_FOR_CAPTCHA",
                                    error_message=None,
                                )
                                self._emit(
                                    "captcha",
                                    "Enter the characters visible in this portal CAPTCHA. The queue will continue after submission.",
                                    image=image_data,
                                    record_id=self._current_record_id,
                                    enrollment_number=record["enrollment_number"],
                                    attempt=submission_count + 1,
                                )
                                captcha_text = self._wait_for_captcha()
                                if self._stop.is_set() or captcha_text is None:
                                    self.db.update_record(
                                        self._current_record_id,
                                        "RETRY_REQUIRED",
                                        error_message="Paused while waiting for manual CAPTCHA verification.",
                                    )
                                    break
                                if not captcha_text:
                                    self._emit("status", "CAPTCHA entry was empty; please enter it to continue.")
                                    continue

                            delay = MIN_SECONDS_BETWEEN_SEARCHES - (time.monotonic() - last_search_started)
                            if delay > 0:
                                await asyncio.sleep(delay)
                            last_search_started = time.monotonic()
                            submission_count += 1
                            self.db.update_record(
                                self._current_record_id,
                                "PROCESSING",
                                error_message=None,
                                increment_attempt=True,
                            )
                            await submit_search(page, captcha_text)

                            if await is_captcha_rejection(page):
                                self._emit(
                                    "status",
                                    "The portal rejected that CAPTCHA. A new image will be shown for this same record.",
                                )
                                if await page.locator("#roll").count() == 0:
                                    await page.goto(
                                        PORTAL_URL,
                                        wait_until="domcontentloaded",
                                        timeout=NAVIGATION_TIMEOUT_MS,
                                    )
                                    await inspect_ccsu_website(page)
                                await enter_enrollment_number(page, record["enrollment_number"])
                                await select_marksheet_type(page, record["option_value"])
                                continue

                            evidence = await detect_result_page(page, record["enrollment_number"])
                            if evidence.verified:
                                folder_name = (
                                    f"{safe_folder_name(record['enrollment_number'])}_row_{int(record['excel_row']):05d}"
                                )
                                result_folder = batch_dir / folder_name
                                await save_result_files(
                                    context,
                                    page,
                                    result_folder,
                                    record["enrollment_number"],
                                    record["marksheet_type"],
                                    evidence,
                                )
                                relative_dir = result_folder.relative_to(output_root)
                                self.db.update_record(
                                    self._current_record_id,
                                    "SUCCESS",
                                    error_message=None,
                                    result_dir=str(relative_dir),
                                )
                                self._emit(
                                    "record_complete",
                                    f"Saved verified result for {record['enrollment_number']}.",
                                    record_id=self._current_record_id,
                                )
                                completed = True
                                break

                            if "reported that no result was found" in evidence.reason:
                                self.db.update_record(
                                    self._current_record_id,
                                    "FAILED",
                                    error_message=evidence.reason,
                                )
                                self._emit("record_failed", f"{record['enrollment_number']}: {evidence.reason}")
                                completed = True
                                break

                            self.db.update_record(
                                self._current_record_id,
                                "RETRY_REQUIRED",
                                error_message=(
                                    evidence.reason
                                    + " The page was not saved as a result because its identity could not be verified."
                                ),
                            )
                            self._emit(
                                "record_retry",
                                f"{record['enrollment_number']}: {evidence.reason} Resume after reviewing the portal response.",
                            )
                            completed = True
                            break

                        if self._stop.is_set() and not completed:
                            self.db.update_record(
                                self._current_record_id,
                                "RETRY_REQUIRED",
                                error_message="Stopped before this record was completed.",
                            )
                            break
                        if not completed and submission_count >= MAX_ATTEMPTS_PER_RUN:
                            self.db.update_record(
                                self._current_record_id,
                                "RETRY_REQUIRED",
                                error_message="CAPTCHA was not accepted after three attempts. Resume to retry this record.",
                            )
                            self._emit("record_retry", "CAPTCHA retry limit reached; the record is saved for resume.")
                            break
                        self._current_record_id = None
                    except (PlaywrightTimeoutError, PlaywrightError, OSError) as exc:
                        self.db.update_record(
                            self._current_record_id,
                            "RETRY_REQUIRED",
                            error_message=f"Temporary browser, network, or file error: {exc}",
                        )
                        self._emit(
                            "network_pause",
                            f"The queue paused at {record['enrollment_number']}: {exc}. Resume when the portal or connection is ready.",
                        )
                        break
                    except Exception as exc:
                        self.db.update_record(
                            self._current_record_id,
                            "RETRY_REQUIRED",
                            error_message=f"Unexpected portal/layout or save error: {type(exc).__name__}: {exc}",
                        )
                        self._emit(
                            "record_retry",
                            f"{record['enrollment_number']} could not be safely saved and is queued for retry: {exc}",
                        )
                        self._current_record_id = None

                if self._stop.is_set() and self._current_record_id is None:
                    self._emit("stopped", "Queue stopped. Completed results remain saved; use Start / Resume to continue.")
                self._finish_if_complete()
            finally:
                await context.close()
                await browser.close()

    def _finish_if_complete(self) -> None:
        counts = self.db.status_counts(self.batch_id)
        if any(counts.get(status, 0) for status in ("PENDING", "PROCESSING", "WAITING_FOR_CAPTCHA", "RETRY_REQUIRED")):
            return
        try:
            zip_path = create_final_zip(self.db, self.batch_id)
        except Exception as exc:
            self._emit("error", f"Could not build the final ZIP: {exc}")
            return
        self._emit(
            "complete",
            f"Batch complete. Final ZIP written to {zip_path}.",
            zip_path=str(zip_path),
        )

