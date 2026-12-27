"""The only browser endpoint used by server-side scraping."""
import os
from contextlib import asynccontextmanager


class BloodBrowserError(RuntimeError):
    pass


async def connect_blood(pw):
    endpoint = os.getenv("BLOOD_BROWSER_URL", "").strip()
    if not endpoint:
        raise BloodBrowserError("BLOOD_BROWSER_URL is required for browser loads")
    try:
        token = os.getenv("BLOOD_BROWSER_TOKEN")
        headers = {"Authorization": f"Bearer {token}"} if token else None
        return await pw.chromium.connect_over_cdp(endpoint, headers=headers, timeout=5000)
    except Exception as exc:
        raise BloodBrowserError("Blood Browser CDP connection failed. Check the blood-browser service.") from exc


@asynccontextmanager
async def blood_context(*, blood=True, **options):
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await connect_blood(pw) if blood else await pw.chromium.launch(headless=True)
        try:
            context = await browser.new_context(**options)
            try:
                yield context
            finally:
                await context.close()
        finally:
            await browser.close()
