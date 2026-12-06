#!/usr/bin/env python3
"""fetch.py URL [--raw] [--links] [--max N] -- fetch a page and print readable text.

HTML is reduced to text (scripts, styles, nav, header, footer dropped); headings
become '#', list items '-'. --links appends the page's links. --raw prints the
body untouched. Output is capped at --max chars (default 12000).
"""
import argparse, html.parser, re, sys, urllib.parse
import requests

SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "form", "iframe", "template"}
BLOCK = {"p", "div", "section", "article", "main", "br", "tr", "table", "ul", "ol", "pre", "blockquote",
         "h1", "h2", "h3", "h4", "h5", "h6", "li", "dt", "dd", "figcaption"}


class Text(html.parser.HTMLParser):
    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base, self.out, self.links, self.skip, self.title, self.in_title = base, [], [], 0, "", False

    def handle_starttag(self, tag, attrs):
        if tag in SKIP:
            self.skip += 1
        elif tag == "title":
            self.in_title = True
        elif not self.skip:
            if tag in BLOCK:
                self.out.append("\n")
            if tag in ("h1", "h2", "h3", "h4"):
                self.out.append("#" * int(tag[1]) + " ")
            elif tag == "li":
                self.out.append("- ")
            elif tag == "a" and (href := dict(attrs).get("href")) and not href.startswith(("#", "javascript:")):
                self.links.append(urllib.parse.urljoin(self.base, href))

    def handle_endtag(self, tag):
        if tag in SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag == "title":
            self.in_title = False
        elif tag in BLOCK and not self.skip:
            self.out.append("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.skip:
            self.out.append(data)

    def text(self):
        t = re.sub(r"[ \t\r\f\v]+", " ", "".join(self.out))
        t = re.sub(r" *\n *", "\n", t)
        return re.sub(r"\n{3,}", "\n\n", t).strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--raw", action="store_true")
    ap.add_argument("--links", action="store_true")
    ap.add_argument("--max", type=int, default=12000)
    a = ap.parse_args()
    url = a.url if "://" in a.url else "https://" + a.url
    r = requests.get(url, timeout=30, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36",
        "Accept-Language": "en;q=0.9"})
    ctype = r.headers.get("content-type", "")
    print(f"URL: {r.url}\nSTATUS: {r.status_code}\nTYPE: {ctype}")
    if not a.raw and not re.search(r"text|json|xml|javascript", ctype):
        sys.exit(f"binary content ({len(r.content)} bytes); download it with curl -L -o FILE '{r.url}' instead")
    if a.raw or "html" not in ctype:
        body = r.text
    else:
        p = Text(r.url)
        p.feed(r.text)
        body = (f"TITLE: {p.title.strip()}\n\n" if p.title.strip() else "\n") + p.text()
        if a.links:
            body += "\n\nLINKS:\n" + "\n".join(dict.fromkeys(p.links))
    if len(body) > a.max:
        body = body[:a.max] + f"\n[... truncated, {len(body) - a.max} more chars; save with --raw > file and use sed -n/grep ...]"
    print(body)


if __name__ == "__main__":
    main()
