"""The PC proxy may propose only the current, byte-identical static bundles."""
from datetime import date
from hashlib import sha256
import os
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import v5_workspace
import v6_pc_assets as hosted
import v6_pc_public_code as local


class PublicCode(unittest.TestCase):
    def setUp(self):
        local._bundle.cache_clear()
        self.addCleanup(local._bundle.cache_clear)

    def page(self, fast):
        release = dict(first=date(2025, 12, 14), closed_through=date(2026, 12, 13),
                       stage="preview", release_id=79)
        with patch.dict(os.environ, RUIYI_V6_PC_FAST=str(int(fast))), \
                patch("v6_context.enabled", return_value=True), patch("v6_store.connect"), \
                patch("v6_context.current", return_value=release), patch("v6_focus.active", return_value=False):
            return v5_workspace.workbench().body.decode("utf-8")

    def test_actual_template_bytes_etag_and_media_type(self):
        page = self.page(True)
        urls = set(re.findall(r'/pc-static/[0-9a-f]{64}\.(?:css|js)', page))
        self.assertEqual(len(urls), 2)
        for url in urls:
            name = url.removeprefix(hosted.PREFIX)
            response = hosted.asset(name, SimpleNamespace(headers={}))
            self.assertEqual(sha256(response.body).hexdigest(), name.split(".")[0])
            self.assertEqual(local.lookup(url), (response.body, response.headers["etag"],
                                                 response.headers["content-type"]))
            self.assertEqual(hosted.asset(name, SimpleNamespace(headers={
                "if-none-match": local.lookup(url)[1]})).status_code, 304)
            changed = ("0" if name[0] != "0" else "1") + name[1:]
            self.assertIsNone(local.lookup(hosted.PREFIX + changed))
            self.assertIsNone(local.lookup(url.rsplit(".", 1)[0] + (".css" if url.endswith(".js") else ".js")))

    def test_original_order_and_separate_vendor_styles(self):
        page = self.page(False)
        names = tuple(hosted._JS.findall(page))
        styles = tuple(hosted._CSS.findall(page))
        self.assertEqual(names, local.SCRIPTS)
        self.assertEqual(tuple("v6-assets/" + name for name in styles), local.STYLES)
        self.assertEqual([Path(name).stem for name in names], [
            "v5-shell", "source-file", "source-match", "source-review", "source-period", "source-ops",
            "operation-display", "native-operations", "execution", "ad-pulse", "term-group-day", "term-report",
            "sp-placements", "matrix-targets", "group-compare", "source-hub", "data-center", "brand",
            "cost-check", "evidence-notes", "channels", "target-days", "focus-settings", "sp-filters", "products", "settings", "manual-review", "receipt-status", "timing-strategy", "timing-roster", "v5-workbench"])
        self.assertEqual([Path(name).stem for name in styles], [
            "workbench", "source-review", "source-hub", "products", "channels", "focus-settings", "sp-filters", "execution",
            "ad-pulse", "term-report", "group-compare", "matrix-pc", "manual-review", "receipt-status", "timing-roster"])
        self.assertLess(page.index("/v5-assets/workbench-"), page.index("/v6-assets/workbench.css"))
        self.assertNotIn(hosted.PREFIX, page)

    def test_never_redirect_a_dynamic_or_noncanonical_path_to_a_local_file(self):
        url = hosted.PREFIX + "a" * 64 + ".js"
        with patch.object(local, "_bundle") as read:
            for path in (None, url.encode(), "/workbench", "/login", "/api/v1/auth/me", "/pilot-session.js",
                         "/v5-assets/workbench-1234.css", "/v6-assets/pc-startup.js", "/v5-shell.js",
                         url + "?v=1", url + "#fragment", url + "\n", url + "/..", "/" + url,
                         url.replace(".js", "%2Ejs"), url.replace("aaa", "AAA", 1),
                         hosted.PREFIX + "a" * 63 + ".css", hosted.PREFIX + "a" * 65 + ".js",
                         hosted.PREFIX + "../" + url, "http://localhost" + url):
                self.assertIsNone(local.lookup(path), path)
            read.assert_not_called()

    def test_changed_missing_or_redirected_file_falls_back(self):
        url, = re.findall(r'<script src="(/pc-static/[0-9a-f]{64}\.js)"', self.page(True))
        for override in (patch.object(Path, "read_bytes", return_value=b"changed\r\n"),
                         patch.object(Path, "read_bytes", side_effect=PermissionError),
                         patch.object(Path, "resolve", side_effect=FileNotFoundError),
                         patch.object(Path, "resolve", return_value=local._ROOT / "login.html")):
            local._bundle.cache_clear()
            with override:
                self.assertIsNone(local.lookup(url))

    def test_only_original_bytes_including_line_endings_match(self):
        source = b"line1\r\nline2\n"
        expected = b"\n;\n".join([source] * len(local.SCRIPTS))
        path = hosted.PREFIX + sha256(expected).hexdigest() + ".js"
        with patch.object(Path, "read_bytes", return_value=source) as read:
            self.assertEqual(local.lookup(path)[0], expected)
            self.assertIsNone(local.lookup(hosted.PREFIX + sha256(source).hexdigest() + ".js"))
            self.assertEqual(read.call_count, len(local.SCRIPTS))
