import copy
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

from routing_policy import optimize_routing, primary_pool
from telemetry_db import init_db, record_probe, recalculate_scores, get_db_connection


class RoutingPolicyTests(unittest.TestCase):
    def config(self):
        names = ['[A] fast', '[A] second', '[B] backup', '[C] relay'] + ['[A] node' + str(i) for i in range(6)]
        return {'proxy-groups': [
            {'name': n, 'type': 'fallback', 'proxies': list(names), 'url': 'https://www.gstatic.com/generate_204'}
            for n in ['Auto-Fallback', '🛡️ Mobile-Bypass', '🤖 Auto-AI-Stable', 'Auto-UrlTest']],
            'rules': ['IP-CIDR,127.0.0.0/8,DIRECT,no-resolve',
                      'DOMAIN,daily-cloudcode-pa.googleapis.com,🤖 AI-Services', 'MATCH,PROXY']}

    def test_diverse_pool_honors_first_preference_and_ignores_missing_nodes(self):
        pool = primary_pool(['[A] one', '[A] two', '[B] three', '[C] four'], 3,
                            ['gone', '[A] two'])
        self.assertEqual(pool, ['[A] two', '[B] three', '[C] four'])

    def test_reserve_retains_every_node_without_cycles(self):
        cfg = self.config()
        original = set(cfg['proxy-groups'][0]['proxies'])
        optimize_routing(cfg)
        groups = {g['name']: g for g in cfg['proxy-groups']}
        for name, reserve in [('Auto-Fallback', 'Aegis-Reserve'),
                              ('🛡️ Mobile-Bypass', 'Aegis-Mobile-Reserve'),
                              ('🤖 Auto-AI-Stable', 'Aegis-AI-Reserve')]:
            primary = groups[name]['proxies']
            self.assertEqual(len(primary), 6)
            self.assertEqual(set(primary[:-1]) | set(groups[reserve]['proxies']), original)
            self.assertNotIn(name, groups[reserve]['proxies'])
            self.assertTrue(groups[reserve]['lazy'])

    def test_reapply_is_idempotent_and_preserves_loopback_precedence(self):
        cfg = optimize_routing(self.config())
        before = copy.deepcopy(cfg)
        optimize_routing(cfg)
        self.assertEqual(cfg, before)
        self.assertTrue(cfg['rules'][0].startswith('IP-CIDR,127.'))
        self.assertLess(cfg['rules'].index('DOMAIN,daily-cloudcode-pa.googleapis.com,Aegis-Antigravity'),
                        cfg['rules'].index('DOMAIN,daily-cloudcode-pa.googleapis.com,🤖 AI-Services'))

    def test_verge_overlay_matches_generator(self):
        script = Path(__file__).resolve().parents[1] / 'scripts/verge_routing.js'
        js = "const fs=require('fs'),vm=require('vm');let c={};vm.createContext(c);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),c);console.log(JSON.stringify(c.main(JSON.parse(fs.readFileSync(0,'utf8')))));"
        result = subprocess.run(['node', '-e', js, str(script)], input=json.dumps(self.config()),
                                text=True, encoding='utf-8', capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout), optimize_routing(self.config()))

    def test_block_expires_and_is_service_specific(self):
        with tempfile.TemporaryDirectory() as temp:
            db = str(Path(temp) / 'telemetry.db')
            init_db(db)
            now = int(time.time())
            record_probe('node', 50, category='claude', is_geo_blocked=1, timestamp=now - 1200, db_path=db)
            record_probe('node', 50, category='openai', is_geo_blocked=1, timestamp=now, db_path=db)
            record_probe('node', 50, category='general', timestamp=now, db_path=db)
            recalculate_scores(db)
            conn = get_db_connection(db)
            rows = dict(conn.execute('SELECT category, calculated_score FROM node_scores'))
            conn.close()
            self.assertLess(rows['claude'], 100000)
            self.assertGreater(rows['openai'], 100000)
            self.assertLess(rows['general'], 100000)

    def test_later_success_clears_block_but_timeout_does_not(self):
        with tempfile.TemporaryDirectory() as temp:
            db = str(Path(temp) / 'telemetry.db')
            init_db(db)
            now = int(time.time())
            record_probe('node', 50, category='ai', is_geo_blocked=1, timestamp=now - 2, db_path=db)
            record_probe('node', -1, category='ai', timestamp=now - 1, db_path=db)
            recalculate_scores(db)
            conn = get_db_connection(db)
            self.assertGreater(conn.execute('SELECT calculated_score FROM node_scores').fetchone()[0], 100000)
            conn.close()
            record_probe('node', 50, category='ai', timestamp=now, db_path=db)
            recalculate_scores(db)
            conn = get_db_connection(db)
            self.assertLess(conn.execute('SELECT calculated_score FROM node_scores').fetchone()[0], 100000)
            conn.close()

    def test_ai_max_trust_extracts_us_nodes_and_syncs_with_verge(self):
        cfg = {
            'proxy-groups': [
                {'name': '🤖 Auto-AI-Stable', 'type': 'fallback',
                 'proxies': ['[A] 🇩🇪 Germany', '[B] 🇺🇸 USA New York', '[C] 🇫🇮 Finland', '[D] 🇺🇸 USA Miami'],
                 'url': 'https://generativelanguage.googleapis.com'}
            ],
            'rules': ['MATCH,PROXY']
        }
        options = {'ai_max_trust_nodes': ['[D] 🇺🇸 USA Miami']}
        optimized = optimize_routing(cfg, options)
        mt = next(g for g in optimized['proxy-groups'] if g['name'] == '🤖 AI-Max-Trust')
        self.assertEqual(mt['type'], 'select')
        self.assertEqual(mt['proxies'], ['[D] 🇺🇸 USA Miami', '[B] 🇺🇸 USA New York'])

        # Parity with verge script
        script = Path(__file__).resolve().parents[1] / 'scripts/verge_routing.js'
        js = "const fs=require('fs'),vm=require('vm');let c={};vm.createContext(c);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),c);c.OPTIONS.ai_max_trust_nodes=['[D] 🇺🇸 USA Miami'];console.log(JSON.stringify(c.main(JSON.parse(fs.readFileSync(0,'utf8')))));"
        result = subprocess.run(['node', '-e', js, str(script)], input=json.dumps({
            'proxy-groups': [
                {'name': '🤖 Auto-AI-Stable', 'type': 'fallback',
                 'proxies': ['[A] 🇩🇪 Germany', '[B] 🇺🇸 USA New York', '[C] 🇫🇮 Finland', '[D] 🇺🇸 USA Miami'],
                 'url': 'https://generativelanguage.googleapis.com'}
            ],
            'rules': ['MATCH,PROXY']
        }), text=True, encoding='utf-8', capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout), optimized)

    def test_ai_killswitch_replaces_direct_with_reject_and_syncs_with_verge(self):
        cfg = {
            'proxy-groups': [
                {'name': '🤖 AI-Services', 'type': 'select',
                 'proxies': ['Auto-Fallback', 'DIRECT']},
                {'name': 'Auto-Fallback', 'type': 'fallback',
                 'proxies': ['[A] 🇺🇸 USA Node', '[B] 🇩🇪 DE Node'],
                 'url': 'https://www.gstatic.com/generate_204'}
            ],
            'rules': ['MATCH,PROXY']
        }
        optimized = optimize_routing(cfg)
        ai_srv = next(g for g in optimized['proxy-groups'] if g['name'] == '🤖 AI-Services')
        self.assertNotIn('DIRECT', ai_srv['proxies'])
        self.assertIn('REJECT', ai_srv['proxies'])
        self.assertEqual(ai_srv['proxies'], ['Auto-Fallback', 'REJECT'])

        # Parity with verge script
        script = Path(__file__).resolve().parents[1] / 'scripts/verge_routing.js'
        js = "const fs=require('fs'),vm=require('vm');let c={};vm.createContext(c);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),c);console.log(JSON.stringify(c.main(JSON.parse(fs.readFileSync(0,'utf8')))));"
        test_input = {
            'proxy-groups': [
                {'name': '🤖 AI-Services', 'type': 'select',
                 'proxies': ['Auto-Fallback', 'DIRECT']},
                {'name': 'Auto-Fallback', 'type': 'fallback',
                 'proxies': ['[A] 🇺🇸 USA Node', '[B] 🇩🇪 DE Node'],
                 'url': 'https://www.gstatic.com/generate_204'}
            ],
            'rules': ['MATCH,PROXY']
        }
        result = subprocess.run(['node', '-e', js, str(script)], input=json.dumps(test_input),
                                text=True, encoding='utf-8', capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout), optimized)

    def test_ai_dns_policy_and_subservices_no_direct(self):
        cfg = {
            'proxy-groups': [
                {'name': '🤖 Auto-AI-Stable', 'type': 'fallback',
                 'proxies': ['[A] 🇺🇸 USA Node', '[B] 🇩🇪 DE Node'],
                 'url': 'https://generativelanguage.googleapis.com'},
                {'name': '🤖 AI-Services', 'type': 'select',
                 'proxies': ['🤖 AI-Max-Trust', 'DIRECT']}
            ],
            'dns': {
                'nameserver-policy': {
                    '+.ru': '77.88.8.8'
                }
            },
            'rules': ['MATCH,PROXY']
        }
        optimized = optimize_routing(cfg)

        # AI-Services killswitch check
        ai_srv = next(g for g in optimized['proxy-groups'] if g['name'] == '🤖 AI-Services')
        self.assertNotIn('DIRECT', ai_srv['proxies'])
        self.assertIn('REJECT', ai_srv['proxies'])

        # DNS isolation check
        ns_policy = optimized['dns']['nameserver-policy']
        for domain in ['+.openai.com', '+.anthropic.com', '+.cloudcode-pa.googleapis.com', '+.deepseek.com']:
            self.assertEqual(ns_policy.get(domain), 'https://dns.google/dns-query#🤖 AI-Max-Trust')

        # Sub-service groups check
        for service in ['Aegis-Antigravity', 'Aegis-Google-AI', 'Aegis-Claude', 'Aegis-OpenAI']:
            grp = next((g for g in optimized['proxy-groups'] if g['name'] == service), None)
            self.assertIsNotNone(grp)
            self.assertNotIn('DIRECT', grp['proxies'])

        # Parity with verge script
        script = Path(__file__).resolve().parents[1] / 'scripts/verge_routing.js'
        js = "const fs=require('fs'),vm=require('vm');let c={};vm.createContext(c);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),c);console.log(JSON.stringify(c.main(JSON.parse(fs.readFileSync(0,'utf8')))));"
        test_input = {
            'proxy-groups': [
                {'name': '🤖 Auto-AI-Stable', 'type': 'fallback',
                 'proxies': ['[A] 🇺🇸 USA Node', '[B] 🇩🇪 DE Node'],
                 'url': 'https://generativelanguage.googleapis.com'},
                {'name': '🤖 AI-Services', 'type': 'select',
                 'proxies': ['🤖 AI-Max-Trust', 'DIRECT']}
            ],
            'dns': {
                'nameserver-policy': {
                    '+.ru': '77.88.8.8'
                }
            },
            'rules': ['MATCH,PROXY']
        }
        result = subprocess.run(['node', '-e', js, str(script)], input=json.dumps(test_input),
                                text=True, encoding='utf-8', capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout), optimized)

    def test_ai_rules_leak_to_direct_intercepted_and_converted_to_reject(self):
        cfg = {
            'proxy-groups': [
                {'name': '🤖 Auto-AI-Stable', 'type': 'fallback',
                 'proxies': ['[A] 🇺🇸 USA Node', '[B] 🇩🇪 DE Node'],
                 'url': 'https://generativelanguage.googleapis.com'},
                {'name': '🤖 AI-Services', 'type': 'select',
                 'proxies': ['🤖 AI-Max-Trust', 'REJECT']}
            ],
            'rules': [
                'DOMAIN-SUFFIX,openai.com,DIRECT',
                'DOMAIN,api.anthropic.com,DIRECT',
                'DOMAIN-SUFFIX,openrouter.ai,DIRECT',
                'DOMAIN-SUFFIX,ru,DIRECT',
                'MATCH,PROXY'
            ]
        }
        optimized = optimize_routing(cfg)
        rules = optimized['rules']
        # AI rules originally pointing to DIRECT must be converted to REJECT (killswitch)
        self.assertIn('DOMAIN-SUFFIX,openai.com,REJECT', rules)
        self.assertNotIn('DOMAIN-SUFFIX,openai.com,DIRECT', rules)
        self.assertIn('DOMAIN,api.anthropic.com,REJECT', rules)
        self.assertNotIn('DOMAIN,api.anthropic.com,DIRECT', rules)
        self.assertIn('DOMAIN-SUFFIX,openrouter.ai,REJECT', rules)
        self.assertNotIn('DOMAIN-SUFFIX,openrouter.ai,DIRECT', rules)
        # Non-AI direct rule must be preserved
        self.assertIn('DOMAIN-SUFFIX,ru,DIRECT', rules)

        # Parity with verge script
        script = Path(__file__).resolve().parents[1] / 'scripts/verge_routing.js'
        js = "const fs=require('fs'),vm=require('vm');let c={};vm.createContext(c);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),c);console.log(JSON.stringify(c.main(JSON.parse(fs.readFileSync(0,'utf8')))));"
        test_input = {
            'proxy-groups': [
                {'name': '🤖 Auto-AI-Stable', 'type': 'fallback',
                 'proxies': ['[A] 🇺🇸 USA Node', '[B] 🇩🇪 DE Node'],
                 'url': 'https://generativelanguage.googleapis.com'},
                {'name': '🤖 AI-Services', 'type': 'select',
                 'proxies': ['🤖 AI-Max-Trust', 'REJECT']}
            ],
            'rules': [
                'DOMAIN-SUFFIX,openai.com,DIRECT',
                'DOMAIN,api.anthropic.com,DIRECT',
                'DOMAIN-SUFFIX,openrouter.ai,DIRECT',
                'DOMAIN-SUFFIX,ru,DIRECT',
                'MATCH,PROXY'
            ]
        }
        result = subprocess.run(['node', '-e', js, str(script)], input=json.dumps(test_input),
                                text=True, encoding='utf-8', capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout), optimized)

    def test_ai_max_trust_single_us_node_falls_back_to_candidates(self):
        cfg = {
            'proxy-groups': [
                {'name': '🤖 Auto-AI-Stable', 'type': 'fallback',
                 'proxies': ['[A] 🇺🇸 USA Solo', '[B] 🇩🇪 Germany Node', '[C] 🇫🇮 Finland Node'],
                 'url': 'https://generativelanguage.googleapis.com'},
                {'name': '🤖 AI-Services', 'type': 'select',
                 'proxies': ['🤖 AI-Max-Trust', 'REJECT']}
            ],
            'rules': ['MATCH,PROXY']
        }
        optimized = optimize_routing(cfg)
        mt_group = next(g for g in optimized['proxy-groups'] if g['name'] == '🤖 AI-Max-Trust')
        self.assertGreaterEqual(len(mt_group['proxies']), 2)
        self.assertEqual(mt_group['proxies'][0], '[A] 🇺🇸 USA Solo')
        self.assertIn('[B] 🇩🇪 Germany Node', mt_group['proxies'])

        # Aegis-Google-AI fallback group should also have redundant failovers and cover gemini.google.com
        google_ai = next(g for g in optimized['proxy-groups'] if g['name'] == 'Aegis-Google-AI')
        self.assertGreaterEqual(len(google_ai['proxies']), 2)
        rules = optimized.get('rules', [])
        self.assertIn('DOMAIN-SUFFIX,gemini.google.com,Aegis-Google-AI', rules)

        # Parity with verge script
        script = Path(__file__).resolve().parents[1] / 'scripts/verge_routing.js'
        js = "const fs=require('fs'),vm=require('vm');let c={};vm.createContext(c);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),c);console.log(JSON.stringify(c.main(JSON.parse(fs.readFileSync(0,'utf8')))));"
        result = subprocess.run(['node', '-e', js, str(script)], input=json.dumps(cfg),
                                text=True, encoding='utf-8', capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout), optimized)

    def test_preserves_ai_selection_upgrades_legacy_groups_and_decouples_youtube(self):
        cfg = {
            'proxy-groups': [
                {'name': 'PROXY', 'type': 'select', 'proxies': ['Auto-Fallback', '🤖 AI-Services', '🎬 YouTube']},
                {'name': 'Auto-Fallback', 'type': 'fallback', 'proxies': ['[A] 🇺🇸 USA', '[B] 🇫🇮 Finland'],
                 'url': 'http://cp.cloudflare.com/generate_204'},
                {'name': '🛡️ Mobile-Bypass', 'type': 'url-test', 'proxies': ['[B] 🇫🇮 Finland'],
                 'url': 'http://cp.cloudflare.com/generate_204'},
                {'name': '🤖 Auto-AI-Stable', 'type': 'fallback', 'proxies': ['[A] 🇺🇸 USA', '[C] 🇩🇪 Germany'],
                 'url': 'https://generativelanguage.googleapis.com'},
                {'name': '🤖 AI-Services', 'type': 'select',
                 'proxies': ['[C] 🇩🇪 Germany', '🤖 AI-Max-Trust', 'REJECT']},
                {'name': '🎬 YouTube', 'type': 'url-test', 'proxies': ['[B] 🇫🇮 Finland', '[C] 🇩🇪 Germany'],
                 'url': 'https://www.youtube.com/generate_204', 'interval': 30, 'timeout': 3000, 'tolerance': 50},
                {'name': '✈️ Telegram', 'type': 'fallback', 'proxies': ['[B] 🇫🇮 Finland', '[C] 🇩🇪 Germany'],
                 'url': 'http://cp.cloudflare.com/generate_204', 'interval': 30, 'timeout': 3000},
            ],
            'dns': {'nameserver-policy': {'+.ru': '77.88.8.8'}},
            'rules': [
                'GEOSITE,google,🤖 AI-Services',
                'GEOIP,google,🤖 AI-Services',
                'GEOSITE,youtube,🎬 YouTube',
                'MATCH,PROXY',
            ],
        }
        optimized = optimize_routing(copy.deepcopy(cfg))
        groups = {g['name']: g for g in optimized['proxy-groups']}

        # 1. Profile persistence is enabled
        self.assertEqual(optimized.get('profile'), {'store-selected': True, 'store-fake-ip': True})

        # 2. User ordering in 🤖 AI-Services is preserved (🤖 AI-Max-Trust is NOT forced to index 0)
        self.assertEqual(groups['🤖 AI-Services']['proxies'][0], '[C] 🇩🇪 Germany')
        self.assertIn('🤖 AI-Max-Trust', groups['🤖 AI-Services']['proxies'])

        # 3. Legacy url-test / fallback UI categories are wrapped in select + hidden auto-group
        self.assertEqual(groups['🎬 YouTube']['type'], 'select')
        self.assertEqual(groups['🎬 YouTube']['proxies'][0], '🎬 Auto-YouTube-Fast')
        self.assertTrue(groups['🎬 Auto-YouTube-Fast']['hidden'])
        self.assertEqual(groups['✈️ Telegram']['type'], 'select')
        self.assertEqual(groups['✈️ Telegram']['proxies'][0], '✈️ Auto-TG-Stable')
        self.assertTrue(groups['✈️ Auto-TG-Stable']['hidden'])

        # 4. Legacy GEOSITE/GEOIP google rules are relocated out of 🤖 AI-Services and after YouTube
        rules = optimized['rules']
        self.assertNotIn('GEOSITE,google,🤖 AI-Services', rules)
        self.assertNotIn('GEOIP,google,🤖 AI-Services', rules)
        self.assertLess(rules.index('GEOSITE,youtube,🎬 YouTube'), rules.index('GEOSITE,google,PROXY'))
        self.assertLess(rules.index('GEOIP,google,PROXY,no-resolve'), rules.index('MATCH,PROXY'))

        # 5. Antigravity companion hosts & stale Aegis-Google-AI cleanup + DNS policy coverage
        self.assertIn('DOMAIN,aicode.googleapis.com,Aegis-Antigravity', rules)
        self.assertIn('DOMAIN,antigravity-unleash.goog,Aegis-Antigravity', rules)
        self.assertIn('DOMAIN,play.googleapis.com,Aegis-Antigravity', rules)
        self.assertIn('DOMAIN,accounts.google.com,Aegis-Antigravity', rules)
        self.assertIn('DOMAIN,www.googleapis.com,Aegis-Antigravity', rules)
        self.assertEqual(
            optimized['dns']['nameserver-policy'].get('+.aicode.googleapis.com'),
            'https://dns.google/dns-query#🤖 AI-Max-Trust',
        )

        # 6. Idempotent & 100% parity with scripts/verge_routing.js
        reapplied = optimize_routing(copy.deepcopy(optimized))
        self.assertEqual(reapplied, optimized)
        script = Path(__file__).resolve().parents[1] / 'scripts/verge_routing.js'
        js = "const fs=require('fs'),vm=require('vm');let c={};vm.createContext(c);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),c);console.log(JSON.stringify(c.main(JSON.parse(fs.readFileSync(0,'utf8')))));"
        result = subprocess.run(['node', '-e', js, str(script)], input=json.dumps(cfg),
                                text=True, encoding='utf-8', capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout), optimized)

    def test_stale_google_ai_domain_migrates_cleanly_to_antigravity(self):
        cfg = {
            'proxy-groups': [
                {'name': '🤖 Auto-AI-Stable', 'type': 'fallback',
                 'proxies': ['[A] 🇺🇸 USA 1', '[B] 🇺🇸 USA 2'],
                 'url': 'https://generativelanguage.googleapis.com'},
                {'name': '🤖 AI-Services', 'type': 'select',
                 'proxies': ['🤖 AI-Max-Trust', 'REJECT']},
            ],
            'rules': [
                'DOMAIN,www.googleapis.com,Aegis-Google-AI',
                'DOMAIN-SUFFIX,www.googleapis.com,Aegis-Google-AI',
                'MATCH,PROXY',
            ],
        }
        optimized = optimize_routing(copy.deepcopy(cfg))
        self.assertNotIn('DOMAIN,www.googleapis.com,Aegis-Google-AI', optimized['rules'])
        self.assertNotIn('DOMAIN-SUFFIX,www.googleapis.com,Aegis-Google-AI', optimized['rules'])
        self.assertIn('DOMAIN,www.googleapis.com,Aegis-Antigravity', optimized['rules'])
        script = Path(__file__).resolve().parents[1] / 'scripts/verge_routing.js'
        js = "const fs=require('fs'),vm=require('vm');let c={};vm.createContext(c);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),c);console.log(JSON.stringify(c.main(JSON.parse(fs.readFileSync(0,'utf8')))));"
        result = subprocess.run(['node', '-e', js, str(script)], input=json.dumps(cfg),
                                text=True, encoding='utf-8', capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout), optimized)



