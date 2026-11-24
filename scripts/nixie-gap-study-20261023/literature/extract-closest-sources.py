"""Read-only text extraction from downloaded primary sources; no GPU or repository use."""
from pathlib import Path
from html.parser import HTMLParser
import hashlib
import json
import subprocess

ROOT = Path(__file__).resolve().parent


class ArticleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.article_depth = 0
        self.skip = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "article":
            self.article_depth += 1
        if self.article_depth and tag in ("script", "style"):
            self.skip += 1
        if self.article_depth and tag in ("section", "h1", "h2", "h3", "h4", "p", "table", "tr", "li"):
            ids = [v for k, v in attrs if k == "id"]
            self.parts.append("\n" + ("[" + ids[0] + "] " if ids else ""))

    def handle_endtag(self, tag):
        if self.article_depth and tag in ("script", "style"):
            self.skip -= 1
        if tag == "article":
            self.article_depth -= 1

    def handle_data(self, data):
        if self.article_depth and not self.skip:
            self.parts.append(data)


records = []
for p in sorted((ROOT / "primary").iterdir()):
    if p.suffix == ".html":
        parser = ArticleText()
        parser.feed(p.read_text(encoding="utf-8"))
        target = p.with_suffix(".txt")
        lines = [" ".join(x.split()) for x in "".join(parser.parts).splitlines()]
        target.write_text("\n".join(x for x in lines if x) + "\n", encoding="utf-8")
    elif p.suffix == ".pdf":
        target = p.with_suffix(".pdf.txt")
        result = subprocess.run(["pdftotext", "-layout", str(p), str(target)], capture_output=True, text=True)
        if result.returncode:
            records.append({"source": p.name, "error": result.stderr, "exit_code": result.returncode})
            continue
    else:
        continue
    records.append({"source": p.name, "output": target.name, "bytes": target.stat().st_size, "sha256": hashlib.sha256(target.read_bytes()).hexdigest()})
(ROOT / "extraction-manifest.json").write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
print(json.dumps(records, indent=2))
