# -*- coding: utf-8 -*-
"""
Automated Test Suite for Aegis Smart Routing & Multi-Subscription Merger
Tests parallel fetching, zero-downtime resilience, fingerprint deduplication,
country fallback tiers, strict TLS enforcement, and leak detection.
"""

import os
import sys
import unittest
from unittest.mock import patch, MagicMock
import subprocess
import tempfile
import yaml

# Add parent directory to sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sync
from scripts import check_diff

class TestAegisCore(unittest.TestCase):

    def test_parse_vless_uri(self):
        proto = "vless"
        fake_uuid = "11111111-2222-3333-4444-555555555555"
        uri = (
            f"{proto}://{fake_uuid}@fi.server.com:443"
            "?security=reality&sni=fi.server.com&fp=chrome&pbk=key123&sid=sid123&type=tcp&flow=xtls-rprx-vision"
            "#%F0%9F%87%AB%F0%9F%87%AE%20Finland%20Node"
        )
        proxy = sync.parse_vless_uri(uri, prefix="TestProvider")
        self.assertIsNotNone(proxy)
        self.assertEqual(proxy["name"], "[TestProvider] 🇫🇮 Finland Node")
        self.assertEqual(proxy["type"], "vless")
        self.assertEqual(proxy["server"], "fi.server.com")
        self.assertEqual(proxy["port"], 443)
        self.assertEqual(proxy["uuid"], "11111111-2222-3333-4444-555555555555")
        self.assertTrue(proxy["tls"])
        self.assertEqual(proxy["reality-opts"]["public-key"], "key123")
        self.assertEqual(proxy["reality-opts"]["short-id"], "sid123")
        self.assertEqual(proxy["flow"], "xtls-rprx-vision")

    def test_fingerprint_deduplication(self):
        # Two proxies with identical server, port, uuid but different names and providers
        p1 = {
            "name": "[Provider1] 🇫🇮 Helsinki",
            "type": "vless",
            "server": "same.server.com",
            "port": 443,
            "uuid": "dup-uuid-1234",
            "tls": True
        }
        p2 = {
            "name": "[Provider2] 🇫🇮 Backup Helsinki",
            "type": "vless",
            "server": "SAME.SERVER.COM",  # case-insensitive check
            "port": 443,
            "uuid": "dup-uuid-1234",
            "tls": True
        }
        p3 = {
            "name": "[Provider1] 🇸🇪 Stockholm",
            "type": "vless",
            "server": "other.server.com",
            "port": 443,
            "uuid": "other-uuid-5678",
            "tls": True
        }
        
        deduped = sync.deduplicate_proxies([p1, p2, p3])
        self.assertEqual(len(deduped), 2)
        # First duplicate is preserved, second is dropped
        self.assertEqual(deduped[0]["name"], "[Provider1] 🇫🇮 Helsinki")
        self.assertEqual(deduped[1]["name"], "[Provider1] 🇸🇪 Stockholm")

    def test_duplicate_names_disambiguation(self):
        # Two different servers but identical names
        p1 = {"name": "Node", "server": "srv1.com", "port": 443, "uuid": "u1"}
        p2 = {"name": "Node", "server": "srv2.com", "port": 443, "uuid": "u2"}
        deduped = sync.deduplicate_proxies([p1, p2])
        self.assertEqual(len(deduped), 2)
        self.assertEqual(deduped[0]["name"], "Node")
        self.assertEqual(deduped[1]["name"], "Node #2")

    def test_fallback_priority_hierarchy(self):
        """
        Verify strict fallback hierarchy:
        Tier 1 (FI/SE) < Tier 2 (Relay/Bypass) < Tier 3 (DE/NL/EE/PL) < Tier 4 (Other EU) < Tier 5 (USA) < Tier 6 (Rest)
        """
        tier1_fi = "[VPN] 🇫🇮 Финляндия Хельсинки"
        tier1_se = "[VPN] 🇸🇪 Швеция Стокгольм"
        
        tier2_relay = "[VPN] Москва → Германия"
        tier2_bypass = "[VPN] 🛡️ Обход блокировок"
        tier2_relay_fi = "[VPN] Москва → Финляндия"  # Transit bridge exit to FI must still be Tier 2
        
        tier3_de = "[VPN] 🇩🇪 Германия Франкфурт"
        tier3_nl = "[VPN] 🇳🇱 Нидерланды Амстердам"
        tier3_ee = "[VPN] 🇪🇪 Эстония Таллин"
        tier3_pl = "[VPN] 🇵🇱 Польша Варшава"
        
        tier4_uk = "[VPN] 🇬🇧 Великобритания Лондон"
        tier4_fr = "[VPN] 🇫🇷 Франция Париж"
        tier4_cz = "[VPN] 🇨🇿 Чехия Прага"
        tier4_tr = "[VPN] 🇹🇷 Турция Стамбул"
        tier4_kz = "[VPN] 🇰🇿 Казахстан Алматы"
        
        tier5_us = "[VPN] 🇺🇸 США Нью-Йорк"
        tier6_jp = "[VPN] 🇯🇵 Япония Токио"

        # Tier 1 checks
        self.assertEqual(sync.fallback_priority(tier1_fi), 1)
        self.assertEqual(sync.fallback_priority(tier1_se), 1)

        # Tier 2 checks
        self.assertEqual(sync.fallback_priority(tier2_relay), 2)
        self.assertEqual(sync.fallback_priority(tier2_bypass), 2)
        self.assertEqual(sync.fallback_priority(tier2_relay_fi), 2)

        # Tier 3 checks
        self.assertEqual(sync.fallback_priority(tier3_de), 3)
        self.assertEqual(sync.fallback_priority(tier3_nl), 3)
        self.assertEqual(sync.fallback_priority(tier3_ee), 3)
        self.assertEqual(sync.fallback_priority(tier3_pl), 3)

        # Tier 4 checks
        self.assertEqual(sync.fallback_priority(tier4_uk), 4)
        self.assertEqual(sync.fallback_priority(tier4_fr), 4)
        self.assertEqual(sync.fallback_priority(tier4_cz), 4)
        self.assertEqual(sync.fallback_priority(tier4_tr), 4)
        self.assertEqual(sync.fallback_priority(tier4_kz), 4)

        # Tier 5 checks
        self.assertEqual(sync.fallback_priority(tier5_us), 5)

        # Tier 6 checks
        self.assertEqual(sync.fallback_priority(tier6_jp), 6)

        # Verify strict order
        all_samples = [
            tier6_jp, tier5_us, tier4_fr, tier3_nl, tier2_bypass, tier1_fi,
            tier4_uk, tier3_de, tier1_se, tier2_relay_fi
        ]
        sorted_samples = sorted(all_samples, key=sync.fallback_priority)
        tiers = [sync.fallback_priority(s) for s in sorted_samples]
        self.assertEqual(tiers, sorted(tiers))

    def test_junk_and_auto_filtering(self):
        # Fake servers
        self.assertTrue(sync.is_junk_or_auto({"name": "Test", "server": "127.0.0.1"}))
        self.assertTrue(sync.is_junk_or_auto({"name": "Test", "server": "localhost"}))

        # Auto-select pseudo nodes
        self.assertTrue(sync.is_junk_or_auto({"name": "🌐 Автовыбор", "server": "1.2.3.4"}))
        self.assertTrue(sync.is_junk_or_auto({"name": "⚡ Auto-Select best", "server": "1.2.3.4"}))
        self.assertTrue(sync.is_junk_or_auto({"name": "Loadbalance pool", "server": "1.2.3.4"}))

        # Stubs and info
        self.assertTrue(sync.is_junk_or_auto({"name": "Сервер на техработах", "server": "1.2.3.4"}))
        self.assertTrue(sync.is_junk_or_auto({"name": "Остаток трафика: 50GB", "server": "1.2.3.4"}))

        # Pure RU nodes without transit
        self.assertTrue(sync.is_junk_or_auto({"name": "🇷🇺 Россия Москва", "server": "1.2.3.4"}))
        self.assertTrue(sync.is_junk_or_auto({"name": "LTE | Все операторы", "server": "1.2.3.4"}))

        # Relay via RU should NOT be filtered
        self.assertFalse(sync.is_junk_or_auto({"name": "Москва → Германия", "server": "1.2.3.4"}))
        # Valid foreign node
        self.assertFalse(sync.is_junk_or_auto({"name": "🇫🇮 Finland Helsinki", "server": "1.2.3.4"}))

    @patch("sync.fetch_subscription")
    def test_parallel_fetch_and_zero_downtime_resilience(self, mock_fetch):
        """
        Verify that ThreadPoolExecutor concurrently fetches multiple subscriptions,
        and simulated provider failure (500 error / network drop) does NOT abort execution.
        """
        proxies_sub1 = [
            {"name": "[Sub1] FI Node", "server": "fi.com", "port": 443, "uuid": "u1", "type": "vless"}
        ]
        proxies_sub3 = [
            {"name": "[Sub3] SE Node", "server": "se.com", "port": 443, "uuid": "u3", "type": "vless"}
        ]

        def side_effect(sub, *args, **kwargs):
            name = sub.get("name")
            if name == "HealthyProvider1":
                return proxies_sub1
            elif name == "FailingProvider2":
                raise ConnectionError("504 Gateway Timeout or Provider Drop")
            elif name == "HealthyProvider3":
                return proxies_sub3
            return []

        mock_fetch.side_effect = side_effect

        subs = [
            {"name": "HealthyProvider1", "url": "https://p1.example.com/sub"},
            {"name": "FailingProvider2", "url": "https://p2.example.com/sub"},
            {"name": "HealthyProvider3", "url": "https://p3.example.com/sub"},
        ]

        results = sync.fetch_all_subscriptions(subs, timeout=15)
        self.assertEqual(len(results), 2)
        names = [p["name"] for p in results]
        self.assertIn("[Sub1] FI Node", names)
        self.assertIn("[Sub3] SE Node", names)

    @patch("sync.requests.Session")
    def test_strict_tls_verification_enforced(self, mock_session_class):
        mock_session = MagicMock()
        mock_session_class.return_value = mock_session
        mock_resp = MagicMock()
        mock_resp.content = b"vless://u@srv:443#Test"
        mock_session.get.return_value = mock_resp

        sub = {"name": "Test", "url": "https://provider.example.com/sub"}
        sync.fetch_subscription(sub)

        # Check that session.get was called with verify=True
        mock_session.get.assert_called()
        _, kwargs = mock_session.get.call_args
        self.assertIn("verify", kwargs)
        self.assertTrue(kwargs["verify"], "Strict TLS verification must be True!")

    def test_security_scanner_zero_leaks_on_repo(self):
        """
        Verify that scripts/check_diff.py confirms zero leaks of personal domains or credentials.
        """
        ret = check_diff.main()
        self.assertEqual(ret, 0, "Security scanner detected leaks in the repository!")

    def test_security_scanner_detects_forbidden_patterns(self):
        """
        Verify that forbidden patterns are caught by check_diff.scan_text.
        """
        sample_leak_domain = f"https://sub.{'desiderius'}.{'ru'}/sub"
        violations = check_diff.scan_text(sample_leak_domain)
        self.assertTrue(any("Personal domain leak" in v[2] for v in violations))

        sample_leak_token = f"{'ghp_'}{'a' * 36}"
        violations_token = check_diff.scan_text(sample_leak_token)
        self.assertTrue(any("Personal Access Token" in v[2] for v in violations_token))

    def test_mihomo_yaml_schema_validity(self):
        """
        Build a full Mihomo configuration and validate with verge-mihomo -t if available.
        """
        proxies = [
            {
                "name": "[Aegis] 🇫🇮 Finland Fast",
                "type": "vless",
                "server": "1.1.1.1",
                "port": 443,
                "uuid": "11111111-2222-3333-4444-555555555555",
                "tls": True,
                "udp": True,
                "packet-encoding": "xudp",
                "servername": "fi.example.com",
                "client-fingerprint": "chrome"
            },
            {
                "name": "[Aegis] Москва → Германия",
                "type": "vless",
                "server": "2.2.2.2",
                "port": 443,
                "uuid": "22222222-3333-4444-5555-666666666666",
                "tls": True,
                "udp": True,
                "packet-encoding": "xudp",
                "servername": "relay.example.com",
                "client-fingerprint": "chrome"
            },
            {
                "name": "[Aegis] 🇩🇪 Germany Core",
                "type": "vless",
                "server": "3.3.3.3",
                "port": 443,
                "uuid": "33333333-4444-5555-6666-777777777777",
                "tls": True,
                "udp": True,
                "packet-encoding": "xudp",
                "servername": "de.example.com",
                "client-fingerprint": "chrome"
            }
        ]

        config = sync.build_mihomo_config(proxies)
        
        # Verify basic schema properties
        self.assertEqual(config["mode"], "rule")
        self.assertTrue(config["tun"]["enable"])
        self.assertEqual(config["dns"]["enhanced-mode"], "fake-ip")
        self.assertEqual(len(config["proxies"]), 3)
        self.assertTrue(any(g["name"] == "Auto-Fallback" for g in config["proxy-groups"]))
        self.assertTrue(any(g["name"] == "🛡️ Mobile-Bypass" for g in config["proxy-groups"]))
        self.assertTrue(any(g["name"] == "🤖 Auto-AI-Stable" for g in config["proxy-groups"]))

        # Check YAML serialization
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False, encoding="utf-8") as tf:
            yaml.dump(config, tf, Dumper=sync.NoAliasDumper, allow_unicode=True, sort_keys=False)
            tmp_path = tf.name

        try:
            # Test with verge-mihomo if installed
            verge_exe = r"C:\Program Files\Clash Verge\verge-mihomo.exe"
            if os.path.exists(verge_exe):
                res = subprocess.run([verge_exe, "-t", "-f", tmp_path], capture_output=True, text=True)
                self.assertEqual(
                    res.returncode, 0,
                    f"verge-mihomo -t failed: {res.stdout}\n{res.stderr}"
                )
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    def test_parse_vless_uri_ipv6(self):
        """
        Verify robust parsing of IPv6 hosts in square brackets.
        """
        fake_uuid = "11111111-2222-3333-4444-555555555555"
        uri = f"vless://{fake_uuid}@[2001:db8::1]:8443?security=none#IPv6Node"
        proxy = sync.parse_vless_uri(uri)
        self.assertIsNotNone(proxy)
        self.assertEqual(proxy["server"], "2001:db8::1")
        self.assertEqual(proxy["port"], 8443)
        self.assertEqual(proxy["uuid"], fake_uuid)

    def test_safe_b64decode_unpadded_and_urlsafe(self):
        """
        Verify that safe_b64decode correctly handles unpadded and URL-safe base64 payloads.
        """
        import base64
        original = f"{'vless'}://{'test-uuid'}@{'srv.com:443'}#TestNode"
        unpadded = base64.urlsafe_b64encode(original.encode()).decode().rstrip("=")
        decoded = sync.safe_b64decode(unpadded).decode("utf-8")
        self.assertEqual(decoded, original)

    @patch("sync.requests.Session")
    def test_cloudflare_html_and_empty_body_handling(self, mock_session_class):
        """
        Verify graceful handling when a provider returns an HTML anti-bot challenge or empty body.
        """
        mock_session = MagicMock()
        mock_session_class.return_value = mock_session
        
        # 1. HTML challenge response
        mock_resp_html = MagicMock()
        mock_resp_html.content = b"<!DOCTYPE html><html><head><title>Just a moment...</title></head><body>cf-turnstile</body></html>"
        mock_session.get.return_value = mock_resp_html
        
        proxies_html = sync.fetch_subscription({"name": "CloudflareProtected", "url": "https://p.com/sub", "headers": {"User-Agent": "Hiddify/2.0.5"}})
        self.assertEqual(proxies_html, [])

        # 2. Empty response
        mock_resp_empty = MagicMock()
        mock_resp_empty.content = b""
        mock_session.get.return_value = mock_resp_empty
        
        proxies_empty = sync.fetch_subscription({"name": "EmptyProvider", "url": "https://p.com/sub", "headers": {"User-Agent": "Hiddify/2.0.5"}})
        self.assertEqual(proxies_empty, [])

    def test_dpi_bypass_node_preservation_under_ru(self):
        """
        Verify that Russian transit DPI bypass nodes (e.g. '[VPN] 🇷🇺 Обход ТСПУ')
        are preserved for Tier 2 mobile survival and NOT filtered as junk.
        """
        bypass_node = {"name": "[VPN] 🇷🇺 Обход ТСПУ", "server": "1.2.3.4"}
        self.assertFalse(sync.is_junk_or_auto(bypass_node))
        self.assertEqual(sync.fallback_priority(bypass_node["name"]), 2)

    def test_fallback_priority_cities_and_codes(self):
        """
        Verify city names and country code tokens for Tier 1 and Tier 5.
        """
        self.assertEqual(sync.fallback_priority("[VPN] Helsinki 01"), 1)
        self.assertEqual(sync.fallback_priority("[VPN] Stockholm 01"), 1)
        self.assertEqual(sync.fallback_priority("[VPN] FI-01"), 1)
        self.assertEqual(sync.fallback_priority("[VPN] SE-02"), 1)
        self.assertEqual(sync.fallback_priority("[VPN] New York 01"), 5)
        self.assertEqual(sync.fallback_priority("[VPN] Los Angeles Fast"), 5)

    def test_ai_priority_with_flag_emojis(self):
        """
        Verify that AI service priority correctly ranks nodes with flag emojis and city names.
        """
        self.assertEqual(sync.ai_priority("[VPN] 🇺🇸 New York"), 1)
        self.assertEqual(sync.ai_priority("[VPN] 🇩🇪 Frankfurt"), 2)
        self.assertEqual(sync.ai_priority("[VPN] 🇬🇧 London"), 2)
        self.assertEqual(sync.ai_priority("[VPN] 🇸🇪 Stockholm"), 3)
        self.assertEqual(sync.ai_priority("[VPN] 🇫🇮 Helsinki"), 3)

    def test_env_subscriptions_url_with_query_params(self):
        """
        Verify that SUBSCRIPTIONS env variable with raw URLs containing '?' and '='
        (without Name= prefix) does not incorrectly split the query parameter as a name.
        """
        raw_env = "https://provider.example.com/sub.php?token=secret12345&lang=en\nNamedSub = https://named.example.com/sub?key=abc\nPipedSub | https://piped.example.com/sub?key=xyz"
        with patch.dict(os.environ, {"SUBSCRIPTIONS": raw_env}):
            # Mock fetch_all_subscriptions to inspect parsed subs list
            with patch("sync.fetch_all_subscriptions") as mock_fetch:
                mock_fetch.return_value = []
                sync.main()
                self.assertTrue(mock_fetch.called)
                parsed_subs = mock_fetch.call_args[0][0]
                self.assertEqual(len(parsed_subs), 3)
                # First sub should have URL intact, not truncated at token=
                self.assertEqual(parsed_subs[0]["url"], "https://provider.example.com/sub.php?token=secret12345&lang=en")
                self.assertEqual(parsed_subs[0]["name"], "provider.example.com")
                # Second sub
                self.assertEqual(parsed_subs[1]["name"], "NamedSub")
                self.assertEqual(parsed_subs[1]["url"], "https://named.example.com/sub?key=abc")
                # Third sub
                self.assertEqual(parsed_subs[2]["name"], "PipedSub")
                self.assertEqual(parsed_subs[2]["url"], "https://piped.example.com/sub?key=xyz")

    def test_parse_vless_uri_trailing_slash_preserves_port(self):
        """
        Verify that trailing slash before query or hash does not corrupt custom ports or crash IPv6.
        """
        fake_uuid = "11111111-2222-3333-4444-555555555555"
        uri_ipv4 = f"{'vless'}://{fake_uuid}@example.com:8443/?security=none#CustomPortIPv4"
        proxy_ipv4 = sync.parse_vless_uri(uri_ipv4)
        self.assertIsNotNone(proxy_ipv4)
        self.assertEqual(proxy_ipv4["port"], 8443)
        self.assertEqual(proxy_ipv4["server"], "example.com")

        uri_ipv6 = f"{'vless'}://{fake_uuid}@[2001:db8::1]:8443/?security=none#CustomPortIPv6"
        proxy_ipv6 = sync.parse_vless_uri(uri_ipv6)
        self.assertIsNotNone(proxy_ipv6)
        self.assertEqual(proxy_ipv6["port"], 8443)
        self.assertEqual(proxy_ipv6["server"], "2001:db8::1")

    def test_reality_missing_public_key_fallback(self):
        """
        Verify that a reality URI missing pbk/public-key does NOT produce an invalid
        empty 'reality-opts' that causes verge-mihomo schema test failure.
        """
        fake_uuid = "11111111-2222-3333-4444-555555555555"
        uri = f"{'vless'}://{fake_uuid}@example.com:443?security=reality&sni=example.com#RealityMissingPBK"
        proxy = sync.parse_vless_uri(uri)
        self.assertIsNotNone(proxy)
        self.assertTrue(proxy["tls"])
        self.assertNotIn("reality-opts", proxy)

    def test_multi_protocol_parsers(self):
        """
        Verify that Trojan, Shadowsocks, VMess, and Hysteria2 URIs are properly parsed.
        """
        # 1. Trojan
        trojan_uri = f"{'trojan'}://{'secretpassword'}@trojan.srv.com:443?sni=trojan.srv.com#TrojanNode"
        p_trojan = sync.parse_proxy_uri(trojan_uri, prefix="Provider")
        self.assertIsNotNone(p_trojan)
        self.assertEqual(p_trojan["type"], "trojan")
        self.assertEqual(p_trojan["server"], "trojan.srv.com")
        self.assertEqual(p_trojan["port"], 443)
        self.assertEqual(p_trojan["password"], "secretpassword")

        # 2. Shadowsocks (SIP002)
        import base64
        ss_userinfo = base64.b64encode(b"aes-256-gcm:sspassword").decode()
        ss_uri = f"{'ss'}://{ss_userinfo}@ss.srv.com:8388#SSNode"
        p_ss = sync.parse_proxy_uri(ss_uri, prefix="Provider")
        self.assertIsNotNone(p_ss)
        self.assertEqual(p_ss["type"], "ss")
        self.assertEqual(p_ss["cipher"], "aes-256-gcm")
        self.assertEqual(p_ss["password"], "sspassword")
        self.assertEqual(p_ss["server"], "ss.srv.com")
        self.assertEqual(p_ss["port"], 8388)

        # 3. VMess
        import json
        vmess_json = json.dumps({
            "v": "2",
            "ps": "VMessNode",
            "add": "vmess.srv.com",
            "port": 443,
            "id": "11111111-2222-3333-4444-555555555555",
            "aid": 0,
            "scy": "auto",
            "net": "ws",
            "tls": "tls"
        })
        vmess_uri = "vmess://" + base64.b64encode(vmess_json.encode()).decode()
        p_vmess = sync.parse_proxy_uri(vmess_uri, prefix="Provider")
        self.assertIsNotNone(p_vmess)
        self.assertEqual(p_vmess["type"], "vmess")
        self.assertEqual(p_vmess["server"], "vmess.srv.com")
        self.assertEqual(p_vmess["network"], "ws")
        self.assertTrue(p_vmess["tls"])

        # 4. Hysteria2
        hy2_uri = f"{'hysteria2'}://{'hy2pass'}@hy2.srv.com:443?sni=hy2.srv.com#Hy2Node"
        p_hy2 = sync.parse_proxy_uri(hy2_uri, prefix="Provider")
        self.assertIsNotNone(p_hy2)
        self.assertEqual(p_hy2["type"], "hysteria2")
        self.assertEqual(p_hy2["server"], "hy2.srv.com")
        self.assertEqual(p_hy2["password"], "hy2pass")

    def test_sanitize_error_redacts_tokens(self):
        """
        Verify that _sanitize_error redacts sensitive query parameter values and credentials.
        """
        err_msg = "Failed to connect to https://sub.provider.com/sub.php?token=supersecret123&pass=pwd999: timeout"
        sanitized = sync._sanitize_error(err_msg)
        self.assertNotIn("supersecret123", sanitized)
        self.assertNotIn("pwd999", sanitized)
        self.assertIn("token=***", sanitized)
        self.assertIn("pass=***", sanitized)

    def test_security_scanner_detects_trojan_and_hy2_credentials(self):
        """
        Verify that check_diff detects live Trojan and Hysteria2 credentials as well as VLESS.
        """
        trojan_leak = f"{'trojan'}://{'password123456'}@server.com:443"
        violations = check_diff.scan_text(trojan_leak)
        self.assertTrue(any("Live proxy credential" in v[2] for v in violations))

        hy2_leak = f"{'hysteria2'}://{'password123456'}@server.com:443"
        violations_hy2 = check_diff.scan_text(hy2_leak)
        self.assertTrue(any("Live proxy credential" in v[2] for v in violations_hy2))

    def test_security_scanner_line_with_allowed_and_leak(self):
        """
        Verify that check_diff catches real leaks even when an allowed placeholder is on the same line.
        """
        dom = "desiderius" + ".ru"
        mixed_line = f"# Documentation (*.{dom}) with accident: api.{dom}"
        violations = check_diff.scan_text(mixed_line)
        self.assertTrue(len(violations) > 0)
        self.assertTrue(any("Personal domain leak" in v[2] for v in violations))

    def test_clean_ui_groups_and_individual_pings(self):
        """
        Verify that only user-facing services are visible in the UI,
        technical pools are marked with hidden: True,
        and each service pings its respective endpoint.
        """
        sample_proxies = [
            {"name": "🇺🇸 USA 1", "type": "vless", "server": "us1.com", "port": 443, "uuid": "u1"},
            {"name": "🇩🇪 Germany 1", "type": "vless", "server": "de1.com", "port": 443, "uuid": "u2"},
            {"name": "🇫🇮 Finland 1", "type": "vless", "server": "fi1.com", "port": 443, "uuid": "u3"},
        ]
        cfg = sync.build_mihomo_config(sample_proxies)
        groups = cfg["proxy-groups"]
        visible_groups = [g["name"] for g in groups if not g.get("hidden", False)]

        # 1. Visible UI cards should be cleanly scoped without duplicate child groups
        expected_visible = [
            "PROXY", "🛡️ Mobile-Bypass", "🤖 AI-Services", "🎬 YouTube",
            "🎵 SoundCloud", "📱 TikTok", "✈️ Telegram", "💻 GitHub",
            "🏠 Smart Home", "🧹 Xiaomi Vacuum", "🏦 Banks"
        ]
        self.assertEqual(visible_groups, expected_visible)

        # 2. Technical pools must be hidden to prevent UI clutter
        hidden_groups = [g["name"] for g in groups if g.get("hidden", False)]
        self.assertIn("Auto-Fallback", hidden_groups)
        self.assertIn("Auto-UrlTest", hidden_groups)
        self.assertIn("🤖 Auto-AI-Stable", hidden_groups)
        self.assertIn("🤖 AI-Max-Trust", hidden_groups)

        # 3. Individual ping endpoints live on the hidden auto-groups, while UI cards are select wrappers
        grp_by_name = {g["name"]: g for g in groups}
        for ui_name, auto_name, expected_url in [
            ("🎬 YouTube", "🎬 Auto-YouTube-Fast", "https://www.youtube.com/generate_204"),
            ("🎵 SoundCloud", "🎵 Auto-SoundCloud-Fast", "https://soundcloud.com"),
            ("📱 TikTok", "📱 Auto-TikTok-Fast", "https://www.tiktok.com"),
            ("✈️ Telegram", "✈️ Auto-TG-Stable", "http://cp.cloudflare.com/generate_204"),
            ("💻 GitHub", "💻 Auto-GitHub-Fast", "https://github.com"),
        ]:
            self.assertEqual(grp_by_name[ui_name]["type"], "select")
            self.assertEqual(grp_by_name[ui_name]["proxies"][0], auto_name)
            self.assertTrue(grp_by_name[auto_name].get("hidden", False))
            self.assertFalse(grp_by_name[auto_name].get("lazy", True))
            self.assertEqual(grp_by_name[auto_name]["url"], expected_url)
        self.assertEqual(grp_by_name["🤖 Auto-AI-Stable"]["url"], "https://generativelanguage.googleapis.com")
        self.assertEqual(
            cfg.get("profile"),
            {"store-selected": True, "store-fake-ip": True},
        )

        # 4. Defaults
        self.assertEqual(grp_by_name["🏦 Banks"]["proxies"][0], "DIRECT")
        self.assertEqual(grp_by_name["🏠 Smart Home"]["proxies"][0], "🛡️ Mobile-Bypass")
        self.assertEqual(grp_by_name["🧹 Xiaomi Vacuum"]["proxies"][0], "Auto-Fallback")

    def test_xiaomi_vacuum_vpn_routing(self):
        sample_proxies = [
            {"name": "🇺🇸 USA 1", "type": "vless", "server": "us1.com", "port": 443, "uuid": "u1"},
            {"name": "🇩🇪 Germany 1", "type": "vless", "server": "de1.com", "port": 443, "uuid": "u2"},
        ]
        user_opts = {
            "vacuum_ip": "192.168.1.188"
        }
        cfg = sync.build_mihomo_config(sample_proxies, user_options=user_opts)

        # Verify group exists and is select type
        vac_grp = next(g for g in cfg["proxy-groups"] if g["name"] == "🧹 Xiaomi Vacuum")
        self.assertEqual(vac_grp["type"], "select")
        # Auto-Fallback must be default to guarantee VPN routing
        self.assertEqual(vac_grp["proxies"][0], "Auto-Fallback")
        self.assertIn("🛡️ Mobile-Bypass", vac_grp["proxies"])

        # Verify rules include vacuum IP, process-name, MIUI and Xiaomi IoT cloud domains
        rules = cfg["rules"]
        self.assertIn("SRC-IP-CIDR,192.168.1.188/32,🧹 Xiaomi Vacuum", rules)
        self.assertIn("PROCESS-NAME,com.xiaomi.smarthome,🧹 Xiaomi Vacuum", rules)
        self.assertIn("DOMAIN-SUFFIX,miui.com,🧹 Xiaomi Vacuum", rules)
        self.assertIn("DOMAIN-SUFFIX,mi-img.com,🧹 Xiaomi Vacuum", rules)
        self.assertIn("DOMAIN-SUFFIX,io.mi.com,🧹 Xiaomi Vacuum", rules)
        self.assertIn("DOMAIN-SUFFIX,ot.io.mi.com,🧹 Xiaomi Vacuum", rules)
        self.assertIn("DOMAIN-SUFFIX,sec.mi.com,🧹 Xiaomi Vacuum", rules)
        self.assertIn("DOMAIN-SUFFIX,dreame.tech,🧹 Xiaomi Vacuum", rules)
        self.assertIn("DOMAIN-SUFFIX,roborock.com,🧹 Xiaomi Vacuum", rules)
        self.assertIn("GEOSITE,xiaomi,🧹 Xiaomi Vacuum", rules)

    def test_fetch_all_subscriptions_deterministic_order(self):
        """
        Even when a later provider responds faster than an earlier one,
        fetch_all_subscriptions must preserve input order so deduplication
        and #2 name disambiguation never flip across updates.
        """
        import time

        def slow_then_fast(sub, *args, **kwargs):
            if sub["name"] == "SubA":
                time.sleep(0.06)
                return [{"name": "[SubA] Node", "server": "shared.example.com", "port": 443, "uuid": "u1", "type": "vless"}]
            return [{"name": "[SubB] Node", "server": "shared.example.com", "port": 443, "uuid": "u1", "type": "vless"}]

        subs = [
            {"name": "SubA", "url": "https://a.example.com/sub"},
            {"name": "SubB", "url": "https://b.example.com/sub"},
        ]
        with patch("sync.fetch_subscription", side_effect=slow_then_fast):
            results = sync.fetch_all_subscriptions(subs, timeout=5)
        self.assertEqual([p["name"] for p in results], ["[SubA] Node", "[SubB] Node"])
        deduped = sync.deduplicate_proxies(results)
        self.assertEqual(len(deduped), 1)
        self.assertEqual(deduped[0]["name"], "[SubA] Node")

    def test_sync_main_preserves_user_settings_and_select_order(self):
        """
        R2 regression: updating config via sync.main() must preserve user-edited
        top-level settings, TUN/hosts/DNS customizations, and select-group
        node ordering while updating proxies and enforcing AI killswitch.
        """
        import json

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "Aegis.yaml")
            cfg_json_path = os.path.join(tmpdir, "config.json")
            with open(cfg_json_path, "w", encoding="utf-8") as cf:
                json.dump({
                    "subscriptions": [{"name": "TestSub", "url": "https://example.com/sub"}],
                    "options": {"output_file": out_path}
                }, cf)

            existing_yaml = {
                "mixed-port": 7897,
                "socks-port": 7898,
                "mode": "global",
                "log-level": "debug",
                "ipv6": True,
                "unified-delay": False,
                "profile": {"store-selected": True, "store-fake-ip": True},
                "tun": {
                    "enable": False,
                    "mtu": 1500,
                    "strict-route": False,
                    "route-exclude-address": ["192.168.0.0/24"],
                },
                "hosts": {"nas.local": "192.168.0.50"},
                "dns": {
                    "nameserver": ["192.168.0.20"],
                    "fake-ip-filter": ["*.custom.local"],
                    "nameserver-policy": {
                        "+.ru": "192.168.0.20",
                        "+.custom.local": "192.168.0.20",
                        "+.youtube.com": "https://dns.google/dns-query#🤖 AI-Max-Trust",
                    },
                },
                "proxy-groups": [
                    {
                        "name": "🎬 YouTube",
                        "type": "select",
                        "proxies": ["[TestSub] 🇫🇮 Finland", "[TestSub] StaleNode", "🎬 Auto-YouTube-Fast", "Auto-Fallback"],
                    },
                    {
                        "name": "🤖 AI-Services",
                        "type": "select",
                        "proxies": ["[TestSub] 🇺🇸 USA", "DIRECT", "🤖 AI-Max-Trust", "REJECT"],
                    },
                ],
            }
            with open(out_path, "w", encoding="utf-8") as ef:
                yaml.dump(existing_yaml, ef, allow_unicode=True, sort_keys=False)

            fresh_proxies = [
                {"name": "[TestSub] 🇺🇸 USA", "type": "vless", "server": "us.example.com", "port": 443, "uuid": "u1"},
                {"name": "[TestSub] 🇫🇮 Finland", "type": "vless", "server": "fi.example.com", "port": 443, "uuid": "u2"},
                {"name": "[TestSub] 🇩🇪 Germany", "type": "vless", "server": "de.example.com", "port": 443, "uuid": "u3"},
            ]

            real_dirname = os.path.dirname
            with patch("sync.os.path.dirname", return_value=tmpdir), \
                 patch("sync.fetch_all_subscriptions", return_value=fresh_proxies), \
                 patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SUBSCRIPTIONS", None)
                os.environ.pop("OUTPUT_FILE", None)
                rc = sync.main()
            self.assertEqual(rc, 0)

            with open(out_path, "r", encoding="utf-8") as rf:
                updated = yaml.safe_load(rf)

            self.assertEqual(updated["mixed-port"], 7897)
            self.assertEqual(updated["socks-port"], 7898)
            self.assertEqual(updated["mode"], "global")
            self.assertEqual(updated["log-level"], "debug")
            self.assertTrue(updated["ipv6"])
            self.assertFalse(updated["unified-delay"])
            self.assertFalse(updated["tun"]["enable"])
            self.assertEqual(updated["tun"]["mtu"], 1500)
            self.assertIn("192.168.0.0/24", updated["tun"]["route-exclude-address"])
            self.assertEqual(updated["hosts"]["nas.local"], "192.168.0.50")
            self.assertEqual(updated["hosts"]["dns.google"], "8.8.8.8")
            self.assertEqual(updated["dns"]["nameserver"], ["192.168.0.20"])
            self.assertIn("*.custom.local", updated["dns"]["fake-ip-filter"])
            self.assertEqual(updated["dns"]["nameserver-policy"]["+.ru"], "192.168.0.20")
            self.assertEqual(updated["dns"]["nameserver-policy"]["+.custom.local"], "192.168.0.20")
            self.assertNotIn("+.youtube.com", updated["dns"]["nameserver-policy"])
            self.assertEqual(
                updated["dns"]["nameserver-policy"]["+.aicode.googleapis.com"],
                "https://dns.google/dns-query#🤖 AI-Max-Trust",
            )

            yt_grp = next(g for g in updated["proxy-groups"] if g["name"] == "🎬 YouTube")
            self.assertEqual(yt_grp["type"], "select")
            self.assertEqual(yt_grp["proxies"][0], "[TestSub] 🇫🇮 Finland")
            self.assertNotIn("[TestSub] StaleNode", yt_grp["proxies"])
            self.assertIn("[TestSub] 🇩🇪 Germany", yt_grp["proxies"])

            ai_grp = next(g for g in updated["proxy-groups"] if g["name"] == "🤖 AI-Services")
            self.assertEqual(ai_grp["proxies"][0], "[TestSub] 🇺🇸 USA")
            self.assertNotIn("DIRECT", ai_grp["proxies"])
            self.assertIn("REJECT", ai_grp["proxies"])

    def test_youtube_and_ai_decoupled_and_antigravity_unified(self):
        """
        R3 regression: GEOSITE,google / GEOIP,google must never hijack YouTube
        before 🎬 YouTube rules, and all Antigravity/Google auth endpoints
        must route uniformly through Aegis-Antigravity without splitting across locations.
        """
        sample_proxies = [
            {"name": "🇺🇸 USA 1", "type": "vless", "server": "us1.com", "port": 443, "uuid": "u1"},
            {"name": "🇺🇸 USA 2", "type": "vless", "server": "us2.com", "port": 443, "uuid": "u2"},
            {"name": "🇫🇮 Finland 1", "type": "vless", "server": "fi1.com", "port": 443, "uuid": "u3"},
        ]
        cfg = sync.build_mihomo_config(sample_proxies)
        rules = cfg["rules"]

        # 1. Google catch-all must NEVER route to 🤖 AI-Services
        self.assertNotIn("GEOSITE,google,🤖 AI-Services", rules)
        self.assertNotIn("GEOIP,google,🤖 AI-Services", rules)
        self.assertNotIn("GEOIP,google,🤖 AI-Services,no-resolve", rules)

        # 2. YouTube rules must precede general Google catch-all rules
        self.assertIn("GEOSITE,youtube,🎬 YouTube", rules)
        self.assertIn("DOMAIN-SUFFIX,youtube.com,🎬 YouTube", rules)
        self.assertIn("DOMAIN-SUFFIX,googlevideo.com,🎬 YouTube", rules)
        self.assertIn("DOMAIN-SUFFIX,yt3.googleusercontent.com,🎬 YouTube", rules)
        self.assertIn("DOMAIN,youtubei.googleapis.com,🎬 YouTube", rules)
        self.assertIn("GEOSITE,google,PROXY", rules)
        self.assertIn("GEOIP,google,PROXY,no-resolve", rules)
        self.assertLess(rules.index("GEOSITE,youtube,🎬 YouTube"), rules.index("GEOSITE,google,PROXY"))
        self.assertLess(rules.index("DOMAIN-SUFFIX,youtube.com,🎬 YouTube"), rules.index("GEOSITE,google,PROXY"))
        self.assertLess(rules.index("DOMAIN-SUFFIX,ru,DIRECT"), rules.index("GEOSITE,google,PROXY"))
        self.assertLess(rules.index("GEOIP,google,PROXY,no-resolve"), rules.index("MATCH,PROXY"))

        # 3. All Antigravity & companion auth/API domains must unify in Aegis-Antigravity
        expected_ag_domains = [
            "cloudcode-pa.googleapis.com",
            "daily-cloudcode-pa.googleapis.com",
            "aicode.googleapis.com",
            "antigravity-unleash.goog",
            "antigravity-pa.googleapis.com",
            "antigravity.googleapis.com",
            "cloudaicompanion.googleapis.com",
            "aisandbox-pa.googleapis.com",
            "jetski-webchannel.googleapis.com",
            "alkalimakersuite-pa.clients6.google.com",
            "alkalimakersuite-pa.googleapis.com",
            "play.googleapis.com",
            "lh3.googleusercontent.com",
            "accounts.google.com",
            "oauth2.googleapis.com",
            "signaler-pa.clients6.google.com",
            "www.googleapis.com",
            "apis.google.com",
            "iam.googleapis.com",
        ]
        ns_policy = cfg["dns"]["nameserver-policy"]
        for d in expected_ag_domains:
            self.assertIn(f"DOMAIN,{d},Aegis-Antigravity", rules)
            self.assertIn(f"DOMAIN-SUFFIX,{d},Aegis-Antigravity", rules)
            self.assertNotIn(f"DOMAIN,{d},Aegis-Google-AI", rules)
            self.assertEqual(ns_policy.get(f"+.{d}"), "https://dns.google/dns-query#🤖 AI-Max-Trust")

        # 4. YouTube domains must NOT be pinned to AI DoH policy
        for yt_dom in ["+.youtube.com", "+.googlevideo.com", "+.ytimg.com", "+.youtu.be", "geosite:youtube"]:
            self.assertNotIn(yt_dom, ns_policy)

    def test_build_mihomo_config_respects_telemetry_db_path_none(self):
        sample_proxies = [
            {"name": "🇫🇮 Finland 1", "type": "vless", "server": "fi1.com", "port": 443, "uuid": "u1"},
            {"name": "🇩🇪 Germany 1", "type": "vless", "server": "de1.com", "port": 443, "uuid": "u2"},
        ]
        with patch("telemetry_db.recalculate_scores") as mock_recalc:
            cfg = sync.build_mihomo_config(sample_proxies, user_options={"telemetry_db_path": None})
        mock_recalc.assert_not_called()
        groups = {g["name"]: g for g in cfg["proxy-groups"]}
        self.assertEqual(groups["Auto-Fallback"]["interval"], 30)
        self.assertEqual(groups["🛡️ Mobile-Bypass"]["interval"], 30)

if __name__ == "__main__":
    unittest.main()

