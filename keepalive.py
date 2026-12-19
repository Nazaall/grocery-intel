"""Open the hosted dashboard so Streamlit Community Cloud doesn't put it to sleep.
Run by .github/workflows/keepalive.yml every few hours. If the app is already asleep,
press the 'get this app back up' button."""
import sys

from playwright.sync_api import sync_playwright

URL = sys.argv[1] if len(sys.argv) > 1 else "https://grocery-intel.streamlit.app/"

with sync_playwright() as p:
    page = p.chromium.launch().new_page()
    page.goto(URL, wait_until="domcontentloaded", timeout=60_000)
    page.wait_for_timeout(8_000)
    if "/-/login" in page.url:
        sys.exit("The app asks for a Streamlit login: set it to public in Streamlit's sharing settings.")
    wake = page.get_by_role("button", name="get this app back up")
    if wake.count():
        print("app was asleep, waking it")
        wake.first.click()
        page.wait_for_timeout(90_000)  # give it time to boot
    else:
        print("app is awake")
        page.wait_for_timeout(20_000)  # stay connected briefly so the visit counts
    print("final url:", page.url)
