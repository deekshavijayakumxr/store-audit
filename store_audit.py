#!/usr/bin/env python3
"""
store_audit.py - quick storefront audit for cold-email outreach.

What it does, in order:
  1. Reads store URLs from data/stores.csv
  2. For each store, fetches the homepage and one product page
  3. Checks four things: missing product description, no reviews,
     no contact email, slow load
  4. Scores the store (1 point per problem)
  5. Writes a plain 3-line cold email opener based on that store's problems
  6. Saves everything to data/results.csv (highest score first)

Usage:
  python store_audit.py
  python store_audit.py --input my_stores.csv --output out.csv --slow 4
"""

import argparse
import csv
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

# -----------------------------------------------------------------------------
# Folder layout:  store project/
#                   data/stores.csv   <- input (results.csv is saved here too)
#                   store_audit.py
# Paths are built from this file's location, so the script works no matter
# which folder you run it from.
# -----------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"

# -----------------------------------------------------------------------------
# Settings you may want to tweak
# -----------------------------------------------------------------------------
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; StoreAuditBot/1.0)"}
TIMEOUT = 15          # give up on a page after this many seconds
SLOW_SECONDS = 3.0    # a page slower than this counts as a "slow load"
MIN_DESC_WORDS = 20   # fewer words than this = missing / very thin description
PAUSE = 1.0           # polite pause between two requests to the same site

# CSS selectors where Shopify / WooCommerce / common themes put the description.
DESCRIPTION_SELECTORS = [
    '[itemprop="description"]',
    ".product__description",
    ".product-description",
    ".product-single__description",
    ".product__info-description",
    "#product-description",
    "#tab-description",
    ".woocommerce-product-details__short-description",
]

# Text that shows up in the HTML when a review widget or rating markup is present.
REVIEW_SIGNALS = [
    "judge.me", "jdgm", "yotpo", "loox", "stamped.io", "okendo", "reviews.io",
    "trustpilot", "junip", "feefo", "spr-badge", "aggregaterating",
    "ratingvalue", "star-rating", "woocommerce-reviews", "customer reviews",
    "customer-reviews", "product-reviews", "write a review",
]

# A rough email pattern, plus filters for things that look like emails but aren't
# (e.g. "logo@2x.png") or belong to platforms rather than the store.
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
IMAGE_ENDINGS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
IGNORED_EMAIL_DOMAINS = ("sentry.io", "wixpress.com", "example.com", "shopify.com")

COLUMNS = [
    "url", "brand", "score", "problems",
    "missing_description", "no_reviews", "no_contact_email", "slow_load",
    "product_page", "product_title", "description_words",
    "homepage_load_s", "product_load_s", "contact_email",
    "email_opener", "notes",
]


# -----------------------------------------------------------------------------
# Step 1: read the list of URLs
# -----------------------------------------------------------------------------
def read_urls(path):
    """Read URLs from the first column. Header row, blank lines and lines
    starting with # are skipped. A missing https:// is added."""
    urls = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.reader(f):
            if not row:
                continue
            cell = row[0].strip()
            if not cell or cell.startswith("#") or cell.lower() == "url":
                continue
            if not cell.startswith(("http://", "https://")):
                cell = "https://" + cell
            urls.append(cell)
    return urls


# -----------------------------------------------------------------------------
# Step 2: fetch a page (and time it)
# -----------------------------------------------------------------------------
def fetch(url):
    """Download a page. Returns (html, seconds, final_url, error).
    On failure, html/seconds/final_url are None and error explains why.
    The timer covers the full HTML download, not images/scripts/rendering."""
    start = time.perf_counter()
    try:
        resp = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        seconds = round(time.perf_counter() - start, 2)
        resp.raise_for_status()  # turns 403/404/500 into an error
        return resp.text, seconds, resp.url, None
    except requests.RequestException as e:
        return None, None, None, f"{type(e).__name__}: {str(e)[:80]}"


def confirm_load_time(url, first_secs, slow_seconds, retries=2):
    """One slow reading can just be a network blip. If a page looks slow,
    re-time it up to `retries` more times and keep the FASTEST result, so only
    pages that are slow every time get flagged."""
    best = first_secs
    for _ in range(retries):
        if best <= slow_seconds:
            break  # fast enough, nothing to confirm
        time.sleep(PAUSE)
        _, secs, _, error = fetch(url)
        if not error and secs < best:
            best = secs
    return best


# -----------------------------------------------------------------------------
# Step 3: pick one product page from the homepage links
# -----------------------------------------------------------------------------
def same_site(a, b):
    host = lambda u: urlparse(u).netloc.lower().removeprefix("www.")
    return host(a) == host(b)


def find_product_page(soup, base_url):
    """Return the first link on the homepage that looks like a product page
    (/products/<name> on Shopify, /product/<name> on WooCommerce)."""
    for a in soup.find_all("a", href=True):
        full = urljoin(base_url, a["href"]).split("#")[0]
        if not same_site(full, base_url):
            continue
        if re.search(r"/products?/[^/?#]+", urlparse(full).path):
            return full
    return None


# -----------------------------------------------------------------------------
# Step 4: the four checks
# -----------------------------------------------------------------------------
def count_description_words(soup):
    """Words in the product description. Looks in the usual description
    containers first; if the theme uses none of them, falls back to the text of
    <p> tags outside the nav/header/footer."""
    found_container = False
    best = 0
    for selector in DESCRIPTION_SELECTORS:
        for el in soup.select(selector):
            found_container = True
            best = max(best, len(el.get_text(" ", strip=True).split()))
    if found_container:
        return best  # an empty description box correctly counts as 0 words

    paragraphs = [
        p.get_text(" ", strip=True)
        for p in soup.find_all("p")
        if not p.find_parent(["nav", "header", "footer"])
    ]
    return len(" ".join(paragraphs).split())


def has_reviews(html):
    """True if the HTML contains a known review app or rating markup."""
    html = html.lower()
    return any(signal in html for signal in REVIEW_SIGNALS)


def find_contact_email(*soups):
    """Return the first plausible email found in mailto: links or visible text
    on the given pages, or '' if there is none."""
    candidates = []
    for soup in soups:
        if soup is None:
            continue
        for a in soup.find_all("a", href=True):
            if a["href"].lower().startswith("mailto:"):
                candidates.append(a["href"][7:].split("?")[0])
        candidates += EMAIL_RE.findall(soup.get_text(" "))
    for email in candidates:
        email = email.strip().lower()
        if email.endswith(IMAGE_ENDINGS):
            continue
        if email.split("@")[-1] in IGNORED_EMAIL_DOMAINS:
            continue
        if EMAIL_RE.fullmatch(email):
            return email
    return ""


def get_brand(soup, url):
    """Store name from og:site_name if present, else the domain.
    Names like 'Shop Exclusive Picks | The Sparkle Story' are split on the
    separator, and the part that matches the domain name is used."""
    domain = urlparse(url).netloc.lower().removeprefix("www.")
    domain_core = re.sub(r"[^a-z0-9]", "", domain.split(".")[0])
    tag = soup.find("meta", property="og:site_name")
    raw = tag.get("content", "").strip() if tag else ""
    parts = [p.strip() for p in re.split(r"\s[|\u2013\u2014-]\s|\|", raw) if p.strip()]
    for part in parts:
        norm = re.sub(r"[^a-z0-9]", "", part.lower())
        if norm and (norm in domain_core or domain_core in norm):
            return part
    return parts[0] if parts else domain


def get_product_title(soup):
    h1 = soup.find("h1")
    title = h1.get_text(" ", strip=True) if h1 else ""
    return title[:60]


# -----------------------------------------------------------------------------
# Step 5: turn the problems into a 3-line, no-hype opener
# -----------------------------------------------------------------------------
def build_opener(brand, phrases, looked_at_product):
    """Line 1: why I'm writing. Line 2: the specific problems. Line 3: soft offer."""
    if not phrases:
        return ""  # nothing specific to say, so no opener
    pages = "homepage and one of your product pages" if looked_at_product else "homepage"
    count_word = {1: "One", 2: "Two", 3: "Three", 4: "Four"}[len(phrases)]
    plural = "s" if len(phrases) > 1 else ""
    offer = ("Happy to send over a short list of fixes if that would be useful."
             if len(phrases) > 1
             else "Happy to send over a quick suggestion for that if it would be useful.")
    return "\n".join([
        f"Hi, I took a look at {brand}'s {pages}.",
        f"{count_word} thing{plural} stood out: " + "; ".join(phrases) + ".",
        offer,
    ])


# -----------------------------------------------------------------------------
# Audit one store: fetch, check, score, write the opener
# -----------------------------------------------------------------------------
def audit_store(url, slow_seconds):
    row = {col: "" for col in COLUMNS}
    row["url"] = url
    notes = []

    # Homepage. If it fails, there is nothing to audit.
    home_html, home_secs, home_url, error = fetch(url)
    if error:
        row["notes"] = f"homepage failed: {error}"
        return row
    home_soup = BeautifulSoup(home_html, "html.parser")
    row["brand"] = get_brand(home_soup, home_url)
    home_secs = confirm_load_time(home_url, home_secs, slow_seconds)
    row["homepage_load_s"] = home_secs

    # One product page (found from the homepage links).
    product_html, product_soup, product_secs = "", None, None
    product_url = find_product_page(home_soup, home_url)
    if not product_url:
        notes.append("no product page found, description check skipped")
    else:
        row["product_page"] = product_url
        time.sleep(PAUSE)
        html, secs, _, error = fetch(product_url)
        if error:
            notes.append(f"product page failed ({error}), description check skipped")
        else:
            product_html = html
            product_secs = confirm_load_time(product_url, secs, slow_seconds)
            product_soup = BeautifulSoup(html, "html.parser")
            row["product_load_s"] = product_secs

    phrases = []  # human-readable problems, used for the email opener

    # Check 1: missing / very thin product description (product page only)
    if product_soup is not None:
        words = count_description_words(product_soup)
        title = get_product_title(product_soup)
        row["description_words"] = words
        row["product_title"] = title
        row["missing_description"] = int(words < MIN_DESC_WORDS)
        if row["missing_description"]:
            what = f'the "{title}" page' if title else "the product page I checked"
            detail = f"only {words} words of description" if words else "no description"
            phrases.append(f"{what} has {detail}")

    # Check 2: no reviews (homepage + product page)
    row["no_reviews"] = int(not has_reviews(home_html + product_html))
    if row["no_reviews"]:
        phrases.append("I couldn't find any customer reviews")

    # Check 3: no contact email (homepage + product page)
    email = find_contact_email(home_soup, product_soup)
    row["contact_email"] = email
    row["no_contact_email"] = int(not email)
    if row["no_contact_email"]:
        phrases.append("I couldn't find a contact email")

    # Check 4: slow load (the slower of the two pages, each re-timed if it looked slow)
    timings = {"homepage": home_secs}
    if product_secs is not None:
        timings["product page"] = product_secs
    slowest_page = max(timings, key=timings.get)
    row["slow_load"] = int(timings[slowest_page] > slow_seconds)
    if row["slow_load"]:
        phrases.append(f"the {slowest_page} took about {timings[slowest_page]:.1f}s to load")

    # Score = number of problems; then the opener.
    flags = ["missing_description", "no_reviews", "no_contact_email", "slow_load"]
    row["score"] = sum(int(row[f] or 0) for f in flags)
    row["problems"] = ", ".join(f for f in flags if row[f] == 1)
    row["email_opener"] = build_opener(row["brand"], phrases, product_soup is not None)
    if not phrases:
        notes.append("no problems found, no opener written")
    row["notes"] = "; ".join(notes)
    return row


# -----------------------------------------------------------------------------
# Step 6: run everything and save results.csv
# -----------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="Audit stores for cold outreach.")
    parser.add_argument("--input", default=str(DATA_DIR / "stores.csv"))
    parser.add_argument("--output", default=str(DATA_DIR / "results.csv"))
    parser.add_argument("--slow", type=float, default=SLOW_SECONDS,
                        help="seconds above which a page counts as slow")
    args = parser.parse_args()

    urls = read_urls(args.input)
    print(f"Read {len(urls)} store(s) from {args.input}\n")

    rows = []
    for i, url in enumerate(urls, start=1):
        print(f"[{i}/{len(urls)}] {url}")
        row = audit_store(url, args.slow)
        if row["score"] == "":
            print(f"    skipped - {row['notes']}")
        else:
            print(f"    score {row['score']}  {row['problems'] or 'no problems'}")
        rows.append(row)
        time.sleep(PAUSE)

    # Highest score first = easiest pitches at the top. Failed sites go last.
    rows.sort(key=lambda r: -1 if r["score"] == "" else r["score"], reverse=True)

    # utf-8-sig so Excel opens the file with the right characters.
    with open(args.output, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"\nSaved {len(rows)} row(s) to {args.output}")


if __name__ == "__main__":
    main()