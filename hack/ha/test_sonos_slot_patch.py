#!/usr/bin/env python3
"""Run with python3 hack/ha/test_sonos_slot_patch.py."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


PATCH = Path(__file__).with_name("sonos_slot_patch.py")
PORT = "      - switch.sonos_port\n"
OTHER_SCRIPT = """other:
  alias: 15 Sonos-stekkers
  sequence:
  - target:
      entity_id:
      - switch.sonos_port
"""
SCRIPTS = """sonos_alles_uit:
  alias: 15 Sonos-stekkers
  sequence:
  - target:
      entity_id:
      - switch.sonos_port
      - switch.energy_socket_12
    action: switch.turn_off
sonos_power_cycle:
  variables:
    aantal: "{{ 15 }}"
    delay: 15
  sequence:
  - target:
      entity_id:
      - switch.energy_socket_12
      - switch.sonos_port
    action: switch.turn_off
  - target:
      entity_id:
      - switch.sonos_port
      - switch.energy_socket_13
    action: switch.turn_on
"""
PATCHED_SCRIPTS = (SCRIPTS.replace(PORT, "").replace("15 Sonos", "14 Sonos")
                   .replace("{{ 15 }}", "{{ 14 }}") + OTHER_SCRIPT)

CONDITION = r"\n   and is_state('switch.energy_socket_11', 'off')"
PHRASE = " en de\n    platenspeler-versterker uit is"
AUTOMATION = r"""- id: extreme_price_mode
  description: 'Als de muziek stopt en de
    platenspeler-versterker uit is; één keer.'
  triggers:
  - trigger: state
    entity_id: switch.energy_socket_11
    to: 'on'
  actions:
  - variables:
      entiteiten: "{{ basis + ([subwoofer] if not is_state('media_player.woonkamer',
        'playing')\n   and is_state('switch.energy_socket_11', 'off') else [])
        }}"
"""
OTHER_AUTOMATION = """- id: extreme_price_mode_other
  description: 'Stop en de platenspeler-versterker uit is; test.'
  variables:
    test: "{{ active and is_state('switch.energy_socket_11', 'off') }}"
"""
PATCHED_AUTOMATIONS = AUTOMATION.replace(CONDITION, "").replace(PHRASE, "") + OTHER_AUTOMATION


class SonosPatch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.scripts = self.directory / "scripts.yaml"
        self.automations = self.directory / "automations.yaml"
        self.scripts.write_bytes((SCRIPTS + OTHER_SCRIPT).encode())
        self.automations.write_bytes((AUTOMATION + OTHER_AUTOMATION).encode())

    def cli(self, *args, status=0):
        result = subprocess.run([sys.executable, str(PATCH), str(self.directory), *args],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, status, result.stderr or result.stdout)
        return result

    def snapshot(self):
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.directory.iterdir()}

    def test_preview_and_write(self):
        original = self.snapshot()
        diff = self.cli().stdout
        self.assertEqual(self.snapshot(), original)
        for name in original:
            self.assertIn(f"--- a/{name}\n+++ b/{name}\n@@", diff)
        self.assertIn("-      - switch.sonos_port\n", diff)
        self.assertIn("+        'playing') else [])", diff)
        self.assertEqual(self.cli("--write").stdout, diff)
        self.assertEqual(self.scripts.read_bytes(), PATCHED_SCRIPTS.encode())
        self.assertEqual(self.automations.read_bytes(), PATCHED_AUTOMATIONS.encode())

    def test_second_run(self):
        self.cli("--write")
        patched = self.snapshot()
        self.assertEqual(self.cli("--write").stdout.strip(), "already patched")
        self.assertEqual(self.snapshot(), patched)

    def test_folded_conditions_without_description_phrase(self):
        for condition in (" and is_state('switch.energy_socket_11', 'off')",
                          "\n        and\n        is_state(\\n'switch.energy_socket_11'\n        ,\\n'off' )",
                          r"\nand\nis_state\n(\n'switch.energy_socket_11'\n,\n'off'\n)"):
            with self.subTest(condition=condition):
                folded = AUTOMATION.replace(PHRASE, "").replace(CONDITION, condition)
                self.automations.write_bytes((folded + OTHER_AUTOMATION).encode())
                self.cli("--write")
                self.assertEqual(self.automations.read_bytes(), PATCHED_AUTOMATIONS.encode())

    def test_folding_around_the_condition_is_preserved(self):
        def fold(text):
            return (text.replace("if not is_state(", "if\\n not\n        is_state (\\n")
                    .replace(" else []", "\\n else\n        []"))

        self.automations.write_bytes(fold(AUTOMATION).encode())
        self.cli("--write")
        expected = fold(AUTOMATION.replace(CONDITION, "").replace(PHRASE, ""))
        self.assertEqual(self.automations.read_bytes(), expected.encode())
        self.assertEqual(self.cli().stdout.strip(), "already patched")

    def test_partial_patch_crlf_and_no_final_newline(self):
        def crlf(text):
            return text.rstrip("\n").replace("\n", "\r\n").encode()

        self.scripts.write_bytes(crlf(SCRIPTS.replace(PORT, "", 1) + OTHER_SCRIPT))
        self.automations.write_bytes(crlf(AUTOMATION.replace(CONDITION, "") + OTHER_AUTOMATION))
        self.cli("--write")
        self.assertEqual(self.scripts.read_bytes(), crlf(PATCHED_SCRIPTS))
        self.assertEqual(self.automations.read_bytes(), crlf(PATCHED_AUTOMATIONS))

    def assert_refused(self, path, text):
        path.write_bytes(text.encode())
        original = self.snapshot()
        result = self.cli("--write", status=2)
        self.assertIn(path.name, result.stderr)
        self.assertEqual(self.snapshot(), original)

    def test_refuse_scripts(self):
        for reason, text in {
            "missing block": SCRIPTS.replace("sonos_power_cycle:", "other:"),
            "duplicate block": SCRIPTS + SCRIPTS,
            "extra item": SCRIPTS.replace(PORT, PORT * 2, 1),
            "one in cycle": SCRIPTS.replace(PORT, "", 2),
            "empty list": SCRIPTS.replace("      - switch.energy_socket_12\n", "      # empty\n", 1),
            "explicit empty list": SCRIPTS + "  target:\n    entity_id: []\n",
            "other form": SCRIPTS.replace(PORT, '      - "switch.sonos_port"\n', 1),
        }.items():
            with self.subTest(reason=reason):
                self.assert_refused(self.scripts, text)

    def test_refuse_automations_before_writing_scripts(self):
        for reason, text in {
            "missing block": OTHER_AUTOMATION,
            "duplicate block": AUTOMATION + AUTOMATION,
            "two conditions": AUTOMATION.replace(CONDITION, CONDITION * 2),
            "unexpected state": AUTOMATION.replace("'off'", "'on'"),
            "changed quotes": AUTOMATION.replace("'switch.energy_socket_11'", r'\"switch.energy_socket_11\"'),
            "missing marker": AUTOMATION.replace(CONDITION, "").replace("[subwoofer]", "[]"),
        }.items():
            with self.subTest(reason=reason):
                self.assert_refused(self.automations, text)


if __name__ == "__main__":
    unittest.main()
