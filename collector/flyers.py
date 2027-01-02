"""Offers magazines (flyers) from the stores' own websites.

Writes flyers.json, which the app's "مجلات العروض" section reads. We only list what each store
publishes on its public offers pages and link to the store's own files (PDF or page images):
nothing is copied or re-hosted. Same rules as the price collector: robots.txt, one request at a
time, our own User-Agent, and a store that refuses us is skipped.

Stores (checked 2026-12-08; pharmacies and groceries only):
- Othaim: /ar/offers/weekly-promotions and /corner-promotions link one PDF each.
- Danube: the Arabic home page lists every region's brochure (PDF + cover image).
- Farm: /ar/Offers_Categories -> /ar/Offers_Regions/<n> pages, each with PDFs + cover images.
- Nahdi: /ar-sa/clp/promo-flyer links magazine pages made of tall page images.

A store that fails this time keeps its magazines from the previous file, so one bad night does
not empty the section.

Usage:
  python collector/flyers.py --out flyers.json [--previous old/flyers.json]
"""
from __future__ import annotations

import argparse
import hashlib
import html as htmllib
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from collect import USER_AGENT, Fetcher  # noqa: E402


def text(s: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def flyer(store: str, title: str, url: str, *, kind: str = "pdf", pages: list[str] | None = None,
          cover: str | None = None, link: str | None = None, date: str | None = None,
          region: str | None = None) -> dict:
    out = {
        "id": store + ":" + hashlib.sha1(url.encode()).hexdigest()[:10],
        "store": store, "title": title, "kind": kind, "url": url,
    }
    if pages:
        out["pages"] = pages
    if cover:
        out["cover"] = cover
    if link:
        out["link"] = link
    if region:
        out["region"] = region
    if date:
        out["date"] = date
    return out


def last_modified(f: Fetcher, url: str) -> str | None:
    """Day the store last changed this file (HTTP Last-Modified), YYYY-MM-DD."""
    if not f.allowed(url):
        return None
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=30) as r:
            lm = r.headers.get("Last-Modified")
        return parsedate_to_datetime(lm).date().isoformat() if lm else None
    except Exception:
        return None


# --- Othaim -------------------------------------------------------------------------------------

def othaim(f: Fetcher) -> list[dict]:
    base = "https://www.othaimmarkets.com"
    out = []
    for path, title in (("/ar/offers/weekly-promotions", "العروض الأسبوعية"),
                        ("/ar/offers/corner-promotions", "عروض الأركان")):
        page = f.get(base + path)
        if not page:
            continue
        for href in dict.fromkeys(re.findall(r'href="(/api/pdfOffers/[^"]+\.pdf)"', page)):
            url = base + href
            out.append(flyer("othaim", title, url, link=base + path, date=last_modified(f, url)))
    return out


# --- Danube -------------------------------------------------------------------------------------

def danube(f: Fetcher) -> list[dict]:
    base = "https://www.danube.sa"
    page = f.get(base + "/ar")
    if not page:
        return []
    out = []
    for block in re.findall(r'<a href="/brochures/\d+">(.*?)</a>', page, re.S):
        pdf = re.search(r'data-pdf="([^"]+)"', block)
        img = re.search(r'\ssrc="([^"]+)"', block)
        title = re.search(r'brochure-overlay">(.*?)</div>', block, re.S)
        if not pdf:
            continue
        name = text(title.group(1)) if title else "عروض الدانوب"
        if "البحرين" in name:  # Danube Bahrain, not Saudi
            continue
        url = htmllib.unescape(pdf.group(1))
        stamp = re.search(r"\?(\d{9,11})$", url)  # upload time the site appends to the file
        date = datetime.fromtimestamp(int(stamp.group(1)), timezone.utc).date().isoformat() if stamp else None
        out.append(flyer("danube", name, url, cover=htmllib.unescape(img.group(1)) if img else None,
                         link=base + "/ar", date=date or last_modified(f, url)))
    # The page lists some brochures twice (slider + grid).
    return list({x["url"].split("?")[0]: x for x in out}.values())


# --- Farm ---------------------------------------------------------------------------------------

FARM_SECTIONS = {"1": "عروض الاثنين", "2": "العروض الأسبوعية", "4": "أفضل العروض", "5": "عروض الأونلاين"}


def farm(f: Fetcher) -> list[dict]:
    base = "https://www.farm.com.sa"
    cats = f.get(base + "/ar/Offers_Categories") or ""
    ids = list(dict.fromkeys(re.findall(r'Offers_Regions/(\d+)', cats))) or list(FARM_SECTIONS)
    out = []
    for n in ids:
        page_url = f"{base}/ar/Offers_Regions/{n}"
        page = f.get(page_url)
        if not page:
            continue
        section = FARM_SECTIONS.get(n, "عروض المزرعة")
        for block in page.split('class="of-box"')[1:]:
            pdf = re.search(r'href="([^"]+\.pdf)"', block, re.I)
            if not pdf:
                continue
            img = re.search(r'<img[^>]+src="([^"]+)"', block)
            label = re.search(r'Label_Title">(.*?)</span>', block, re.S)
            url = urllib.parse.urljoin(page_url, pdf.group(1))
            region = text(label.group(1)) if label else None
            out.append(flyer("farm", section, url, region=region or None, link=page_url,
                             cover=urllib.parse.urljoin(page_url, img.group(1)) if img else None,
                             date=last_modified(f, url)))
    return out


# --- Nahdi --------------------------------------------------------------------------------------

DAM = r'https://dam\.nahdionline\.com/asset/[^"\'\s,)\\]+?\.(?:jpe?g|png|webp)'


def nahdi(f: Fetcher) -> list[dict]:
    base = "https://www.nahdionline.com"
    index_url = base + "/ar-sa/clp/promo-flyer"
    index = f.get(index_url)
    if not index:
        return []
    shared = set(re.findall(DAM, index))  # header/footer pictures and the covers themselves
    out = []
    seen = set()
    for m in re.finditer(r'href="(/ar-sa/clp/[a-z0-9-]+-flyer)"', index):
        path = m.group(1)
        if path.endswith("/promo-flyer") or path in seen:
            continue
        seen.add(path)
        cover = re.search(DAM, index[m.end(): m.end() + 2500])
        page = f.get(base + path)
        if not page:
            continue
        pages = [u for u in dict.fromkeys(re.findall(DAM, page)) if u not in shared]
        pages = [u for u in pages if not re.search(r"/(?:Cards|ios|Android|Tabby)\.", u)]
        if not pages:
            continue
        title = re.search(r"<title>(.*?)</title>", page, re.S)
        out.append(flyer("nahdi", text(title.group(1)).split("|")[0].strip() if title else "مجلة النهدي",
                         base + path, kind="images", pages=pages, link=base + path,
                         cover=cover.group(0) if cover else pages[0], date=last_modified(f, pages[0])))
    return out


SOURCES = {
    "othaim": ("https://www.othaimmarkets.com", othaim),
    "danube": ("https://www.danube.sa", danube),
    "farm": ("https://www.farm.com.sa", farm),
    "nahdi": ("https://www.nahdionline.com", nahdi),
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="flyers.json")
    ap.add_argument("--previous", help="last published flyers.json (kept for stores that fail now)")
    ap.add_argument("--only", help="comma-separated store ids")
    args = ap.parse_args()

    old = {}
    if args.previous and os.path.exists(args.previous):
        try:
            with open(args.previous, encoding="utf-8") as fh:
                for x in json.load(fh).get("flyers", []):
                    old.setdefault(x["store"], []).append(x)
        except Exception as e:
            print(f"previous file unreadable: {e}", file=sys.stderr)

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    flyers, report = [], {}
    for store, (base, read) in SOURCES.items():
        if args.only and store not in args.only.split(","):
            continue
        try:
            found = read(Fetcher(base, 1.0))
        except Exception as e:
            print(f"[{store}] failed: {e}", file=sys.stderr)
            found = []
        if found:
            for x in found:
                x["seen"] = now
            report[store] = len(found)
        else:
            found = old.get(store, [])
            report[store] = f"0 now, kept {len(found)} from before"
        flyers.extend(found)

    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump({"version": 1, "updatedAt": now, "flyers": flyers}, fh, ensure_ascii=False, indent=1)
    print(json.dumps(report, ensure_ascii=False))
    for x in flyers:
        print(f"  {x['store']:7} {x.get('date') or '?':10} {x['title']} {x.get('region') or ''} -> {x['url']}")


if __name__ == "__main__":
    main()
