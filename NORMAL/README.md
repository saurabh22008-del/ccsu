# CCSU Bulk Result Fetcher

A local Streamlit app that reads one Excel workbook, validates the full list, and processes eligible records sequentially in one batch. It stores queue state in SQLite, pauses for a person to enter the portal CAPTCHA, and builds a summary workbook and ZIP when all rows are complete.

## Website investigation

Inspected `https://result.ccsuniversityweb.in/Result/SearchRoll` on November 26, 2026. A browser security verification page appeared first and released the portal form after a short wait; no verification was bypassed. The result form uses a text field with id `roll`, a select with id `buttonClicked`, and a custom CAPTCHA image/input with ids `CaptchaImage` and `CaptchaInputText`. Its JavaScript submits the form to the same URL using POST.

The live marksheet dropdown contained these labels and values:

| Dropdown label | Portal value |
| --- | --- |
| B.Sc. (AG) Hons | NAG |
| NEP | NEP |
| NON-NEP | NONNEP |
| BACK | BACK |
| PRIVATE | PVT |
| PRIVATE BACK | PVTBACK |
| B.Ed. | BED |

The portal displayed a CAPTCHA before submission. Its server-side requirement, token expiry, and whether a solved CAPTCHA can be reused were not measured because no student lookup was submitted. To avoid assuming token reuse, the app opens a fresh form for each record and requests manual verification whenever that CAPTCHA field is present. It reuses one browser context for the batch and does not solve or bypass CAPTCHAs.

The result page, official PDF controls, and server result format could not be inspected without a student lookup. At runtime the app requires the requested enrollment number and recognizable result content before it saves a result. It uses a same-site PDF link when one is available, then falls back to Chromium print-to-PDF; it saves a full-page PNG and JSON with page text and tables. If the page cannot be verified or saved, that record remains retryable instead of being marked successful.

## Input workbook

The first worksheet must include these column headers in row 1:

| Enrollment_Number | Marksheet_Type |
| --- | --- |
| 001234567890 | NEP |
| 001234567891 | PRIVATE |

Use the included `templates/ccsu_input_template.xlsx` as a starting point. Enter enrollment numbers as **Text** in Excel to preserve leading zeroes. The application accepts the actual dropdown labels above and common short forms such as `PVT`, `PVTBACK`, and `BED`. It does not infer a portal category from a degree name: `B.A.` or `B.COM` alone is not a dropdown value and will be reported as invalid. Choose the correct portal category (for example `NEP`, `NON-NEP`, `PRIVATE`, or `BACK`) for each student.

All workbook rows are checked before processing. Blank fields, unsupported categories, duplicate enrollment numbers, and unusable enrollment text are listed in `Validation_Errors.xlsx`; the first duplicate occurrence can be processed if otherwise valid, and later occurrences are skipped.

## Install and run

Use Python 3.10 or later. From this project folder in PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m playwright install chromium
streamlit run app.py
```

The app launches a visible Chromium window for the portal and opens its local dashboard in Streamlit.

## Use

1. Upload one `.xlsx` workbook. The app validates it and shows eligible and invalid row counts.
2. Choose an output folder if needed, then click **START / RESUME BATCH** once.
3. When the portal shows a CAPTCHA, enter the displayed characters in the app and click **Submit CAPTCHA and continue**. The same queue continues automatically; no second start is needed for each student.
4. If the app or browser stops, reopen the app and click **START / RESUME BATCH**. Completed records remain saved in SQLite and are not fetched again.
5. When every row is `SUCCESS` or `FAILED`, download `CCSU_ALL_RESULTS.zip` from the dashboard.

## Files and persistence

By default the app writes to `CCSU_RESULTS/` in the project folder:

```text
CCSU_RESULTS/
    queue.sqlite3
    ccsu_fetcher.log
    CCSU_ALL_RESULTS.zip
    batch_<id>/
        Summary_Report.xlsx
        Validation_Errors.xlsx   # when needed
        <enrollment>_row_<n>/
            Result.pdf
            Result.png
            Result_Data.json
```

Statuses are stored per row (`PENDING`, `PROCESSING`, `WAITING_FOR_CAPTCHA`, `SUCCESS`, `FAILED`, or `RETRY_REQUIRED`). A stopped run marks in-flight work retryable. The output ZIP contains verified result folders plus the summary and, when present, the validation error report. The SQLite database and logs remain outside the ZIP.

## Operational notes

- Requests are sequential with a short delay between searches. The app does not parallelize requests or solve CAPTCHA challenges.
- A persistent portal security-verification page, changed form, network failure, or unreadable result pauses/retries the queue. The app does not bypass site controls.
- Downloading student results may involve personal education records. Store the output locally and share it only with authorized recipients.
