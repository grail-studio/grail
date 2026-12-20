from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from playwright.async_api import async_playwright

logger = logging.getLogger(__name__)

def _format_netscape_cookies(cookies: list[dict[str, Any]]) -> str:
    lines = ["# Netscape HTTP Cookie File\n"]
    for c in cookies:
        domain = c.get("domain", "")
        flag = "TRUE" if domain.startswith(".") else "FALSE"
        path = c.get("path", "/")
        secure = "TRUE" if c.get("secure", False) else "FALSE"
        expires = int(c.get("expires", 0))
        if expires < 0:
            expires = 0
        name = c.get("name", "")
        value = c.get("value", "")
        lines.append(f"{domain}\t{flag}\t{path}\t{secure}\t{expires}\t{name}\t{value}\n")
    return "".join(lines)

async def refresh_youtube_cookies(output_path: Path | str) -> tuple[bool, str]:
    output = Path(output_path)
    try:
        async with async_playwright() as p:
            # Запуск Chromium в headless режиме (без GUI)
            browser = await p.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled", "--no-sandbox"]
            )
            context = await browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
            )
            page = await context.new_page()
            
            await page.goto("https://www.youtube.com", wait_until="networkidle")
            
            cookies = await context.cookies()
            await browser.close()

            output.write_text(_format_netscape_cookies(cookies), encoding="utf-8")
            return True, f"Cookies saved in {output}"
    except Exception as exc:
        logger.error("Error cookies generation: %s", exc)
        return False, str(exc)