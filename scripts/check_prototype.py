"""Validate the static prototype with the Python and Node.js runtimes."""
from html.parser import HTMLParser
import json
from pathlib import Path
import subprocess
import sys


class PrototypeParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.has_title = False
        self.in_inline_script = False
        self.inline_scripts = []
        self.in_json = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "title":
            self.has_title = True
        if tag == "script" and "src" not in attributes:
            self.in_json = attributes.get("type") == "application/json"
            self.in_inline_script = not self.in_json

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_inline_script = False
            self.in_json = False

    def handle_data(self, text):
        if self.in_json and text.strip():
            json.loads(text)
        if self.in_inline_script and text.strip():
            self.inline_scripts.append(text)


def main(path):
    source = Path(path).read_text(encoding="utf-8")
    if not source.lstrip().lower().startswith("<!doctype html>"):
        raise SystemExit("Expected an HTML5 document")
    parser = PrototypeParser()
    parser.feed(source)
    parser.close()
    if not parser.has_title or not parser.inline_scripts:
        raise SystemExit("Expected a page title and inline prototype logic")
    for script in parser.inline_scripts:
        subprocess.run(["node", "--check"], input=script.encode("utf-8"), check=True)
    print(f"Checked {path} and {len(parser.inline_scripts)} inline JavaScript block(s)")


if __name__ == "__main__":
    main(sys.argv[1])
