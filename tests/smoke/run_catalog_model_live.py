"""Opt-in live model and public catalog test with an independent HTTP check."""

import argparse
import asyncio
import logging
import os
import re
import socket
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
HOME = "https://books.toscrape.com/"


def expected(category, second_page):
    def page(url):
        assert urlsplit(url).netloc == urlsplit(HOME).netloc
        response = client.get(url)
        response.raise_for_status()
        return BeautifulSoup(response.content, "html.parser")

    with httpx.Client(timeout=15) as client:
        link = next(
            a
            for a in page(HOME).select(".side_categories a")
            if a.get_text(strip=True) == category
        )
        listing = urljoin(HOME, link["href"])
        if second_page:
            listing = urljoin(listing, page(listing).select_one(".next a")["href"])
        product = urljoin(
            listing,
            page(listing).select("article h3 a")[2 if second_page else 0]["href"],
        )
        html = page(product)
        fields = {
            row.th.get_text(strip=True): row.td.get_text(strip=True)
            for row in html.select("table tr")
        }
        return (
            product,
            fields["UPC"],
            re.search(r"(\d+) available", fields["Availability"])[1],
        )


async def run(root, category, second_page):
    os.environ.update(XOD_DATA_DIR=str(root), XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off")
    logging.disable(logging.CRITICAL)
    from app.config import settings
    from app.services import browser_sandbox as bs
    from app.services import storage
    from app.services.llm import llm_service, parse_llm_json

    storage.init_db()
    settings.llm_provider = "fireworks"
    settings.llm_model = "accounts/fireworks/models/minimax-m3p1-flash"
    settings.llm_base_url = ""
    settings.fixed_inference = True
    info = llm_service.get_endpoint_info()
    assert info["base_url"].startswith("https://api.fireworks.ai/") and info[
        "api_key"
    ] not in ("missing", "local", "")
    product, upc, quantity = await asyncio.to_thread(expected, category, second_page)
    target = "third book on the second page" if second_page else "first book"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    sb = bs.BrowserSandboxService(
        port=port, data_dir=str(root / "chrome"), fresh_profile=True
    )
    sb.headless = True
    complete = llm_service.chat_completion
    calls = []

    async def counted(*args, **kwargs):
        if sb.current_url == product:
            prompt = str(kwargs.get("messages") or args)
            print(
                "on product",
                "position",
                "Navigation evidence:" in prompt,
                "page and rank",
                "page number matched" in prompt,
                "UPC visible",
                upc in prompt,
                "stock visible",
                quantity + " available" in prompt,
                flush=True,
            )
        reply = await complete(*args, **kwargs)
        calls.append((reply.get("_provider"), reply.get("_model")))
        try:
            plan = parse_llm_json(reply.get("content") or "", salvage=False)
            print(
                "step",
                len(calls),
                plan.get("action"),
                plan.get("index"),
                urlsplit(sb.current_url).path,
                flush=True,
            )
        except (AttributeError, TypeError, ValueError):
            print("unparsed", len(calls), flush=True)
        return reply

    start = time.monotonic()
    try:
        with patch.object(llm_service, "chat_completion", counted):
            record = await asyncio.wait_for(
                sb.run_browser_mission(
                    f"Open the {target} in the {category} category. What's its UPC and how many copies are in stock? Leave that book open. Stay on this site and don't add anything to the basket.",
                    start_url=HOME,
                    max_steps=9,
                    allow_submit=False,
                ),
                timeout=180,
            )
        answer = record.get("final_answer") or ""
        location = (await sb.evaluate_js("location.href"))["result"]
        print(
            "result",
            category,
            record["status"],
            len(calls),
            round(time.monotonic() - start, 1),
            "seconds",
            flush=True,
        )
        print(
            "verified",
            location == product,
            upc in answer,
            bool(re.search(r"\b" + quantity + r"\b", answer)),
            flush=True,
        )
        assert calls and all(
            pair == (settings.llm_provider, settings.llm_model) for pair in calls
        )
        assert (
            record["status"] == "completed"
            and location == product
            and upc in answer
            and re.search(r"\b" + quantity + r"\b", answer)
        )
        print("PASS", category, flush=True)
    finally:
        await asyncio.to_thread(sb.close)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--category", required=True)
    parser.add_argument("--second-page", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(
        prefix="xod-books-", ignore_cleanup_errors=True
    ) as tmp:
        asyncio.run(run(Path(tmp), args.category, args.second_page))
