from pathlib import Path

PORTAL_URL = "https://result.ccsuniversityweb.in/Result/SearchRoll"
OBSERVED_MARKSHEET_OPTIONS = {
    "B.Sc. (AG) Hons": "NAG",
    "NEP": "NEP",
    "NON-NEP": "NONNEP",
    "BACK": "BACK",
    "PRIVATE": "PVT",
    "PRIVATE BACK": "PVTBACK",
    "B.Ed.": "BED",
}

# The live form currently shows a CAPTCHA image and text box on every fresh
# search page. The app asks a person to enter it for each search and never
# attempts to solve or reuse it.
NAVIGATION_TIMEOUT_MS = 60_000
PORTAL_FORM_TIMEOUT_MS = 60_000
SEARCH_TIMEOUT_MS = 45_000
MIN_SECONDS_BETWEEN_SEARCHES = 1.5
MAX_ATTEMPTS_PER_RUN = 3

DEFAULT_OUTPUT_DIR = Path.cwd() / "CCSU_RESULTS"
DATABASE_FILENAME = "queue.sqlite3"
FINAL_ZIP_FILENAME = "CCSU_ALL_RESULTS.zip"
SUMMARY_FILENAME = "Summary_Report.xlsx"
VALIDATION_ERRORS_FILENAME = "Validation_Errors.xlsx"
LOG_FILENAME = "ccsu_fetcher.log"

