import copy
import os
import re
import time
import requests
from bs4 import BeautifulSoup
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

# ---------------------------------------------------------------
# Settings
# ---------------------------------------------------------------
URLS_FILE = "urls.txt"      # one URL per line, lines starting with # are ignored
DATA_DIR = "data"           # cleaned pages are saved here as .md files
USER_AGENT = "PrepBot-student-project/0.1 (personal learning project)"
DELAY_SECONDS = 2           # pause between requests, to be polite to servers
TIMEOUT = 15

# Tags that never contain useful article text
JUNK_TAGS = ["script", "style", "noscript", "nav", "header", "footer",
             "aside", "form", "sup", "svg", "button", "iframe"]

# CSS classes that mark boilerplate (matched as exact class names)
JUNK_CLASSES = {"navbox", "infobox", "mw-editsection", "reflist", "toc",
                "hatnote", "metadata", "sidebar", "breadcrumb", "references",
                "mw-references-wrap", "noprint", "cookie-banner"}

# Once we hit one of these headings, everything after it is usually junk
STOP_HEADINGS = {"references", "external links", "see also", "notes",
                 "further reading", "citations", "bibliography"}


# ---------------------------------------------------------------
# HTML -> clean markdown text
# ---------------------------------------------------------------
def text_of(node):
    """Text of an element, without extra spaces around links/inline tags."""
    return re.sub(r"\s+", " ", node.get_text()).strip()


def _strip_tex(s):
    """'{\\displaystyle O(1)}' -> 'O(1)'. Plain text is returned unchanged."""
    s = (s or "").strip()
    m = re.match(r"^\{\\(?:displaystyle|textstyle)\s*(.*)\}$", s, re.S)
    return (m.group(1) if m else s).strip()


math_stats = {"found": 0, "unreadable": 0, "sample": ""}


def formula_text(el):
    """Plain-text version of a Wikipedia math element. Tries every place the text can live."""
    math = el.find("math")
    img = el.find("img")
    candidates = []
    if math is not None:
        candidates.append(math.get("alttext"))
        ann = math.find("annotation", attrs={"encoding": "application/x-tex"})
        if ann is not None:
            candidates.append(ann.get_text())
    if img is not None:
        candidates.append(img.get("alt"))
    for c in candidates:
        c = _strip_tex(c)
        if c:
            return c
    if math is not None:                       # last resort: the visible MathML symbols
        for a in math.find_all(["annotation", "annotation-xml"]):
            a.extract()
        c = text_of(math)
        if c:
            return c
    return ""


def html_to_markdown(html, url):
    soup = BeautifulSoup(html, "html.parser")
    math_stats.update(found=0, unreadable=0, sample="")

    # 0. title: grab it first (on Wikipedia the <h1> sits inside a <header> that we strip below)
    h1 = soup.find("h1")
    if h1 and h1.get_text(strip=True):
        title = text_of(h1)
    elif soup.title and soup.title.get_text(strip=True):
        title = re.sub(r"\s+[-|\u2013]\s+Wikipedia$", "", text_of(soup.title))
    else:
        title = url

    for br in soup.find_all("br"):
        br.replace_with(" ")

    # 1. remove boilerplate
    for tag in soup.find_all(JUNK_TAGS):
        tag.extract()
    for el in soup.find_all(True):
        classes = set(el.get("class") or [])
        if classes & JUNK_CLASSES:
            el.extract()

    # 1b. Wikipedia-style math: each formula is stored several times (MathML, fallback
    # image alt text, ...). Replace the whole thing with one plain-text copy.
    for el in soup.select(".mwe-math-element"):
        math_stats["found"] += 1
        raw_html = str(el)[:300]
        text = formula_text(el)
        if not text:
            math_stats["unreadable"] += 1
            if not math_stats["sample"]:
                math_stats["sample"] = raw_html
            text = "[formula]"                 # mark the gap instead of silently losing it
        el.replace_with(f" {text} ")

    # 3. find the main content area
    container = (soup.select_one("#mw-content-text")
                 or soup.find("article")
                 or soup.find("main")
                 or soup.body
                 or soup)

    # 4. walk the content in order, keeping headings, paragraphs, list items, code
    lines = []
    for el in container.find_all(["h1", "h2", "h3", "h4", "p", "li", "pre"]):
        name = el.name

        if name == "h1":
            continue  # title is added separately

        if name in ("h2", "h3", "h4"):
            text = text_of(el)
            if text.lower() in STOP_HEADINGS:
                break
            if text:
                lines.append("\n" + "#" * int(name[1]) + " " + text)
            continue

        if name == "pre":
            code = el.get_text().strip("\n")
            if code.strip():
                lines.append("```\n" + code + "\n```")
            continue

        if name == "p":
            if el.find_parent(["li", "pre"]):
                continue  # already covered by the parent
            text = text_of(el)
            if len(text.split()) >= 5:
                lines.append(text)
            continue

        if name == "li":
            if el.find_parent("pre"):
                continue
            node = el
            if el.find(["ul", "ol"]):
                node = copy.copy(el)                 # keep this item's own text, without its sub-list
                for sub in node.find_all(["ul", "ol"]):
                    sub.extract()
            text = text_of(node)
            if len(text) >= 3:
                lines.append("- " + text)

    # 5. drop consecutive duplicate lines
    cleaned = []
    for line in lines:
        if not cleaned or line != cleaned[-1]:
            cleaned.append(line)

    body = ""
    for i, line in enumerate(cleaned):
        if i == 0:
            body = line
        else:
            both_bullets = line.startswith("- ") and cleaned[i - 1].startswith("- ")
            body += ("\n" if both_bullets else "\n\n") + line
    body = re.sub(r"\[\d+\]|\[citation needed\]", "", body)   # leftover citation markers
    body = re.sub(r"\n{3,}", "\n\n", body).strip()

    return f"# {title}\nSource: {url}\n\n{body}\n"


# ---------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------
_robots_cache = {}

def allowed_by_robots(url):
    parsed = urlparse(url)
    base = f"{parsed.scheme}://{parsed.netloc}"
    if base not in _robots_cache:
        rp = RobotFileParser()
        try:
            # fetch robots.txt ourselves, with our own User-Agent (urllib's default one
            # gets rejected by some sites, which Python then reads as "everything forbidden")
            r = requests.get(base + "/robots.txt", headers={"User-Agent": USER_AGENT},
                             timeout=TIMEOUT)
            if r.status_code == 200:
                rp.parse(r.text.splitlines())
                rp.modified()
            elif r.status_code == 404:
                rp.allow_all = True            # no robots.txt means no restrictions
            else:
                print(f"  (robots.txt returned HTTP {r.status_code}, so treating the site as off-limits)")
                rp.disallow_all = True
        except Exception as e:
            print(f"  (could not read robots.txt: {e})")
            rp.allow_all = True                # the page fetch below will fail too if the site is unreachable
        _robots_cache[base] = rp
    return _robots_cache[base].can_fetch(USER_AGENT, url)


def make_filename(url):
    parsed = urlparse(url)
    slug = re.sub(r"[^a-z0-9]+", "-", (parsed.netloc + parsed.path).lower()).strip("-")
    return slug[:80] + ".md"


def main():
    if not os.path.exists(URLS_FILE):
        print(f"'{URLS_FILE}' not found. Create it with one URL per line.")
        return

    with open(URLS_FILE, encoding="utf-8") as f:
        urls = [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("#")]

    os.makedirs(DATA_DIR, exist_ok=True)
    saved = 0

    for url in urls:
        print(f"\n{url}")
        if not allowed_by_robots(url):
            print("  Skipped: the site's robots.txt does not allow this.")
            continue
        try:
            resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
            resp.raise_for_status()
        except Exception as e:
            print(f"  Failed: {e}")
            continue

        md = html_to_markdown(resp.text, url)
        if math_stats["found"]:
            print(f"  Formulas: {math_stats['found']} found, {math_stats['unreadable']} unreadable")
            if math_stats["unreadable"]:
                print("  First unreadable formula (raw HTML):", math_stats["sample"])
        if len(md) < 400:
            print("  Skipped: almost no text found (page may need JavaScript or blocks bots).")
            continue

        filename = make_filename(url)
        with open(os.path.join(DATA_DIR, filename), "w", encoding="utf-8") as f:
            f.write(md)
        print(f"  Saved {filename} ({len(md)} characters)")
        saved += 1
        time.sleep(DELAY_SECONDS)

    print(f"\nDone. {saved} of {len(urls)} pages saved to '{DATA_DIR}/'.")


if __name__ == "__main__":
    main()