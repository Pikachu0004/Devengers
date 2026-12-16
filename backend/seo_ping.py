"""
IndexNow auto-submission utility for Devengers URLs.
Submits all sitemap URLs to https://api.indexnow.org/indexnow so Bing, Yandex,
DuckDuckGo, and partner crawlers pick up updates immediately.
"""

import json
import os
import urllib.request
import xml.etree.ElementTree as ET

HOST = "www.devengers.org"
INDEXNOW_KEY = "4f8e2c91a7b34e6d8a2f1c5d9e0b3a72"
KEY_LOCATION = f"https://{HOST}/{INDEXNOW_KEY}.txt"


def collect_sitemap_urls() -> list[str]:
    sitemap_path = os.path.abspath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "okay-dev-vanilla", "sitemap.xml")
    )
    tree = ET.parse(sitemap_path)
    root = tree.getroot()
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    return [loc.text.strip() for loc in root.findall("sm:url/sm:loc", ns) if loc.text]


def submit_indexnow() -> dict:
    urls = collect_sitemap_urls()
    payload = {
        "host": HOST,
        "key": INDEXNOW_KEY,
        "keyLocation": KEY_LOCATION,
        "urlList": urls,
    }
    req = urllib.request.Request(
        "https://api.indexnow.org/indexnow",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return {"status": resp.status, "submitted_urls": len(urls)}
    except Exception as exc:
        return {"status": "error", "error": str(exc), "submitted_urls": len(urls)}


if __name__ == "__main__":
    print(json.dumps(submit_indexnow(), indent=2))
