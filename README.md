# Store Audit

A small Python tool that checks online stores for four common problems and drafts a plain, 3-line cold email opener for each one, based on what it actually found.

## What it checks

For each store it fetches the **homepage** and **one product page** (found from the homepage links), then looks for:

| Problem | How it's detected |
|---|---|
| **Missing product description** | Reads the description box on the product page (Shopify/WooCommerce-style containers). Fewer than 20 words counts as missing or thin. |
| **No reviews** | Looks for a known review app (Judge.me, Yotpo, Loox, Stamped, Okendo, Trustpilot and others) or star-rating markup on either page. |
| **No contact email** | Looks for `mailto:` links or an email address in the visible text of either page. |
| **Slow load** | Times the HTML download of each page. The slower one is compared to the limit (3 seconds by default). |

**Score = number of problems found (0 to 4).** One point each.

## Setup

Requires Python 3.9 or newer.

```bash
pip install requests beautifulsoup4
```

## Run it

1. Put store URLs in `stores.csv`, one per line (a `url` header is optional; lines starting with `#` are ignored; `https://` is added if missing):

   ```
   url
   https://some-store.com
   https://another-store.com
   ```

2. Run:

   ```bash
   python store_audit.py
   ```

3. Open `results.csv`. Stores are sorted by score, highest first.

Optional flags:

```bash
python store_audit.py --input my_stores.csv --output out.csv --slow 4
```

## What's in results.csv

| Column | Meaning |
|---|---|
| `url`, `brand` | The store, and its name (from the page's `og:site_name`, else the domain) |
| `score`, `problems` | Number of problems and which ones |
| `missing_description`, `no_reviews`, `no_contact_email`, `slow_load` | 1 = problem found, 0 = fine, blank = couldn't be checked |
| `product_page`, `product_title`, `description_words` | The product page that was checked, and how many words its description had |
| `homepage_load_s`, `product_load_s` | Download time in seconds |
| `contact_email` | The email found, if any (useful for the outreach itself) |
| `email_opener` | The 3-line opener (blank if no problems were found) |
| `notes` | Anything skipped or failed, e.g. "no product page found" |

If a store's homepage can't be loaded, its score is left blank and `notes` says why.

## How it works, step by step

1. **Read URLs.** `read_urls()` reads the first column of `stores.csv`.
2. **Fetch pages.** `fetch()` downloads a page with `requests`, times it, and returns the HTML (or an error message instead of crashing).
3. **Find a product page.** `find_product_page()` uses BeautifulSoup to scan homepage links for one that looks like `/products/<name>` or `/product/<name>`.
4. **Run the four checks.** One small function per check, all inside `audit_store()`.
5. **Score.** Each problem adds 1 point.
6. **Write the opener.** `build_opener()` turns the specific problems into three lines: why you're writing, what stood out, and a low-pressure offer. No problems means no opener, because there's nothing specific to say.
7. **Save.** Everything goes to `results.csv` (UTF-8, so it opens cleanly in Excel).

Example opener:

```
Hi, I took a look at Linen & Co's homepage and one of your product pages.
Three things stood out: the "Linen Tote Bag" page has only 6 words of description; I couldn't find any customer reviews; the homepage took about 4.2s to load.
Happy to send over a short list of fixes if that would be useful.
```

## Limitations (read before sending any emails)

- **The checks are heuristics, so spot-check before you send.** Open the store and confirm each problem yourself. A false claim in a cold email is worse than no email.
- **JavaScript-rendered content is invisible to `requests`.** Some themes load descriptions or review widgets after the page loads. The tool may report "no reviews" for a store that has them. Reviews are the most likely false positive.
- **Only two pages are checked.** A contact email that lives only on a `/contact` page won't be found, so the opener says "I couldn't find", not "there is no".
- **Load time is the HTML download only**, measured from your own internet connection. It is a rough signal, not a full page-speed test.
- **Only the first product link is checked**, and an unusual store structure may mean no product page is found. The description check is then skipped.
- Some sites block scripts and return 403. Those show up in `notes`.
- Be considerate: the tool pauses between requests. Keep your list modest and don't run it repeatedly against the same sites.

## Tweaking

The settings are at the top of `store_audit.py`: `SLOW_SECONDS`, `MIN_DESC_WORDS`, the list of review signals, and the description selectors. If you notice a theme the tool misreads, add its description container to `DESCRIPTION_SELECTORS` or its review app name to `REVIEW_SIGNALS`.
