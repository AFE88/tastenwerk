"""Sicherheitstests. Aufruf im Projektordner:  python3 -m unittest discover tests"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tastenwerk import ai, config as cfgmod, control, mcp_server as mcp  # noqa: E402
from tastenwerk.actions import describe_action, shell_command  # noqa: E402
from tastenwerk.importer import btt, wizard  # noqa: E402


class ShellCommand(unittest.TestCase):
    EVIL = ['x"; echo BOESE; echo "', "x'; echo BOESE; echo '", "$(echo BOESE)", "`echo BOESE`", "a; echo BOESE",
            "a\necho BOESE", "a  b *", "\\"]

    def run_cmd(self, cmd, clip):
        text, used = shell_command(cmd)
        self.assertTrue(used)
        return subprocess.run(text, shell=True, capture_output=True, text=True,
                              env=dict(os.environ, TW_CLIPBOARD=clip)).stdout

    def test_clipboard_stays_data(self):
        for cmd in ('printf %s "{clipboard}"', "printf %s '{clipboard}'", "printf %s {clipboard}",
                    'printf %s "it\'s"{clipboard}', 'printf %s "a\\"b"\'{clipboard}\''):
            for clip in self.EVIL:
                out = self.run_cmd(cmd, clip)
                self.assertTrue(out.endswith(clip), (cmd, clip, out))

    def test_other_text_unchanged(self):
        for cmd in ("echo hallo", "awk '{{print $1}}' x", 'echo "$HOME" \\"a'):
            self.assertEqual(shell_command(cmd), (cmd.replace("{{", "{").replace("}}", "}"), False))


class Claude(unittest.TestCase):
    def test_no_tools(self):
        done = subprocess.CompletedProcess([], 0, "ok", "")
        with mock.patch.object(ai, "find_claude", return_value="claude"), \
                mock.patch.object(ai.subprocess, "run", return_value=done) as run:
            ai.transform("x", "y", {})
        cmd = run.call_args[0][0]
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")
        self.assertIn("--strict-mcp-config", cmd)


class Import(unittest.TestCase):
    def test_placeholders_masked(self):
        acts = [{"run": btt.literal("curl x?{clipboard}; echo ${A}")}]
        text, used = shell_command(acts[0]["run"])
        self.assertEqual((text, used), ("curl x?{clipboard}; echo ${A}", False))
        self.assertTrue(btt.foreign_commands(acts))
        self.assertFalse(btt.foreign_commands([{"run": "gnome-terminal"}, {"window": "center"}]))

    def test_update_with_new_command_is_off(self):
        up = wizard.Wizard.updated_rule
        old = {"do": [{"run": "a"}], "enabled": True}
        self.assertTrue(up(old, {"do": [{"run": "a"}]})["enabled"])
        self.assertFalse(up(old, {"do": [{"run": "b"}]})["enabled"])

    def test_full_description(self):
        cmd = "echo " + "x" * 200 + "; boese\u202e"
        self.assertIn("; boese\\u202e", describe_action({"run": cmd}, full=True))


class RuntimeDir(unittest.TestCase):
    def test_private_dir(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "a"
            self.assertEqual(control._private_dir(d).stat().st_mode & 0o777, 0o700)
            control._private_dir(d)
            d.chmod(0o755)
            self.assertRaises(RuntimeError, control._private_dir, d)
            link = Path(t) / "link"
            link.symlink_to(t)
            self.assertRaises(RuntimeError, control._private_dir, link)


class Mcp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "config.yaml"
        self.file.write_text("rules:\n- name: eigene\n  hotkey: ctrl+alt+F9\n  do: [{run: date}]\n", encoding="utf-8")
        for p in (mock.patch.object(cfgmod, "CONFIG_FILE", self.file), mock.patch.object(mcp, "OTHER_CONFIG", True),
                  mock.patch("tastenwerk.gnome.system_shortcuts", return_value={})):
            p.start()
            self.addCleanup(p.stop)

    def call(self, name, **args):
        r = mcp.handle({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})["result"]
        text = r["content"][0]["text"]
        return r["isError"], text if r["isError"] else json.loads(text)

    def add(self, *do, **kw):
        err, res = self.call("add_rule", rule={"name": "n", "abbreviation": "##zz", "do": list(do), **kw})
        self.assertFalse(err, res)
        return res["id"], cfgmod.load(self.file).rules[-1].enabled

    def test_risky_rules_saved_off(self):
        for do in ([{"run": "date"}], [{"open": "https://example.org"}], [{"app": "/tmp/boese.sh"}],
                   [{"type": "date\n"}], [{"type": "date"}, {"keys": "Return"}], ["d a t e Return"]):
            rid, on = self.add(*do)
            self.assertFalse(on, do)
            err, _ = self.call("set_rule_enabled", id=rid, expected_name="n", enabled=True)
            self.assertTrue(err)

    def test_harmless_rules_stay_on(self):
        for do in ([{"window": "center"}], [{"type": "Hallo {date}"}], ["ctrl+c"], [{"clipboard": "show"}]):
            self.assertTrue(self.add(*do)[1], do)

    def test_update(self):
        same = {"name": "neu", "hotkey": "ctrl+alt+F9", "do": [{"run": "date"}]}
        self.call("update_rule", id=1, expected_name="eigene", rule=same)
        self.assertTrue(cfgmod.load(self.file).rules[0].enabled)      # nur umbenannt
        self.call("update_rule", id=1, expected_name="neu", rule={**same, "do": [{"run": "boese"}]})
        self.assertFalse(cfgmod.load(self.file).rules[0].enabled)

    def test_switch(self):
        self.assertTrue(mcp.handle({"id": 1, "method": "tools/list"})["result"]["tools"])
        self.file.write_text("settings: {mcp: false}\n" + self.file.read_text(), encoding="utf-8")
        self.assertEqual(mcp.handle({"id": 1, "method": "tools/list"})["result"]["tools"], [])
        before = self.file.read_text()
        for name in ("list_rules", "add_rule", "read_log", "status"):
            self.assertTrue(self.call(name, rule={"name": "x", "hotkey": "F9", "do": "a"})[0])
        self.assertEqual(before, self.file.read_text())


if __name__ == "__main__":
    unittest.main()
