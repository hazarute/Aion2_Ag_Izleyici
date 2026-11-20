"""Arayüz dosyaları (static/) testleri. Gerçek ağ, ss veya warp-cli kullanılmaz."""

import hashlib
import http.client
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from html.parser import HTMLParser
from pathlib import Path

from aion2_ag_izleyici import web
from aion2_ag_izleyici.db import Database
from aion2_ag_izleyici.monitor import Monitor

from tests.test_web import fake_readers

STATIC = Path(__file__).resolve().parent.parent / "aion2_ag_izleyici" / "static"
VENDOR = STATIC / "vendor"
JS_PURE_TEST = Path(__file__).resolve().parent / "js" / "pure_functions_check.js"
JS_AUTOSTART_TEST = Path(__file__).resolve().parent / "js" / "autostart_ui_check.js"
JS_EVENTS_TEST = Path(__file__).resolve().parent / "js" / "events_ui_check.js"


def own_files():
    """vendor dışındaki .html/.js/.css dosyaları (bizim yazdıklarımız)."""
    return sorted(p for p in STATIC.rglob("*")
                  if p.is_file() and p.suffix in (".html", ".js", ".css")
                  and VENDOR not in p.parents)


def read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


class _TagCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []   # (etiket, {öznitelik: değer})

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    handle_startendtag = handle_starttag


def index_tags():
    parser = _TagCollector()
    parser.feed(read("index.html"))
    return parser.tags


class StaticFilesTest(unittest.TestCase):
    def test_own_files_exist(self):
        names = {p.name for p in own_files()}
        self.assertTrue({"index.html", "app.js", "style.css"} <= names, names)

    def test_no_external_urls(self):
        pattern = re.compile(r"https?://", re.IGNORECASE)
        for path in own_files():
            for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                for match in pattern.finditer(line):
                    rest = line[match.start():]
                    # Yalnızca SVG ad alanı (kaynak yüklemez) serbesttir.
                    if rest.startswith("http://www.w3.org/"):
                        continue
                    self.fail(f"{path.name}:{line_no} dış adres içeriyor: {line.strip()}")

    def test_index_references_vendor(self):
        html = read("index.html")
        self.assertIn("vendor/uPlot.iife.min.js", html)
        self.assertIn("vendor/uPlot.min.css", html)
        for name in ("uPlot.iife.min.js", "uPlot.min.css", "LICENSE-uPlot.txt", "README.txt"):
            path = VENDOR / name
            self.assertTrue(path.is_file(), name)
            self.assertGreater(path.stat().st_size, 0, name)

    def test_index_is_turkish(self):
        html = read("index.html")
        self.assertIn('lang="tr"', html)
        for text in ("Başlat", "Ölçüm aralığı", "Süre penceresi", "Olay listesi"):
            self.assertIn(text, html)

    def test_index_links_only_local_files(self):
        sources = []
        for tag, attrs in index_tags():
            if tag == "script":
                sources.append(attrs.get("src"))
            if tag == "link" and attrs.get("rel") == "stylesheet":
                sources.append(attrs.get("href"))
        self.assertEqual(
            sorted(s for s in sources if s),
            ["static/app.js", "static/style.css",
             "static/vendor/uPlot.iife.min.js", "static/vendor/uPlot.min.css"])
        self.assertNotIn(None, sources)

    def test_index_has_no_inline_script_style_or_handlers(self):
        html = read("index.html")
        for tag, attrs in index_tags():
            if tag == "script":
                self.assertTrue(attrs.get("src"), "satır içi <script> olmamalı")
            self.assertNotEqual(tag, "style", "satır içi <style> olmamalı")
            for name in attrs:
                self.assertFalse(name.startswith("on"), f"satır içi olay işleyici: {name}")
                self.assertNotEqual(name, "style", "satır içi style özniteliği olmamalı")
        self.assertNotIn("javascript:", html.lower())

    def test_app_js_has_no_dangerous_dom_apis(self):
        js = read("app.js")
        for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML",
                          "document.write", "eval(", "new Function("):
            self.assertNotIn(forbidden, js)

    def test_app_js_uses_only_relative_urls(self):
        js = read("app.js")
        # Mutlak yol, tam adres veya protokol-göreli adres yok.
        self.assertIsNone(re.search(r"""["'`]/{1,2}[A-Za-z]""", js))
        self.assertNotIn("127.0.0.1", js)
        self.assertNotIn("localhost", js)
        self.assertNotIn("http", js.lower())
        for endpoint in ("api/state", "api/series", "api/events", "api/control",
                         "api/settings", "api/targets", "api/shutdown", "api/autostart",
                         "api/report/latest",
                         "api/export/events.csv", "api/export/measurements.csv"):
            self.assertIn(endpoint, js)

    def test_chart_x_axis_uses_explicit_24_hour_labels(self):
        js = read("app.js")
        start = js.index("function createPlot")
        plot_code = js[start:js.index("function updateChart")]
        self.assertIn("values: function", plot_code)
        self.assertIn("xAxisLabels(", plot_code)
        # uPlot'un varsayılan (12 saatlik, ABD tarihli) şablonları kullanılmaz.
        for template in ("{aa}", "{AA}", "{h}:", "{M}/{D}", "fmtDate"):
            self.assertNotIn(template, js)

    def test_chart_x_axis_is_tall_enough_not_to_clip_labels(self):
        js = read("app.js")
        start = js.index("function createPlot")
        plot_code = js[start:js.index("function updateChart")]
        match = re.search(r"Object\.assign\(\{\s*size:\s*(\d+),\s*values:", plot_code)
        self.assertIsNotNone(match, "x ekseni ayarı bulunamadı")
        self.assertGreaterEqual(int(match.group(1)), 28)

    def test_app_js_sends_json_content_type(self):
        js = read("app.js")
        self.assertIn('"Content-Type": "application/json"', js)
        for method in ('"POST"', '"DELETE"'):
            self.assertIn(method, js)

    def test_brief_labels_present(self):
        text = read("index.html") + read("app.js")
        labels = [
            "Başlat", "Durdur", "Ölçüm aralığı (sn)", "Süre penceresi", " dk",
            "WARP: Bağlı", "WARP: Bağlı değil", "WARP: Bağlanıyor", "WARP: Bilinmiyor",
            "Ayarlar", "Uygulamayı kapat",
            "Ağ İzleyici kapatılsın mı? Ölçüm ve kayıt durur.",
            "Pasif izleme (çekirdek ortalaması, kısa sıçramaları yumuşatabilir)",
            "yanıt yok", "Titreme: ", "Kayıp: %", "boşta", "bağlantı yok",
            "Gecikme (ms)", "Paket kaybı (%)", "Titreme (ms)",
            "Sarı (dikkat)", "Kırmızı (kötü)", "Özel…",
            "Ölçümleri sakla (gün)", "Olayları sakla (gün)",
            "TCP bağlantısı", "UDP DNS", "Ping", "Adres", "Port", "Ad", "Sil",
            "Olay listesi", "Başlangıç", "Bitiş", "Filtrele",
            "Olayları CSV indir", "Ölçümleri CSV indir",
            "Bağlantı", "Ölçü", "En kötü değer", "Eşik", "Ayrıntı",
            "sürüyor", "Gecikme", "Paket kaybı", "Titreme", "WARP",
            "Uygulamaya ulaşılamıyor. Kapatılmış olabilir.",
            "Bilgisayara girişte Ağ İzleyici kendiliğinden başlasın",
            "Açıkken bilgisayarına giriş yaptığında arka planda çalışmaya başlar. "
            "İstediğin zaman buradan kapatabilirsin; çalışan uygulama durmaz.",
            "Bu bilgisayarda otomatik başlatma kullanılamıyor (systemd bulunamadı).",
            "Açılış", "Açık", "Kapalı",
        ]
        for label in labels:
            self.assertIn(label, text, label)

    def test_report_box_present_and_no_external_urls(self):
        html = read("index.html")
        boxes = [attrs for tag, attrs in index_tags() if attrs.get("id") == "son-degerlendirme"]
        self.assertEqual(len(boxes), 1)
        self.assertIn("hidden", boxes[0])              # ilk yanıta dek görünmez
        # üst çubuğun altında, şeritlerin üstünde
        self.assertLess(html.index('id="topbar"'), html.index('id="son-degerlendirme"'))
        self.assertLess(html.index('id="son-degerlendirme"'), html.index("<main>"))
        js, css = read("app.js"), read("style.css")
        self.assertIn("api/report/latest", js)
        self.assertRegex(js, r"REPORT_POLL_MS\s*=\s*60\s*\*\s*1000")
        for text in ("Son değerlendirme (", "Değerlendirme kapalı — API anahtarı eklenmemiş.",
                     "Henüz değerlendirme yok.",
                     "Değerlendirme bekliyor (servislere ulaşılamadı)."):
            self.assertIn(text, js)
        for cls in ("report-iyi", "report-dikkat", "report-kotu"):
            self.assertIn(f".{cls}", css)
        for name in ("index.html", "app.js", "style.css"):
            self.assertNotRegex(read(name), r"(?i)https?://(?!www\.w3\.org/)", name)

    def test_events_range_back_to_live_button_and_hint(self):
        html = read("index.html")
        self.assertRegex(html, r'<button type="button" id="events-live">Son 24 saate dön</button>')
        self.assertRegex(
            html, r'<p id="events-range-hint" class="muted" hidden>Seçili aralık gösteriliyor; '
                  r'yeni olaylar için "Son 24 saate dön"a bas\.</p>')
        # düğme Filtrele'nin yanında, ipucu seçicilerin altında
        self.assertLess(html.index('id="events-filter"'), html.index('id="events-live"'))
        self.assertLess(html.index('id="events-live"'), html.index('id="events-range-hint"'))

    def settings_panel_html(self):
        html = read("index.html")
        start = html.index('<section id="settings-panel"')
        return html[start:html.index("</section>", start)]

    def test_autostart_section_lives_in_settings_panel(self):
        panel = self.settings_panel_html()
        self.assertIn("<h3>Açılış</h3>", panel)
        self.assertRegex(panel, r'<input type="checkbox" id="autostart-toggle"[^>]*\bdisabled\b')
        self.assertIn("Bilgisayara girişte Ağ İzleyici kendiliğinden başlasın", panel)
        self.assertIn("Açıkken bilgisayarına giriş yaptığında arka planda çalışmaya başlar. "
                      "İstediğin zaman buradan kapatabilirsin; çalışan uygulama durmaz.", panel)
        self.assertIn('id="autostart-state"', panel)
        self.assertRegex(panel, r'<p id="autostart-unavailable"[^>]*\bhidden\b[^>]*>Bu bilgisayarda '
                                r'otomatik başlatma kullanılamıyor \(systemd bulunamadı\)\.</p>')
        self.assertRegex(panel, r'<div id="autostart-error" class="error-box" role="alert" hidden>')
        ids = [attrs.get("id") for _tag, attrs in index_tags() if attrs.get("id")]
        self.assertEqual(len(ids), len(set(ids)), "yinelenen id var")

    def test_autostart_checkbox_has_a_label_and_style_rules(self):
        panel = self.settings_panel_html()
        self.assertRegex(panel, r'<label class="check">\s*<input type="checkbox" id="autostart-toggle"')
        css = read("style.css")
        self.assertIn(".check", css)
        self.assertIn('input[type="checkbox"]', css)

    def test_autostart_api_is_used_only_from_the_panel_not_from_polling(self):
        js = read("app.js")
        for name in ("applyState", "pollOnce", "runPoll", "applyTopbar"):
            start = js.index(f"function {name}(")
            end = js.index("\n    }\n", start)
            self.assertNotIn("utostart", js[start:end], name)
        self.assertEqual(js.count('"api/autostart"'), 2)    # GET (panel açılınca) ve POST (değişince)
        open_start = js.index("function toggleSettingsPanel")
        self.assertIn("loadAutostart()", js[open_start:js.index("\n    }\n", open_start)])
        change = js[js.index("async function onAutostartChange"):]
        change = change[:change.index("\n    }\n")]
        self.assertIn("autostartBusy", change)
        self.assertIn("{ enabled: wanted }", change)
        self.assertIn('"POST", "api/autostart"', change)

    def test_stylesheet_has_light_and_dark_theme(self):
        css = read("style.css")
        self.assertIn("prefers-color-scheme: dark", css)
        self.assertIn(":root", css)

    def test_vendor_readme_hashes_match_files(self):
        readme = (VENDOR / "README.txt").read_text(encoding="utf-8")
        recorded = dict((name, digest) for digest, name in
                        re.findall(r"^([0-9a-f]{64})\s+(\S+)\s*$", readme, re.MULTILINE))
        self.assertEqual(set(recorded),
                         {"uPlot.iife.min.js", "uPlot.min.css", "LICENSE-uPlot.txt"})
        for name, digest in recorded.items():
            actual = hashlib.sha256((VENDOR / name).read_bytes()).hexdigest()
            self.assertEqual(actual, digest, name)
        self.assertRegex(readme, r"uplot@1\.6\.\d+")
        self.assertIn("cdn.jsdelivr.net", readme)

    def test_vendor_files_look_right(self):
        js = (VENDOR / "uPlot.iife.min.js").read_text(encoding="utf-8")
        self.assertIn("uPlot", js)
        self.assertTrue(js.lstrip().startswith(("/*", "var ", "!function", "(function", '"use strict"')),
                        js[:40])
        self.assertNotIn("<html", js[:2000].lower())
        css = (VENDOR / "uPlot.min.css").read_text(encoding="utf-8")
        self.assertIn(".uplot", css)
        self.assertNotIn("<html", css[:2000].lower())
        license_text = (VENDOR / "LICENSE-uPlot.txt").read_text(encoding="utf-8")
        self.assertIn("MIT License", license_text)
        self.assertIn("Permission is hereby granted, free of charge", license_text)


class StaticServedTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Database(Path(tmp.name) / "izleyici.db")
        self.addCleanup(self.db.close)
        self.mon = Monitor(self.db, fake_readers())
        self.mon.ensure_default_targets()
        self.server = web.make_server(self.mon, self.db, 0)
        self.port = self.server.server_address[1]
        thread = threading.Thread(target=self.server.serve_forever,
                                  kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()

        def stop():
            self.mon.stop()
            self.server.shutdown()
            self.server.server_close()
            thread.join(timeout=5)

        self.addCleanup(stop)

    def fetch(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", path)
            resp = conn.getresponse()
            return resp.status, resp, resp.read()
        finally:
            conn.close()

    def test_served_by_server(self):
        status, resp, data = self.fetch("/")
        self.assertEqual(status, 200)
        self.assertIn("Başlat", data.decode("utf-8"))
        self.assertEqual(resp.getheader("Content-Type"), "text/html; charset=utf-8")
        status, _resp, data = self.fetch("/static/vendor/uPlot.iife.min.js")
        self.assertEqual(status, 200)
        self.assertGreater(len(data), 1000)

    def test_every_asset_referenced_by_index_is_served(self):
        expected = {"static/app.js": "text/javascript; charset=utf-8",
                    "static/style.css": "text/css; charset=utf-8",
                    "static/vendor/uPlot.iife.min.js": "text/javascript; charset=utf-8",
                    "static/vendor/uPlot.min.css": "text/css; charset=utf-8"}
        for rel, content_type in expected.items():
            status, resp, data = self.fetch("/" + rel)
            self.assertEqual(status, 200, rel)
            self.assertEqual(resp.getheader("Content-Type"), content_type, rel)
            self.assertEqual(data, (STATIC / rel[len("static/"):]).read_bytes(), rel)
            self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff", rel)


@unittest.skipUnless(shutil.which("node"), "node kurulu değil")
class JavaScriptTest(unittest.TestCase):
    def run_node(self, *args):
        env = dict(os.environ, TZ="Europe/Istanbul")   # saat etiketi testi her makinede aynı olsun
        return subprocess.run(["node", *args], capture_output=True, text=True, timeout=60,
                              env=env)

    def test_app_js_syntax(self):
        result = self.run_node("--check", str(STATIC / "app.js"))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_pure_functions(self):
        result = self.run_node(str(JS_PURE_TEST), str(STATIC / "app.js"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_autostart_ui_behaviour_with_fake_dom(self):
        result = self.run_node(str(JS_AUTOSTART_TEST), str(STATIC / "app.js"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("otomatik başlatma arayüzü: tamam", result.stdout)

    def test_events_ui_behaviour_with_fake_dom(self):
        result = self.run_node(str(JS_EVENTS_TEST), str(STATIC / "app.js"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("olay listesi arayüzü: tamam", result.stdout)


if __name__ == "__main__":
    unittest.main()
