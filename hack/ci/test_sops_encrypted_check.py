"""Tests for sops-encrypted-check.py on fake repos with fake secrets (no key, nothing decrypted).
Run: python3 hack/ci/test_sops_encrypted_check.py"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).with_name('sops-encrypted-check.py')
RULES = """creation_rules:
  - path_regex: apps/.*\\.sops\\.ya?ml
    encrypted_regex: "^(data|stringData)$"
    key_groups: [{age: [age1fake]}]
  - path_regex: talos/.*\\.sops\\.ya?ml
    key_groups: [{age: [age1fake]}]
"""
SECRET = 'hunter2-fake-secret'


def enc(tag='AAAA'):
    return 'ENC[AES256_GCM,data:%s,iv:AAAA,tag:BBBB,type:str]' % tag


META = """sops:
    age:
        - recipient: age1fake
          enc: x
    lastmodified: "2026-12-21T00:00:00Z"
    mac: %s
    version: 3.12.1
"""
HEAD = "apiVersion: v1\nkind: Secret\nmetadata:\n    name: x\n"


class SopsCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / '.sops.yaml').write_text(RULES)

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def run_check(self):
        r = subprocess.run([sys.executable, str(CHECK), str(self.root)], capture_output=True, text=True)
        self.assertNotIn(SECRET, r.stdout + r.stderr, 'a value was printed')
        return r.returncode, r.stdout

    def test_valid_file_passes(self):
        self.put('apps/a.sops.yaml', HEAD + 'stringData:\n    k: %s\n' % enc() + META % enc('MAC'))
        rc, out = self.run_check()
        self.assertEqual(rc, 0, out)
        self.assertIn('1 files checked, 0 failed', out)

    def test_plaintext_file_fails(self):
        self.put('apps/a.sops.yaml', HEAD + 'stringData:\n    k: %s\n' % SECRET + META % enc('MAC'))
        rc, out = self.run_check()
        self.assertEqual(rc, 1)
        self.assertIn('apps/a.sops.yaml: stringData.k: plaintext value', out)

    def test_partly_plaintext_fails_only_that_key(self):
        self.put('apps/a.sops.yaml', HEAD + 'stringData:\n    ok: %s\n    bad: %s\n    l:\n        - %s\n' % (enc(), SECRET, SECRET) + META % enc('MAC'))
        rc, out = self.run_check()
        self.assertEqual(rc, 1)
        self.assertIn('stringData.bad', out)
        self.assertIn('stringData.l[0]', out)
        self.assertNotIn('stringData.ok', out)

    def test_value_outside_regex_is_not_flagged(self):
        self.put('apps/a.sops.yaml', HEAD + 'stringData:\n    k: %s\n' % enc() + META % enc('MAC'))
        self.assertEqual(self.run_check()[0], 0)

    def test_enc_with_trailing_text_fails(self):
        self.put('apps/a.sops.yaml', HEAD + 'stringData:\n    k: "%s %s"\n' % (enc(), SECRET) + META % enc('MAC'))
        self.assertEqual(self.run_check()[0], 1)

    def test_missing_mac_fails(self):
        self.put('apps/a.sops.yaml', HEAD + 'stringData:\n    k: %s\n' % enc() + (META % enc()).replace('    mac: %s\n' % enc(), ''))
        rc, out = self.run_check()
        self.assertEqual(rc, 1)
        self.assertIn('sops.mac', out)

    def test_plaintext_mac_fails(self):
        self.put('apps/a.sops.yaml', HEAD + 'stringData:\n    k: %s\n' % enc() + META % 'notenc')
        self.assertEqual(self.run_check()[0], 1)

    def test_no_recipient_fails(self):
        self.put('apps/a.sops.yaml', HEAD + 'stringData:\n    k: %s\nsops:\n    mac: %s\n' % (enc(), enc('MAC')))
        rc, out = self.run_check()
        self.assertEqual(rc, 1)
        self.assertIn('no recipient', out)

    def test_no_sops_block_fails(self):
        self.put('apps/a.sops.yaml', HEAD + 'stringData:\n    k: %s\n' % SECRET)
        self.assertEqual(self.run_check()[0], 1)

    def test_whole_file_when_rule_has_no_regex(self):
        self.put('talos/t.sops.yaml', 'cluster:\n    id: %s\n    secret: %s\n' % (enc(), SECRET) + META % enc('MAC'))
        rc, out = self.run_check()
        self.assertEqual(rc, 1)
        self.assertIn('cluster.secret', out)

    def test_default_unencrypted_suffix_is_exempt_other_is_not(self):
        self.put('talos/t.sops.yaml', 'a:\n    note_unencrypted: plain\n    k: %s\n' % enc() + (META % enc('MAC')) + '    unencrypted_suffix: _unencrypted\n')
        self.assertEqual(self.run_check()[0], 0)
        self.put('talos/t.sops.yaml', 'a:\n    k: %s\n' % enc() + (META % enc('MAC')) + '    unencrypted_suffix: _x\n')
        self.assertEqual(self.run_check()[0], 1)

    def test_empty_file_fails(self):
        self.put('apps/a.sops.yaml', '')
        self.assertEqual(self.run_check()[0], 1)

    def test_unparsable_file_fails_without_leaking(self):
        self.put('apps/a.sops.yaml', 'stringData:\n  k: [%s\n  : :\n' % SECRET)
        rc, out = self.run_check()
        self.assertEqual(rc, 1)
        self.assertIn('unparsable', out)

    def test_duplicate_key_fails(self):
        self.put('apps/a.sops.yaml', HEAD + 'stringData:\n    k: %s\n    k: %s\n' % (SECRET, enc()) + META % enc('MAC'))
        self.assertEqual(self.run_check()[0], 1)

    def test_multi_document_each_needs_sops(self):
        good = HEAD + 'stringData:\n    k: %s\n' % enc() + META % enc('MAC')
        self.put('apps/a.sops.yaml', good + '---\n' + HEAD + 'stringData:\n    k: %s\n' % SECRET)
        rc, out = self.run_check()
        self.assertEqual(rc, 1)
        self.assertIn('doc 2', out)
        self.put('apps/a.sops.yaml', good + '---\n' + good)
        self.assertEqual(self.run_check()[0], 0)

    def test_json_and_binary_and_env(self):
        self.put('apps/j.sops.json', '{"data": "%s", "sops": {"age": [{"recipient": "age1fake"}], "mac": "%s"}}' % (SECRET, enc('MAC')))
        self.assertEqual(self.run_check()[0], 1)
        self.put('apps/j.sops.json', '{"data": "%s", "sops": {"age": [{"recipient": "age1fake"}], "mac": "%s"}}' % (enc(), enc('MAC')))
        self.assertEqual(self.run_check()[0], 1, 'json under a yaml-only rule has no matching rule')
        self.put('apps/e.sops.env', 'K=%s\nsops_mac=%s\nsops_age__list_0__map_recipient=age1fake\n' % (SECRET, enc('MAC')))
        self.assertEqual(self.run_check()[0], 1)

    def test_env_valid_and_unsupported_format(self):
        (self.root / '.sops.yaml').write_text(RULES + "  - path_regex: env/.*\n    key_groups: [{age: [age1fake]}]\n")
        self.put('env/e.sops.env', 'K=%s\nsops_mac=%s\nsops_age__list_0__map_recipient=age1fake\n' % (enc(), enc('MAC')))
        self.assertEqual(self.run_check()[0], 0)
        self.put('env/i.sops.ini', '[a]\nk=%s\n' % SECRET)
        rc, out = self.run_check()
        self.assertEqual(rc, 1)
        self.assertIn('unsupported format', out)

    def test_sops_named_file_without_rule_fails(self):
        self.put('elsewhere/a.sops.yaml', HEAD + 'stringData:\n    k: %s\n' % enc() + META % enc('MAC'))
        rc, out = self.run_check()
        self.assertEqual(rc, 1)
        self.assertIn('no .sops.yaml creation_rule', out)

    def test_documented_exception_skips(self):
        self.put('apps/a.sops.yaml', 'plain: %s\n' % SECRET)
        self.put('hack/ci/sops-encrypted-exceptions.txt', '# test fixture, reason here\napps/a.sops.yaml  # fixture\n')
        rc, out = self.run_check()
        self.assertIn('documented exception', out)
        self.assertEqual(rc, 1, 'nothing checked is not a pass')

    def test_nothing_checked_is_not_a_pass(self):
        self.assertEqual(self.run_check()[0], 1)

    def test_broken_sops_yaml_fails_closed(self):
        (self.root / '.sops.yaml').write_text('creation_rules: [')
        self.assertEqual(self.run_check()[0], 1)


if __name__ == '__main__':
    unittest.main()
