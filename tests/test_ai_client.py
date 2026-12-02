import http.client
import io
import json
import logging
import os
import socket
import tempfile
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest import mock

from aion2_ag_izleyici import ai_client
from aion2_ag_izleyici.ai_client import (
    DEFAULT_PROVIDERS,
    AttemptResult,
    ProviderConfig,
    call_provider,
    load_providers,
    parse_report_response,
    run_chain,
)

FAKE_KEY = "gsk_FAKEKEY1234567890secret"

_null_handler = logging.NullHandler()


def setUpModule():
    # Uyarılar testlerde stderr'e taşmasın (assertLogs kendi işleyicisini ekler).
    logging.getLogger("aion2_ag_izleyici").addHandler(_null_handler)


def tearDownModule():
    logging.getLogger("aion2_ag_izleyici").removeHandler(_null_handler)


def _cfg(name="groq", key=FAKE_KEY, timeout_s=60.0):
    return ProviderConfig(
        name=name,
        base_url="https://example.invalid/v1",
        model="model-x",
        api_key=key,
        timeout_s=timeout_s,
    )


class _FakeResponse:
    def __init__(self, body, status=200, headers=None):
        self._body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.status = status
        self.headers = headers or {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _ok_body(content="{}", tokens=(11, 7)):
    return {
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": tokens[0], "completion_tokens": tokens[1]},
    }


def _http_error(code, headers=None):
    msg = Message()
    for k, v in (headers or {}).items():
        msg[k] = v
    return urllib.error.HTTPError(
        "https://example.invalid/v1/chat/completions",
        code,
        "boom",
        msg,
        io.BytesIO(b'{"error": "x"}'),
    )


def _good_report(**over):
    data = {
        "genel_durum": "dikkat",
        "ozet": "Bağlantı genel olarak kararlı, iki kısa bozulma var.",
        "anlar": [
            {
                "an_id": "a1",
                "sebep": "ev_agi",
                "guven": "orta",
                "kanit": "Yönlendirici gecikmesi yükseldi.",
            }
        ],
        "gelistirme_notlari": [{"tur": "eksik_olcum", "metin": "Wi-Fi sinyali ölçülmüyor."}],
    }
    data.update(over)
    return data


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "ai.json"

    def _write(self, data, mode=0o600):
        self.path.write_text(data if isinstance(data, str) else json.dumps(data))
        os.chmod(self.path, mode)

    def test_missing_or_broken_config_yields_no_providers(self):
        self.assertEqual(load_providers(self.path), [])
        self._write("{bozuk json")
        with self.assertLogs("aion2_ag_izleyici", level="WARNING") as logs:
            self.assertEqual(load_providers(self.path), [])
        self.assertTrue(any("ai.json" in m for m in logs.output))
        self._write(["liste", "dict degil"])
        self.assertEqual(load_providers(self.path), [])
        self._write({"providers": "yanlis"})
        self.assertEqual(load_providers(self.path), [])
        self._write({"providers": []})
        self.assertEqual(load_providers(self.path), [])

    def test_non_utf8_config_yields_no_providers(self):
        self.path.write_bytes(b'{"providers": "\xff\xfe\x80"}')
        os.chmod(self.path, 0o600)
        with self.assertLogs("aion2_ag_izleyici", level="WARNING") as logs:
            self.assertEqual(load_providers(self.path), [])
        self.assertTrue(any("ai.json" in m for m in logs.output))

    def test_non_https_base_url_entries_are_skipped_with_warning(self):
        self._write(
            {
                "providers": [
                    {"name": "semasiz", "base_url": "api.groq.com/openai/v1",
                     "model": "m", "api_key": FAKE_KEY},
                    {"name": "http", "base_url": "http://x/v1",
                     "model": "m", "api_key": FAKE_KEY},
                    {"name": "iyi", "base_url": "https://x/v1",
                     "model": "m", "api_key": FAKE_KEY},
                ]
            }
        )
        with self.assertLogs("aion2_ag_izleyici", level="WARNING") as logs:
            got = load_providers(self.path)
        self.assertEqual([p.name for p in got], ["iyi"])
        text = "\n".join(logs.output)
        self.assertIn("semasiz", text)
        self.assertIn("http", text)
        self.assertNotIn(FAKE_KEY, text)
        self.assertNotIn("api.groq.com", text)

    def test_config_order_is_chain_order_and_keyless_entries_skipped(self):
        self._write(
            {
                "providers": [
                    {"name": "openrouter", "base_url": "https://o/v1", "model": "m2",
                     "api_key": "k2", "timeout_s": 30},
                    {"name": "groq", "base_url": "https://g/v1", "model": "m1",
                     "api_key": ""},
                    {"name": "bosluk", "base_url": "https://b/v1", "model": "m",
                     "api_key": "   "},
                    {"name": "anahtarsiz", "base_url": "https://a/v1", "model": "m"},
                    "bozuk-girdi",
                    {"name": "gemini", "base_url": "https://ge/v1", "model": "m3",
                     "api_key": "k3"},
                ]
            }
        )
        got = load_providers(self.path)
        self.assertEqual([p.name for p in got], ["openrouter", "gemini"])
        self.assertEqual(got[0].timeout_s, 30.0)
        self.assertEqual(got[1].timeout_s, 60.0)
        self.assertEqual(got[0].api_key, "k2")

    def test_wide_permissions_warn_without_leaking_key(self):
        entry = {"name": "groq", "base_url": "https://g/v1", "model": "m", "api_key": FAKE_KEY}
        self._write({"providers": [entry]}, mode=0o644)
        with self.assertLogs("aion2_ag_izleyici", level="WARNING") as logs:
            got = load_providers(self.path)
        self.assertEqual(len(got), 1)
        text = "\n".join(logs.output)
        self.assertIn("600", text)
        self.assertNotIn(FAKE_KEY, text)
        # 600 izinde uyarı yok.
        self._write({"providers": [entry]}, mode=0o600)
        with self.assertNoLogs("aion2_ag_izleyici", level="WARNING"):
            self.assertEqual(len(load_providers(self.path)), 1)

    def test_max_input_tokens_is_read_and_bad_values_ignored(self):
        base = {"base_url": "https://x/v1", "model": "m", "api_key": "k"}
        self._write({"providers": [
            dict(base, name="a", max_input_tokens=5000),
            dict(base, name="b"),
            dict(base, name="c", max_input_tokens=0),
            dict(base, name="d", max_input_tokens="5000"),
            dict(base, name="e", max_input_tokens=True),
            dict(base, name="f", max_input_tokens=12.5),
        ]})
        got = {p.name: p.max_input_tokens for p in load_providers(self.path)}
        self.assertEqual(got, {"a": 5000, "b": None, "c": None, "d": None, "e": None,
                               "f": None})

    def test_default_providers_template_has_no_keys(self):
        self.assertEqual(
            [d["name"] for d in DEFAULT_PROVIDERS], ["openrouter", "groq", "gemini"]
        )
        self.assertEqual(
            DEFAULT_PROVIDERS[0]["base_url"], "https://openrouter.ai/api/v1"
        )
        self.assertEqual(
            DEFAULT_PROVIDERS[1]["base_url"], "https://api.groq.com/openai/v1"
        )
        self.assertEqual(DEFAULT_PROVIDERS[1]["max_input_tokens"], 5000)
        self.assertEqual(
            DEFAULT_PROVIDERS[2]["base_url"],
            "https://generativelanguage.googleapis.com/v1beta/openai",
        )
        for d in DEFAULT_PROVIDERS:
            self.assertEqual(d["api_key"], "")
            self.assertTrue(d["model"])
        # Şablon, yüklenince anahtarsız olduğu için hiç servis vermez.
        self.path.write_text(json.dumps({"providers": DEFAULT_PROVIDERS}))
        os.chmod(self.path, 0o600)
        self.assertEqual(load_providers(self.path), [])


class CallProviderTests(unittest.TestCase):
    def test_request_shape_and_auth_header(self):
        seen = {}

        def opener(req, timeout=None):
            seen["req"] = req
            seen["timeout"] = timeout
            return _FakeResponse(_ok_body('{"a": 1}'))

        res = call_provider(_cfg(timeout_s=12.5), "SYS", "USR", opener=opener)
        req = seen["req"]
        self.assertEqual(req.full_url, "https://example.invalid/v1/chat/completions")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.get_header("Authorization"), f"Bearer {FAKE_KEY}")
        self.assertEqual(req.get_header("Content-type"), "application/json")
        self.assertEqual(seen["timeout"], 12.5)
        body = json.loads(req.data)
        self.assertEqual(
            body,
            {
                "model": "model-x",
                "messages": [
                    {"role": "system", "content": "SYS"},
                    {"role": "user", "content": "USR"},
                ],
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
            },
        )
        self.assertEqual(res.outcome, "ok")
        self.assertEqual(res.text, '{"a": 1}')
        self.assertEqual((res.tokens_in, res.tokens_out), (11, 7))
        self.assertIsInstance(res.duration_ms, int)

    def test_trailing_slash_in_base_url_is_tolerated(self):
        seen = {}

        def opener(req, timeout=None):
            seen["url"] = req.full_url
            return _FakeResponse(_ok_body())

        cfg = ProviderConfig("g", "https://example.invalid/v1/", "m", "k")
        call_provider(cfg, "s", "u", opener=opener)
        self.assertEqual(seen["url"], "https://example.invalid/v1/chat/completions")

    def test_429_is_quota_and_timeout_is_timeout(self):
        def raises(exc):
            def opener(req, timeout=None):
                raise exc

            return opener

        def run(exc):
            with self.assertLogs("aion2_ag_izleyici", level="WARNING"):
                return call_provider(_cfg(), "s", "u", opener=raises(exc))

        quota = run(_http_error(429, {"x-ratelimit-remaining-requests": "0"}))
        self.assertEqual(quota.outcome, "quota")
        self.assertIsNone(quota.text)
        self.assertEqual(quota.rate_info, {"x-ratelimit-remaining-requests": "0"})
        self.assertEqual(run(_http_error(500)).outcome, "http_error")
        self.assertEqual(run(_http_error(401)).outcome, "http_error")
        self.assertEqual(run(socket.timeout("timed out")).outcome, "timeout")
        self.assertEqual(
            run(urllib.error.URLError(socket.timeout("timed out"))).outcome, "timeout"
        )
        self.assertEqual(
            run(urllib.error.URLError(OSError("Name or service not known"))).outcome,
            "network",
        )
        self.assertEqual(run(ConnectionResetError("reset")).outcome, "network")
        self.assertEqual(run(http.client.IncompleteRead(b"ab", 10)).outcome, "network")
        self.assertEqual(run(http.client.BadStatusLine("junk")).outcome, "network")

    def test_incomplete_read_during_body_is_network(self):
        class _Dropping(_FakeResponse):
            def read(self):
                raise http.client.IncompleteRead(b"par")

        with self.assertLogs("aion2_ag_izleyici", level="WARNING"):
            res = call_provider(
                _cfg(), "s", "u", opener=lambda r, timeout=None: _Dropping({})
            )
        self.assertEqual(res.outcome, "network")

    def test_schemeless_base_url_is_http_error_not_exception(self):
        cfg = ProviderConfig("g", "example.invalid/v1", "m", FAKE_KEY)
        # Gerçek urlopen ile bile ValueError dışarı sızmaz (ağ erişimi yok: istek kurulamaz).
        with self.assertLogs("aion2_ag_izleyici", level="WARNING") as logs:
            res = call_provider(cfg, "s", "u")
        self.assertEqual(res.outcome, "http_error")
        self.assertNotIn(FAKE_KEY, "\n".join(logs.output))

    def test_redirect_is_not_followed_and_key_is_not_resent(self):
        import urllib.request
        import urllib.response
        seen = []

        class Redirecting(urllib.request.HTTPHandler):
            def http_open(self, req):
                seen.append((req.full_url, req.get_header("Authorization")))
                headers = Message()
                headers["Location"] = "http://other.invalid/v1/chat/completions"
                resp = urllib.response.addinfourl(io.BytesIO(b""), headers, req.full_url, 302)
                resp.msg = "Found"
                return resp

        fake = urllib.request.build_opener(ai_client._NoRedirectHandler, Redirecting)
        cfg = ProviderConfig("g", "http://example.invalid/v1", "m", FAKE_KEY)
        with mock.patch.object(ai_client, "_NO_REDIRECT_OPENER", fake), \
                self.assertLogs("aion2_ag_izleyici", level="WARNING") as logs:
            res = call_provider(cfg, "s", "u")
        self.assertEqual(res.outcome, "http_error")
        self.assertEqual(seen, [("http://example.invalid/v1/chat/completions",
                                 f"Bearer {FAKE_KEY}")])      # yalnız ilk istek; yönlendirme izlenmedi
        self.assertNotIn(FAKE_KEY, "\n".join(logs.output))

    def test_served_model_is_read_from_the_response(self):
        def call(extra):
            body = dict(_ok_body(), **extra)
            return call_provider(_cfg(), "s", "u", opener=lambda r, timeout=None: _FakeResponse(body))

        self.assertEqual(call({"model": " gercek/model-y "}).served_model, "gercek/model-y")
        for extra in ({}, {"model": ""}, {"model": "  "}, {"model": None}, {"model": 5},
                      {"model": ["x"]}):
            self.assertIsNone(call(extra).served_model, extra)
        # konumsal kurulum bozulmaz: varsayılan None
        self.assertIsNone(AttemptResult("ok", 1, "t", 1, 1, {}).served_model)

    def test_unusable_success_body_is_invalid(self):
        for body in (b"<html>", {"choices": []}, {"choices": [{"message": {}}]}, [1]):
            res = call_provider(
                _cfg(), "s", "u", opener=lambda r, timeout=None, b=body: _FakeResponse(b)
            )
            self.assertEqual(res.outcome, "invalid", body)
            self.assertIsNone(res.text)

    def test_rate_headers_collected(self):
        headers = {
            "Content-Type": "application/json",
            "X-RateLimit-Remaining-Requests": "14370",
            "x-ratelimit-reset-tokens": "7.66s",
            "Retry-After": "2",
        }
        res = call_provider(
            _cfg(), "s", "u", opener=lambda r, timeout=None: _FakeResponse(_ok_body(), headers=headers)
        )
        self.assertEqual(
            res.rate_info,
            {"x-ratelimit-remaining-requests": "14370", "x-ratelimit-reset-tokens": "7.66s"},
        )


class ParseTests(unittest.TestCase):
    def test_parse_report_response_variants(self):
        good = _good_report()
        raw = json.dumps(good, ensure_ascii=False)
        ids = {"a1", "a2"}
        self.assertEqual(parse_report_response(raw, ids), good)
        # Çitli.
        self.assertEqual(parse_report_response(f"```json\n{raw}\n```", ids), good)
        # Ön ve son metinli.
        self.assertEqual(parse_report_response(f"İşte rapor:\n{raw}\nUmarım yardımcı olur.", ids), good)
        # valid_ids verilmezse an süzülmez.
        self.assertEqual(parse_report_response(raw), good)
        # Bilinmeyen ek alanlar atılır (üst düzey, an ve not içinde).
        extra = _good_report(ekstra="x")
        extra["anlar"][0]["not"] = "y"
        extra["gelistirme_notlari"][0]["oncelik"] = 1
        self.assertEqual(parse_report_response(json.dumps(extra), ids), good)
        # Bilinmeyen an_id atılır.
        two = _good_report()
        two["anlar"].append(
            {"an_id": "uydurma", "sebep": "warp", "guven": "yuksek", "kanit": "k"}
        )
        self.assertEqual(parse_report_response(json.dumps(two), ids), good)
        self.assertEqual(
            parse_report_response(json.dumps(two), ids | {"uydurma"})["anlar"],
            two["anlar"],
        )

    def test_parse_report_response_rejects_bad_shapes(self):
        ids = {"a1"}

        def bad(data):
            text = data if isinstance(data, str) else json.dumps(data)
            with self.assertRaises(ValueError):
                parse_report_response(text, ids)

        bad("")
        bad("JSON yok")
        bad("{bozuk")
        bad("[1, 2]")
        for key in ("genel_durum", "ozet", "anlar", "gelistirme_notlari"):
            data = _good_report()
            del data[key]
            bad(data)
        bad(_good_report(genel_durum="harika"))
        bad(_good_report(ozet=""))
        bad(_good_report(ozet="   "))
        bad(_good_report(ozet="a" * 601))
        bad(_good_report(ozet=5))
        bad(_good_report(anlar="yok"))
        for field, value in (("sebep", "uzay"), ("guven", "kesin"), ("an_id", 3), ("kanit", None)):
            data = _good_report()
            data["anlar"][0][field] = value
            bad(data)
        data = _good_report()
        del data["anlar"][0]["kanit"]
        bad(data)
        bad(_good_report(anlar=["metin"]))
        data = _good_report()
        data["gelistirme_notlari"][0]["tur"] = "baska"
        bad(data)
        bad(_good_report(gelistirme_notlari=[{"tur": "diger"}]))
        # Sınırlar kabul edilir.
        self.assertEqual(
            len(parse_report_response(json.dumps(_good_report(ozet="a" * 600)), ids)["ozet"]),
            600,
        )


class ChainTests(unittest.TestCase):
    def _caller(self, results):
        calls = []

        def caller(cfg, system, user, opener=None):
            calls.append(cfg.name)
            return results[cfg.name]

        return caller, calls

    @staticmethod
    def _ok(text):
        return AttemptResult("ok", 5, text, 1, 2, {})

    @staticmethod
    def _fail(outcome):
        return AttemptResult(outcome, 5, None, None, None, {})

    def test_chain_falls_through_on_invalid(self):
        good = json.dumps(_good_report())
        caller, calls = self._caller(
            {
                "a": self._fail("quota"),
                "b": self._ok("bu JSON degil"),
                "c": self._ok(good),
                "d": self._ok(good),
            }
        )
        seen = []
        out = run_chain(
            [_cfg("a"), _cfg("b"), _cfg("c"), _cfg("d")],
            "S",
            "U",
            {"a1"},
            lambda cfg, res: seen.append((cfg.name, res.outcome)),
            caller=caller,
        )
        self.assertEqual(calls, ["a", "b", "c"])
        self.assertEqual(seen, [("a", "quota"), ("b", "invalid"), ("c", "ok")])
        cfg, report = out
        self.assertEqual(cfg.name, "c")
        self.assertEqual(report, _good_report())

    def test_invalid_attempt_keeps_text_and_tokens(self):
        caller, _ = self._caller({"a": self._ok("saçma")})
        seen = []
        run_chain([_cfg("a")], "S", "U", set(), lambda c, r: seen.append(r), caller=caller)
        self.assertEqual(seen[0].outcome, "invalid")
        self.assertEqual(seen[0].text, "saçma")
        self.assertEqual((seen[0].tokens_in, seen[0].tokens_out), (1, 2))

    def test_invalid_attempt_keeps_served_model(self):
        caller, _ = self._caller(
            {"a": AttemptResult("ok", 5, "saçma", 1, 2, {}, "gercek/model-y")})
        seen = []
        run_chain([_cfg("a")], "S", "U", set(), lambda c, r: seen.append(r), caller=caller)
        self.assertEqual(seen[0].outcome, "invalid")
        self.assertEqual(seen[0].served_model, "gercek/model-y")

    def test_chain_returns_none_when_all_fail(self):
        caller, calls = self._caller(
            {"a": self._fail("timeout"), "b": self._ok("{}")}
        )
        seen = []
        out = run_chain(
            [_cfg("a"), _cfg("b")], "S", "U", {"a1"},
            lambda cfg, res: seen.append(res.outcome), caller=caller,
        )
        self.assertIsNone(out)
        self.assertEqual(calls, ["a", "b"])
        self.assertEqual(seen, ["timeout", "invalid"])
        self.assertIsNone(run_chain([], "S", "U", set(), lambda c, r: None, caller=caller))


    def test_prepare_gives_each_provider_its_own_content_and_ids(self):
        report = _good_report()
        caller_seen = {}

        def caller(cfg, system, user, opener=None):
            caller_seen[cfg.name] = user
            if cfg.name == "a":
                return self._fail("http_error")
            return self._ok(json.dumps(report))

        def prepare(cfg):
            return ("KISA" if cfg.name == "b" else "TAM"), {"a1"}

        cfg, got = run_chain([_cfg("a"), _cfg("b")], "S", "YOK-SAYILIR", set(),
                             lambda c, r: None, caller=caller, prepare=prepare)
        self.assertEqual(caller_seen, {"a": "TAM", "b": "KISA"})
        self.assertEqual(cfg.name, "b")
        self.assertEqual(got, report)

    def test_prepare_ids_are_used_for_validation(self):
        caller, _ = self._caller({"a": self._ok(json.dumps(_good_report()))})
        _, kept = run_chain([_cfg("a")], "S", "U", set(), lambda c, r: None,
                            caller=caller, prepare=lambda cfg: ("U", {"a1"}))
        self.assertEqual([m["an_id"] for m in kept["anlar"]], ["a1"])
        caller, _ = self._caller({"a": self._ok(json.dumps(_good_report()))})
        _, dropped = run_chain([_cfg("a")], "S", "U", {"a1"}, lambda c, r: None,
                               caller=caller, prepare=lambda cfg: ("U", {"baska"}))
        self.assertEqual(dropped["anlar"], [])  # kısa içerikte olmayan an kimliği atılır


    def test_prepare_none_or_error_skips_provider(self):
        caller, calls = self._caller({"a": self._ok("x"), "b": self._ok("x"),
                                      "c": self._ok(json.dumps(_good_report()))})

        def prepare(cfg):
            if cfg.name == "a":
                return None
            if cfg.name == "b":
                raise KeyError("anlar")
            return "U", {"a1"}

        with self.assertLogs("aion2_ag_izleyici", level="WARNING"):
            cfg, _ = run_chain([_cfg("a"), _cfg("b"), _cfg("c")], "S", "U", set(),
                               lambda c, r: None, caller=caller, prepare=prepare)
        self.assertEqual(calls, ["c"])
        self.assertEqual(cfg.name, "c")


class SecretTests(unittest.TestCase):
    def test_key_never_in_repr_or_logs(self):
        cfg = _cfg()
        self.assertNotIn(FAKE_KEY, repr(cfg))
        self.assertNotIn(FAKE_KEY, str(cfg))
        res = AttemptResult("ok", 1, "t", 1, 1, {})
        self.assertNotIn(FAKE_KEY, repr(res))

        errors = [
            _http_error(401),
            urllib.error.URLError(f"tunnel failed Authorization: Bearer {FAKE_KEY}"),
            socket.timeout(f"timed out {FAKE_KEY}"),
            ConnectionResetError(f"reset by peer {FAKE_KEY}"),
        ]
        for exc in errors:
            def opener(req, timeout=None, exc=exc):
                raise exc

            with self.assertLogs("aion2_ag_izleyici", level="DEBUG") as logs:
                logging.getLogger("aion2_ag_izleyici").debug("sentinel")
                res = call_provider(cfg, "s", "u", opener=opener)
            self.assertNotEqual(res.outcome, "ok")
            self.assertNotIn(FAKE_KEY, "\n".join(logs.output))
            self.assertNotIn(FAKE_KEY, repr(res))

    def test_system_prompt_mentions_required_rules(self):
        p = ai_client.SYSTEM_PROMPT
        for needle in ("belirsiz", "dusuk", "JSON", "eksik_olcum", "yanlis_alarm", "sinir_onerisi"):
            self.assertIn(needle, p)
        for enum in ("iyi", "dikkat", "kotu", "ev_agi", "internet_saglayici", "warp",
                     "oyun_sunucusu_yolu", "bilgisayar", "orta", "yuksek"):
            self.assertIn(enum, p)

    def test_system_prompt_explains_payload_fields_and_layers(self):
        from aion2_ag_izleyici.thresholds import LAYER_THRESHOLDS
        p = ai_client.SYSTEM_PROMPT
        layers = {layer for layer, _metric in LAYER_THRESHOLDS} | {"yan", "akis", "tani"}
        for name in sorted(layers):
            self.assertIn(f'\"{name}\"', p, name)
        for field_name in ("yan_sicramalar", "ana_baglanti", "genel_durum_kurali", "silence_ms",
                           "disk_busy_pct", "connected", "tcp_stall_udp_ok", "main_reconnect",
                           "internet_tek_hedef", "diger_hedefler", "diger_hedef=",
                           "gecis_sirasinda", "frankfurt", "turkiye"):
            self.assertIn(field_name, p, field_name)
        self.assertIn("Write all text fields in English", p)

    def test_system_prompt_explains_reconnect_end_and_unmeasured_side_spikes(self):
        p = ai_client.SYSTEM_PROMPT
        self.assertIn("ana_olcum_yok", p)
        self.assertIn("yeniden_baglanti", p)
        self.assertIn("sonu=yeniden_baglanti", p)

    def test_system_prompt_says_sleep_is_not_a_network_fault(self):
        p = ai_client.SYSTEM_PROMPT
        self.assertIn('"uyku"', p)
        self.assertIn("not a network fault", p)

    def test_system_prompt_has_reliability_rules(self):
        p = ai_client.SYSTEM_PROMPT
        self.assertIn('"ana_baglanti_degisimi"', p)
        self.assertIn("Use only numbers that appear in the summary", p)
        self.assertIn("is not a cause of lag by itself", p)
        self.assertIn('never use "oyun_sunucusu_yolu" for "route" moments', p)
        self.assertEqual(p.count("not a network fault"), 1)      # uyku cümlesi tekrar edilmez

    def test_system_prompt_limits_causes_to_moments(self):
        self.assertIn('Only the moments in "anlar" and "tek_satir_anlar" can be causes; values '
                      'below the yellow threshold are normal and must not be named as a possible '
                      'cause of freezes. Say that two moments happened together only if their '
                      'times overlap.', ai_client.SYSTEM_PROMPT)


CHECK_PAYLOAD = {
    "saat": "2026-11-22T18:00:00+03:00",
    "anlar": [{"an_id": "a1", "katman": "host", "seviye": "sari", "metrik": "disk_busy_pct",
               "en_kotu": 80.6},
              {"an_id": "a2", "katman": "host", "seviye": "kirmizi", "metrik": "cpu_psi"},
              {"an_id": "a5", "katman": "route", "seviye": "kirmizi", "metrik": "hop_loss_pct"}],
    "tek_satir_anlar": ["a3 uyari route frankfurt hop_increase_ms sari 18:11:11 12sn en_kotu=45.0",
                        "a4 tani tani lan_down kirmizi 18:11:11 2436sn"],
    "ozet": {"main": {"silence_ms": {"en_kotu": 75, "ortanca": 0},
                      "latency_ms": {"en_kotu": 41.6}},
             "akis": {"lastsnd_ms": {"en_kotu": 2770}}},
    "son_24_saat": {"katman_ortancalari": {},
                    "onceki_raporlar": [{"saat": "x", "genel_durum": "iyi",
                                         "ozet": "Silence reached 34 s."}]},
}


def _response(moments=(), ozet="Quiet hour.", notes=()):
    return {"genel_durum": "dikkat", "ozet": ozet,
            "anlar": [dict(an_id=i, sebep=s, guven=g, kanit="x") for i, s, g in moments],
            "gelistirme_notlari": [{"tur": "diger", "metin": t} for t in notes]}


class PayloadChecksTest(unittest.TestCase):
    """Cevap doğrulandıktan sonra içerikle karşılaştırma (3b, 3c)."""

    def check(self, response, payload=CHECK_PAYLOAD):
        return ai_client.apply_payload_checks(response, payload)

    def moments(self, response):
        return {m["an_id"]: (m["sebep"], m["guven"]) for m in response["anlar"]}

    def test_yellow_minor_layer_confidence_drops_to_low(self):
        got = self.check(_response([("a1", "bilgisayar", "yuksek"), ("a3", "ev_agi", "orta")]))
        self.assertEqual(self.moments(got), {"a1": ("bilgisayar", "dusuk"),
                                             "a3": ("ev_agi", "dusuk")})   # a3 tek satırdan
        for moment in got["anlar"]:
            with self.subTest(an_id=moment["an_id"]):
                self.assertEqual(len(moment["duzeltme"]), 1)
                self.assertTrue(moment["duzeltme"][0])

    def test_uncorrected_moment_has_no_correction_field(self):
        got = self.check(_response([("a2", "bilgisayar", "yuksek")]))
        self.assertNotIn("duzeltme", got["anlar"][0])

    # --- sebep tutarlılığı (katman ve zaman) ---

    TIMED_PAYLOAD = {
        "saat": "2026-11-24T17:00:00+03:00",
        "anlar": [{"an_id": "a1", "kaynak": "uyari", "katman": "main", "metrik": "silence_ms",
                   "seviye": "kirmizi", "baslangic": "2026-11-24T17:09:14+03:00", "sure_sn": 18,
                   "en_kotu": 17682}],
        "tek_satir_anlar": ["a2 uyari host disk_busy_pct kirmizi 17:29:02 12sn en_kotu=96.3"],
    }

    def test_computer_cause_without_overlapping_host_moment_is_unknown(self):
        got = self.check(_response([("a1", "bilgisayar", "yuksek"), ("a2", "bilgisayar", "yuksek")]),
                         self.TIMED_PAYLOAD)
        self.assertEqual(self.moments(got), {"a1": ("belirsiz", "dusuk"),
                                             "a2": ("bilgisayar", "yuksek")})
        self.assertEqual(got["anlar"][0]["duzeltme"], ["aynı anda bilgisayar anı yok"])
        self.assertNotIn("duzeltme", got["anlar"][1])

    def test_computer_cause_with_overlapping_host_moment_is_kept(self):
        payload = dict(self.TIMED_PAYLOAD, tek_satir_anlar=[
            "a2 uyari host disk_busy_pct kirmizi 17:09:20 12sn en_kotu=96.3"])
        response = _response([("a1", "bilgisayar", "yuksek")])
        got = self.check(response, payload)
        self.assertEqual(self.moments(got), {"a1": ("bilgisayar", "yuksek")})
        self.assertNotIn("duzeltme", got["anlar"][0])

    def test_overlap_margin_is_ten_seconds(self):
        self.assertEqual(ai_client.CAUSE_OVERLAP_MARGIN_S, 10)
        # a1 17:09:14-17:09:32; host 17:09:42'de başlarsa kenar payı içinde, 17:09:43'te dışında
        for start, kept in (("17:09:42", True), ("17:09:43", False)):
            payload = dict(self.TIMED_PAYLOAD, tek_satir_anlar=[
                f"a2 uyari nic eth0 rx_errors kirmizi {start} 5sn"])
            got = self.check(_response([("a1", "bilgisayar", "orta")]), payload)
            with self.subTest(start=start):
                self.assertEqual(got["anlar"][0]["sebep"] == "bilgisayar", kept)

    def test_truncated_moment_list_leaves_computer_cause_alone(self):
        # MAX_MOMENTS kesiminde kısa host/nic anları düşmüş olabilir: "aynı anda bilgisayar
        # anı yok" kararı verilemez.
        response = _response([("a1", "bilgisayar", "yuksek")])
        cut = dict(self.TIMED_PAYLOAD, toplam_an=35)
        got = self.check(response, cut)
        self.assertEqual(self.moments(got), {"a1": ("bilgisayar", "yuksek")})
        self.assertNotIn("duzeltme", got["anlar"][0])
        whole = dict(self.TIMED_PAYLOAD, toplam_an=2)        # listelenen an sayısına eşit
        got = self.check(response, whole)
        self.assertEqual(self.moments(got), {"a1": ("belirsiz", "dusuk")})
        self.assertEqual(got["anlar"][0]["duzeltme"], ["aynı anda bilgisayar anı yok"])

    def test_shortened_payload_keeps_total_and_leaves_computer_cause_alone(self):
        # Kısa biçime inerken sondaki satırlar atılır; çakışan host satırı düşse bile
        # toplam_an taşındığı için zaman kuralı karar vermez.
        from aion2_ag_izleyici import report_payload
        lines = [f"a{i} uyari main silence_ms kirmizi 17:{10 + i:02d}:00 20sn en_kotu=999 "
                 "ek_bilgi_dolgu_metni_xxxxxxxxxxxxxxxx" for i in range(1, 30)]
        lines.append("a30 uyari host disk_busy_pct kirmizi 17:11:05 12sn")   # a1 ile çakışır
        full = {"saat": "2026-11-24T17:00:00+03:00", "oyun_acik_dk": 60, "ozet": {},
                "anlar": [], "tek_satir_anlar": lines, "toplam_an": 30,
                "son_24_saat": {"onceki_raporlar": []}}
        response = _response([("a1", "bilgisayar", "yuksek")])
        self.assertEqual(self.check(response, full), response)
        short = report_payload.fit_payload(full, report_payload.estimate_tokens(full) - 40)
        self.assertTrue(short.get("kisaltildi"))
        self.assertFalse(any(line.startswith("a30 ") for line in short["tek_satir_anlar"]))
        self.assertEqual(short.get("toplam_an"), 30)
        self.assertEqual(self.check(response, short), response)

    def test_route_computer_cause_is_unknown(self):
        got = self.check(_response([("a5", "bilgisayar", "yuksek")]))
        self.assertEqual(self.moments(got), {"a5": ("belirsiz", "dusuk")})
        self.assertEqual(got["anlar"][0]["duzeltme"],
                         ["yol takibi bilgisayara bağlanamaz, güven düşürüldü"])

    def test_host_cause_outside_computer_is_unknown(self):
        got = self.check(_response([("a2", "ev_agi", "orta"), ("a1", "belirsiz", "dusuk")]))
        self.assertEqual(self.moments(got), {"a2": ("belirsiz", "dusuk"),
                                             "a1": ("belirsiz", "dusuk")})
        self.assertEqual(got["anlar"][0]["duzeltme"],
                         ["bilgisayar ve ağ kartı anları yalnız bilgisayara bağlanabilir, "
                          "güven düşürüldü"])
        self.assertNotIn("duzeltme", got["anlar"][1])

    def test_unknown_cause_with_low_confidence_keeps_note_plain(self):
        got = self.check(_response([("a5", "bilgisayar", "dusuk")]))
        self.assertEqual(self.moments(got), {"a5": ("belirsiz", "dusuk")})
        self.assertEqual(got["anlar"][0]["duzeltme"], ["yol takibi bilgisayara bağlanamaz"])

    def test_cause_check_across_midnight(self):
        payload = {"saat": "2026-11-24T00:00:00+03:00",
                   "tek_satir_anlar": ["a1 uyari main silence_ms kirmizi 23:59:55 10sn",
                                       "a2 uyari host disk_busy_pct kirmizi 00:00:02 12sn"]}
        response = _response([("a1", "bilgisayar", "yuksek")])
        got = self.check(response, payload)
        self.assertEqual(got, response)
        # hedefli satır ve son eklerle de aynı
        payload["tek_satir_anlar"][1] = "a2 uyari host gpu gpu_temp_c kirmizi 00:00:02 12sn en_kotu=90"
        self.assertEqual(self.check(response, payload), response)

    def test_cause_check_on_short_payload(self):
        payload = {"saat": "2026-11-24T17:00:00+03:00", "kisaltildi": True,
                   "tek_satir_anlar": ["a1 uyari main silence_ms kirmizi 17:09:14 18sn "
                                       "en_kotu=17682 sonu=yeniden_baglanti",
                                       "a2 uyari host disk_busy_pct kirmizi 17:29:02 12sn"]}
        got = self.check(_response([("a1", "bilgisayar", "yuksek")]), payload)
        self.assertEqual(self.moments(got), {"a1": ("belirsiz", "dusuk")})

    def test_computer_cause_without_any_host_moment_is_unknown(self):
        payload = {"saat": "2026-11-24T17:00:00+03:00",
                   "tek_satir_anlar": ["a1 uyari yan yan_1 latency_ms kirmizi 17:09:14 18sn"]}
        got = self.check(_response([("a1", "bilgisayar", "orta")]), payload)
        self.assertEqual(self.moments(got), {"a1": ("belirsiz", "dusuk")})

    def test_unresolved_times_leave_computer_cause_alone(self):
        response = _response([("a1", "bilgisayar", "yuksek")])
        no_clock = {"tek_satir_anlar": ["a1 uyari main silence_ms kirmizi 17:09:14 18sn"]}
        self.assertEqual(self.check(response, no_clock), response)           # saat yok
        untimed_host = dict(self.TIMED_PAYLOAD, tek_satir_anlar=[],
                            anlar=self.TIMED_PAYLOAD["anlar"] + [
                                {"an_id": "a2", "katman": "host", "seviye": "kirmizi"}])
        self.assertEqual(self.check(response, untimed_host), response)       # aday zamansız

    def test_empty_or_missing_moments_do_not_fail(self):
        response = _response([("a1", "bilgisayar", "yuksek")])
        for payload in ({"saat": "2026-11-24T17:00:00+03:00", "anlar": []}, {}, None,
                        {"saat": "bozuk", "tek_satir_anlar": ["a1 uyari main"]}):
            with self.subTest(payload=payload):
                self.assertEqual(self.check(response, payload)["anlar"], response["anlar"])

    def test_red_minor_layer_and_low_confidence_stay(self):
        got = self.check(_response([("a2", "bilgisayar", "yuksek"), ("a1", "bilgisayar", "dusuk"),
                                    ("a4", "ev_agi", "yuksek")]))
        self.assertEqual(self.moments(got), {"a2": ("bilgisayar", "yuksek"),
                                             "a1": ("bilgisayar", "dusuk"),
                                             "a4": ("ev_agi", "yuksek")})

    def test_route_moment_never_blames_game_server_path(self):
        got = self.check(_response([("a5", "oyun_sunucusu_yolu", "yuksek"),
                                    ("a3", "oyun_sunucusu_yolu", "orta")]))
        self.assertEqual(self.moments(got), {"a5": ("belirsiz", "dusuk"),
                                             "a3": ("belirsiz", "dusuk")})
        self.assertEqual(got["anlar"][0]["duzeltme"],
                         ["yol takibi referans sitelere gider, oyun sunucusu yoluna "
                          "bağlanamaz, güven düşürüldü"])
        self.assertEqual(len(got["anlar"][1]["duzeltme"]), 2)   # sarı not + sebep notu

    def test_unknown_moment_id_is_untouched(self):
        response = _response([("a9", "oyun_sunucusu_yolu", "yuksek")])
        self.assertEqual(self.check(response), response)
        self.assertEqual(self.check(response, payload={"anlar": []}), response)

    def test_input_is_not_modified(self):
        response = _response([("a1", "bilgisayar", "yuksek")], ozet="Silence 34 s.")
        frozen = json.dumps(response, sort_keys=True)
        self.check(response)
        self.assertEqual(json.dumps(response, sort_keys=True), frozen)

    def test_acceptance_examples(self):
        got = self.check(_response(ozet="Main silence reached 34 s."))
        self.assertEqual(got["dogrulanmayan_sayilar"], [34])      # içerikte en kötü 75
        for text in ("A 2.8 s gap on the flow.", "A 2,8 s gap on the flow.",
                     "Latency peaked at 42 ms.", "Disk busy 80.6% for 12 s."):
            with self.subTest(text=text):
                self.assertNotIn("dogrulanmayan_sayilar", self.check(_response(ozet=text)))

    def unverified(self, text, payload=CHECK_PAYLOAD):
        return self.check(_response(ozet=text), payload).get("dogrulanmayan_sayilar", [])

    def test_seconds_to_ms_conversion_follows_units(self):
        self.assertEqual(self.unverified("2770 ms gap.", {"uyku": {"donemler": [{"sure_sn": 2.77}]}}),
                         [])                                      # saniye havuzunun x1000'i
        self.assertEqual(self.unverified("2.8 s gap.", {"x": {"lastsnd_ms": 2770}}), [])
        # birimsiz sayıya dönüşüm uygulanmaz; birimsiz anahtar ms/s havuzuna girmez
        self.assertEqual(self.unverified("2770 gap.", {"x": 2.77}), [2770])
        self.assertEqual(self.unverified("2770 ms gap.", {"x": 2.77}), [2770])

    def test_realistic_payload_ms_value_written_as_seconds_is_flagged(self):
        # pencere örneklerinde 1-100 arası pek çok değer var; 34 bunlardan birine birimsiz eşleşir
        window = [{"t": t, "main": {"latency_ms": 20.0 + i, "silence_ms": 34.0 if t == 0 else 9.0,
                                    "jitter_ms": 1.5 + i},
                   "host": {"cpu_psi": 3.0 + i, "disk_busy_pct": 5.0 * i, "gpu_temp_c": 55.0},
                   "akis": {"in_bps": 120_000.0, "out_bps": 35_520.0, "minrtt_ms": 18.0}}
                  for i, t in enumerate(range(-60, 60, 10))]
        payload = {"saat": "2026-11-22T15:00:00+03:00", "oyun_acik_dk": 58,
                   "ozet": {"main": {"silence_ms": {"ortanca": 0.0, "p95": 9.0, "en_kotu": 75,
                                                    "sari_yuzde": 0.0, "kirmizi_yuzde": 0.0,
                                                    "ornek": 3400}}},
                   "anlar": [{"an_id": "a1", "kaynak": "uyari", "katman": "main",
                              "metrik": "latency_ms", "seviye": "sari",
                              "baslangic": "2026-11-22T15:10:00+03:00", "sure_sn": 15,
                              "en_kotu": 95.0, "pencere": window}],
                   "tek_satir_anlar": ["a2 uyari host bilgisayar disk_busy_pct sari 15:20:00 "
                                       "12sn en_kotu=80.6"],
                   "uyku": {"sure_dk": 0, "donemler": []}}
        self.assertEqual(self.unverified("Silence reached 34 s.", payload), [34])
        for text in ("Silence peaked at 34 ms.", "A value of 34.", "Silence peaked at 75 ms.",
                     "The moment lasted 15 sn.", "Lasted 15 seconds.", "Disk busy 80.6%.",
                     "Game open for 58 min.", "Busy for 12 s."):
            with self.subTest(text=text):
                self.assertEqual(self.unverified(text, payload), [])
        self.assertEqual(self.unverified("Disk busy 80.6 ms.", payload), [80.6])  # % ms değil
        self.assertEqual(self.unverified("Latency 95%.", payload), [95])

    def test_thousands_separator(self):
        self.assertEqual(ai_client.numbers_in("1,500 and 2,436 and 2.770; 2,8 and 2.8; 1,2345"),
                         [1500.0, 2436.0, 2770.0, 2.8, 2.8, 1.2345])
        self.assertEqual(self.unverified("lan_down lasted 2,436 s."), [])

    def test_minutes_use_seconds_pool(self):
        payload = {"tek_satir_anlar": ["a4 tani tani lan_down kirmizi 18:11:11 2436sn"]}
        self.assertEqual(self.unverified("Down for about 40.6 minutes.", payload), [])
        self.assertEqual(self.unverified("Down for about 25 min.", payload), [25])

    def test_zero_in_payload_does_not_verify_small_numbers(self):
        self.assertEqual(self.check(_response(ozet="34 s."), {"x": 0, "y": 0.0})
                         ["dogrulanmayan_sayilar"], [34])

    def test_clock_times_moment_ids_and_iso_dates_are_not_numbers(self):
        text = ("At 18:11:11 and 18:05 moment a12 and a3 started, on 2026-11-22T18:11:11+03:00 "
                "and 2026-11-22.")
        self.assertEqual(ai_client.numbers_in(text), [])
        self.assertNotIn("dogrulanmayan_sayilar", self.check(_response(ozet=text)))
        self.assertEqual(ai_client.numbers_in("loss 18% and %2,5, then 3.75."),
                         [18.0, 2.5, 3.75])

    def test_evidence_and_notes_are_checked_and_list_is_unique_in_order(self):
        response = _response([("a4", "ev_agi", "yuksek")], ozet="Silence 34 s, then 99 s.",
                             notes=["Gap of 34 s again; 500 samples."])
        response["anlar"][0]["kanit"] = "Home network down for 2436 s and 7 s."
        got = self.check(response)
        self.assertEqual(got["dogrulanmayan_sayilar"], [34, 99, 7, 500])

    def test_previous_report_summaries_do_not_verify_numbers(self):
        self.assertEqual(self.check(_response(ozet="Silence 34 s."))["dogrulanmayan_sayilar"],
                         [34])

    def test_field_absent_when_everything_is_verified(self):
        got = self.check(_response(ozet="Silence peaked at 75 ms; lan_down lasted 2436 s."))
        self.assertNotIn("dogrulanmayan_sayilar", got)


if __name__ == "__main__":
    unittest.main()


# --- içerikle çelişki denetimi ve eksik an doldurma (2026-12-02 rapor incelemesi) -----------

CLOSED_PAYLOAD = {
    "saat": "2026-11-30T02:00:00+03:00", "oyun_acik_dk": 0,
    "anlar": [{"an_id": "a1", "katman": "route", "seviye": "sari", "metrik": "hop_increase_ms",
               "baslangic": "2026-11-30T02:14:39+03:00", "sure_sn": 303, "en_kotu": 39.1}],
    "tek_satir_anlar": [],
    "ozet": {"router": {"latency_ms": {"ortanca": 0.4}}},
    "son_24_saat": {"katman_ortancalari": {}, "onceki_raporlar": []},
}

OPEN_PAYLOAD = {
    "saat": "2026-11-28T17:00:00+03:00", "oyun_acik_dk": 58,
    "anlar": [{"an_id": "a1", "katman": "internet", "seviye": "kirmizi", "metrik": "latency_ms",
               "baslangic": "2026-11-28T17:36:53+03:00", "sure_sn": 2, "en_kotu": 1873.9,
               "diger_hedefler": "etkilendi"},
              {"an_id": "a2", "katman": "host", "seviye": "sari", "metrik": "disk_busy_pct",
               "baslangic": "2026-11-28T17:40:00+03:00", "sure_sn": 12, "en_kotu": 87.5}],
    "tek_satir_anlar": ["a3 uyari internet internet_1 latency_ms kirmizi 17:36:53 2sn "
                        "en_kotu=1332.1 diger_hedef=etkilendi"],
    "ozet": {"main": {"silence_ms": {"en_kotu": 73.0, "p95": 50.0}}},
    "son_24_saat": {"katman_ortancalari": {}, "onceki_raporlar": []},
}


def _resp(ozet="Overall good.", moments=(), notes=()):
    return {"genel_durum": "iyi", "ozet": ozet,
            "anlar": [dict(an_id=i, sebep="belirsiz", guven="dusuk", kanit=k) for i, k in moments],
            "gelistirme_notlari": [{"tur": "diger", "metin": t} for t in notes]}


class ContentProblemsTest(unittest.TestCase):
    def test_clean_response_has_no_problems(self):
        r = _resp("Main connection stable, no freezes were recorded; disk spike did not cause "
                  "freezes.", [("a1", "Discord and Cloudflare degraded together.")])
        self.assertEqual(ai_client.content_problems(r, OPEN_PAYLOAD), [])

    def test_unit_confusion_number_is_a_problem(self):
        r = _resp("Main silence reached 50 s.")
        self.assertEqual(ai_client.content_problems(r, OPEN_PAYLOAD),
                         ["içerikte olmayan sayılar: 50"])

    def test_freeze_claim_without_main_issue_is_a_problem(self):
        r = _resp("Occasional disk-busy spikes on the computer cause brief freezes.")
        self.assertEqual(ai_client.content_problems(r, OPEN_PAYLOAD),
                         ["ana bağlantı sorunu yokken donma iddiası"])

    def test_negated_freeze_mentions_pass(self):
        for text in ("No evidence points to home network, ISP or computer issues causing freezes.",
                     "No freeze-causing moments were recorded.",
                     "The cause of perceived freezes cannot be identified."):
            self.assertEqual(ai_client.content_problems(_resp(text), OPEN_PAYLOAD), [], text)

    def test_freeze_claim_allowed_when_main_was_degraded(self):
        payload = {**OPEN_PAYLOAD, "tek_satir_anlar": OPEN_PAYLOAD["tek_satir_anlar"] + [
            "a4 uyari main ana silence_ms kirmizi 17:36:53 4sn en_kotu=3200.0"]}
        r = _resp("The game froze for 4 s while internet targets degraded.")
        self.assertEqual(ai_client.content_problems(r, payload), [])

    def test_main_described_while_game_closed_is_a_problem(self):
        r = _resp("Main connection stable with zero loss; router normal.")
        self.assertEqual(ai_client.content_problems(r, CLOSED_PAYLOAD),
                         ["oyun kapalıyken ana bağlantı anlatılıyor"])

    def test_saying_main_was_not_measured_passes(self):
        r = _resp("The game was not running, so the main connection was not measured.")
        self.assertEqual(ai_client.content_problems(r, CLOSED_PAYLOAD), [])

    def test_isolated_claim_on_affected_internet_moment_is_a_problem(self):
        r = _resp("A short internet spike.",
                  [("a1", "Latency spike on internet_3 with other internet targets normal."),
                   ("a3", "Isolated target issue.")])
        self.assertEqual(ai_client.content_problems(r, OPEN_PAYLOAD), [
            "a1: diğer hedefler de bozulmuşken tek hedef deniyor",
            "a3: diğer hedefler de bozulmuşken tek hedef deniyor"])


class FillMissingMomentsTest(unittest.TestCase):
    def test_missing_moments_are_added_as_unknown_in_id_order(self):
        r = _resp(moments=[("a2", "Disk was busy.")])
        out = ai_client.fill_missing_moments(r, OPEN_PAYLOAD)
        self.assertEqual([m["an_id"] for m in out["anlar"]], ["a1", "a2", "a3"])
        self.assertEqual(out["anlar"][0], {"an_id": "a1", "sebep": "belirsiz", "guven": "dusuk",
                                           "kanit": ai_client.MISSING_MOMENT_TEXT,
                                           "duzeltme": [ai_client.MISSING_MOMENT_NOTE]})
        self.assertEqual(out["anlar"][1]["kanit"], "Disk was busy.")
        self.assertEqual(len(r["anlar"]), 1)                 # girdi değişmez

    def test_complete_response_is_returned_unchanged(self):
        r = _resp(moments=[("a1", "x"), ("a2", "y"), ("a3", "z")])
        self.assertIs(ai_client.fill_missing_moments(r, OPEN_PAYLOAD), r)


class ChainCheckTest(unittest.TestCase):
    def _caller(self, texts):
        def caller(cfg, system, user, opener=None):
            return AttemptResult("ok", 5, texts[cfg.name], 1, 2, {})
        return caller

    def test_rejected_answer_moves_to_next_provider(self):
        bad, good = _good_report(ozet="bad"), _good_report(ozet="good")
        seen = []
        out = run_chain([_cfg("a"), _cfg("b")], "S", "U", {"a1"},
                        lambda c, r: seen.append((c.name, r.outcome)),
                        caller=self._caller({"a": json.dumps(bad), "b": json.dumps(good)}),
                        check=lambda rep: ["çelişki"] if rep["ozet"] == "bad" else [])
        self.assertEqual(seen, [("a", "rejected"), ("b", "ok")])
        self.assertEqual(out[0].name, "b")
        self.assertNotIn("icerik_sorunlari", out[1])

    def test_first_rejected_answer_is_kept_when_none_is_clean(self):
        seen = []
        out = run_chain([_cfg("a"), _cfg("b")], "S", "U", {"a1"},
                        lambda c, r: seen.append((c.name, r.outcome)),
                        caller=self._caller({"a": json.dumps(_good_report(ozet="one")),
                                             "b": json.dumps(_good_report(ozet="two"))}),
                        check=lambda rep: ["çelişki " + rep["ozet"]])
        self.assertEqual(seen, [("a", "rejected"), ("b", "rejected")])
        cfg, report = out
        self.assertEqual((cfg.name, report["ozet"], report["icerik_sorunlari"]),
                         ("a", "one", ["çelişki one"]))

    def test_failing_check_accepts_the_answer(self):
        def boom(rep):
            raise RuntimeError("x")
        with self.assertLogs("aion2_ag_izleyici", level="WARNING"):
            out = run_chain([_cfg("a")], "S", "U", {"a1"}, lambda c, r: None,
                            caller=self._caller({"a": json.dumps(_good_report())}), check=boom)
        self.assertNotIn("icerik_sorunlari", out[1])


class RealReportCheckTest(unittest.TestCase):
    """Kalıplar gerçek raporlardan alınmış metinlerle (2026-11-24..12-02)."""

    def test_real_false_claims_are_caught(self):
        cases = [
            "High disk_busy_pct (up to 87.5%) aligns with main connection silence indicating "
            "computer pressure; occasional disk-busy spikes coincide with freezes.",
            "Overall connection appears stable; main freeze episodes occurred but were not "
            "accompanied by network degradation.",
        ]
        for text in cases:
            self.assertIn("ana bağlantı sorunu yokken donma iddiası",
                          ai_client.content_problems(_resp(text), OPEN_PAYLOAD), text)


class ContentProblemsFalsePositiveTest(unittest.TestCase):
    """Denetim incelemesinde (2026-12-02) bulunan, doğru cevabı reddeden ifadeler."""

    def test_correct_sentences_pass(self):
        for text in ("A tcp_stall_udp_ok diagnosis was seen while WARP was connected.",
                     "Install packet capture to see more.",
                     "Freezes: none recorded.", "The hour was freeze-free.",
                     "Zero freezes were measured.",
                     "If freezes were felt, the cause is unknown."):
            self.assertEqual(ai_client.content_problems(_resp(text), OPEN_PAYLOAD), [], text)
        r = _resp("x", [("a1", "Not isolated: other internet targets were affected too.")])
        self.assertEqual(ai_client.content_problems(r, OPEN_PAYLOAD), [])
        for text in ("The main finding is a route warning.",
                     "The game wasn't running, so the main connection data is unavailable."):
            self.assertEqual(ai_client.content_problems(_resp(text), CLOSED_PAYLOAD), [], text)

    def test_contrast_word_cancels_earlier_negation(self):
        for text in ("Router had no loss, but disk spikes caused freezes.",
                     "Any freezes this hour came from the disk."):
            self.assertEqual(ai_client.content_problems(_resp(text), OPEN_PAYLOAD),
                             ["ana bağlantı sorunu yokken donma iddiası"], text)

    def test_threshold_proposal_numbers_are_not_checked(self):
        r = _resp()
        r["gelistirme_notlari"] = [{"tur": "sinir_onerisi",
                                    "metin": "Raise the disk yellow threshold to 30%."}]
        self.assertEqual(ai_client.content_problems(r, OPEN_PAYLOAD), [])
        r["gelistirme_notlari"][0]["tur"] = "diger"
        self.assertEqual(ai_client.content_problems(r, OPEN_PAYLOAD),
                         ["içerikte olmayan sayılar: 30"])


class ContentProblemsComparisonTest(unittest.TestCase):
    """İkinci denetim (2026-12-02): "ağ değil, bilgisayar" kalıbı olumsuzluk sayılmaz."""

    def test_comparison_does_not_negate_the_claim(self):
        for text in (
                "Main connection silence up to 51 ms and occasional disk busy (62% busy) and CPU "
                "pressure coincide with freezes, indicating the player's computer, not the "
                "network, is the likely cause.",                         # gerçek rapor #103
                "Disk activity caused freezes, not the network.",
                "The computer, not the network, caused the freezes.",
                "Freezes happened while router had no loss.",
                "Disk spikes caused freezes whether or not WARP was on."):
            self.assertIn("ana bağlantı sorunu yokken donma iddiası",
                          ai_client.content_problems(_resp(text), OPEN_PAYLOAD), text)
        r = _resp("x", [("a1", "Isolated target issue, not a general problem.")])
        self.assertEqual(ai_client.content_problems(r, OPEN_PAYLOAD),
                         ["a1: diğer hedefler de bozulmuşken tek hedef deniyor"])

    def test_unlikely_negates(self):
        self.assertEqual(ai_client.content_problems(
            _resp("The disk spike is unlikely to have caused freezes."), OPEN_PAYLOAD), [])
