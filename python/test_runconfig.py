# modified using Claude Code with Opus 4.8 by H. Schellman on 2026-12-08 at 03:31 UTC
"""
Unit tests for runconfig.py (the standalone CLI/config settings resolver).

Dependency-free: uses only the standard library, imports NO ROOT, and can be
run as

    python3 -m unittest python/test_runconfig.py
    python3 python/test_runconfig.py

The core tests exercise the generic resolver directly. A final test also pulls
in tuple_dumper's real _settings_spec() and checks it still reproduces the
tool's historical inline resolution formulas across a large matrix of
(args, config, env) combinations; that one is skipped automatically if the
module cannot be imported here (e.g. ROOT is not installed).
"""

import os
import sys
import random
import itertools
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import runconfig as rc


class Args(object):
    """Stand-in for an argparse.Namespace."""
    def __init__(self, **kw):
        self.__dict__.update(kw)


class PresenceTests(unittest.TestCase):
    def test_not_none(self):
        self.assertTrue(rc.not_none(0))
        self.assertTrue(rc.not_none(""))
        self.assertTrue(rc.not_none(False))
        self.assertFalse(rc.not_none(None))

    def test_truthy(self):
        self.assertTrue(rc.truthy(1))
        self.assertTrue(rc.truthy("x"))
        for falsey in (None, "", 0, False, []):
            self.assertFalse(rc.truthy(falsey))


class SourceTests(unittest.TestCase):
    def test_cli(self):
        a = Args(floor=-5)
        self.assertEqual(rc.Cli("floor").lookup(a, {}, {}), (True, -5))
        self.assertEqual(rc.Cli("missing").lookup(a, {}, {}), (False, None))

    def test_cli_present_predicate(self):
        a = Args(label="")
        self.assertEqual(rc.Cli("label").lookup(a, {}, {}), (True, ""))
        self.assertEqual(
            rc.Cli("label", present=rc.truthy).lookup(a, {}, {}), (False, ""))

    def test_config(self):
        self.assertEqual(rc.Config("n").lookup(None, {"n": 7}, {}), (True, 7))
        self.assertEqual(rc.Config("n").lookup(None, {"n": None}, {}),
                         (False, None))
        self.assertEqual(rc.Config("missing").lookup(None, {}, {}),
                         (False, None))
        # config may be None (treated as absent for this source)
        self.assertEqual(rc.Config("n").lookup(None, None, {}), (False, None))

    def test_config_truthy(self):
        src = rc.Config("nbins", present=rc.truthy)
        self.assertEqual(src.lookup(None, {"nbins": 0}, {}), (False, 0))
        self.assertEqual(src.lookup(None, {"nbins": 50}, {}), (True, 50))

    def test_env(self):
        src = rc.Env("FOO")
        self.assertEqual(src.lookup(None, {}, {"FOO": "bar"}), (True, "bar"))
        self.assertEqual(src.lookup(None, {}, {"FOO": ""}), (False, ""))
        self.assertEqual(src.lookup(None, {}, {}), (False, None))

    def test_const(self):
        self.assertEqual(rc.Const(42).lookup(None, {}, {}), (True, 42))
        self.assertEqual(rc.Const(None).lookup(None, {}, {}), (True, None))


class SettingTests(unittest.TestCase):
    def test_cli_first(self):
        s = rc.Setting("floor", [rc.Cli("floor"), rc.Config("floor")])
        self.assertEqual(s.resolve(Args(floor=-5), {"floor": -9}, {}), -5)
        self.assertEqual(s.resolve(Args(floor=None), {"floor": -9}, {}), -9)

    def test_config_first(self):
        s = rc.Setting("nbins",
                       [rc.Config("nbins", present=rc.truthy), rc.Cli("nbins")])
        # config wins when truthy
        self.assertEqual(s.resolve(Args(nbins=50), {"nbins": 25}, {}), 25)
        # config 0 is falsey -> falls through to the flag
        self.assertEqual(s.resolve(Args(nbins=50), {"nbins": 0}, {}), 50)
        # neither -> None default
        self.assertIsNone(s.resolve(Args(nbins=None), {"nbins": None}, {}))

    def test_default(self):
        s = rc.Setting("ceiling", [rc.Cli("ceiling"), rc.Config("ceiling")],
                       default=1e12)
        self.assertEqual(s.resolve(Args(ceiling=None), {"ceiling": None}, {}),
                         1e12)
        self.assertEqual(s.resolve(Args(ceiling=None), {"ceiling": 5.0}, {}),
                         5.0)

    def test_env_fallback(self):
        s = rc.Setting("input1",
                       [rc.Cli("input1", present=rc.truthy),
                        rc.Config("input1", present=rc.truthy),
                        rc.Env("THEFILE")])
        self.assertEqual(
            s.resolve(Args(input1=""), {"input1": ""}, {"THEFILE": "e.root"}),
            "e.root")
        self.assertEqual(
            s.resolve(Args(input1="c.root"), {"input1": "x"}, {}), "c.root")
        self.assertIsNone(s.resolve(Args(input1=None), {"input1": None}, {}))

    def test_cast(self):
        s = rc.Setting("n", [rc.Cli("n")], cast=int)
        self.assertEqual(s.resolve(Args(n="12"), {}, {}), 12)
        # cast is not applied to None
        s2 = rc.Setting("n", [rc.Cli("n")], cast=int)
        self.assertIsNone(s2.resolve(Args(n=None), {}, {}))


class ResolveTests(unittest.TestCase):
    def test_resolve_namespace(self):
        settings = [
            rc.Setting("floor", [rc.Cli("floor"), rc.Config("floor")]),
            rc.Setting("ceiling", [rc.Cli("ceiling")], default=1e12),
        ]
        ns = rc.resolve(Args(floor=-5, ceiling=None), {"floor": -9}, settings,
                        env={})
        self.assertEqual(ns.floor, -5)          # attribute access
        self.assertEqual(ns["ceiling"], 1e12)   # key access
        self.assertIn("floor", ns)
        self.assertEqual(set(ns), {"floor", "ceiling"})
        self.assertEqual(ns.as_dict(), {"floor": -5, "ceiling": 1e12})

    def test_config_none(self):
        settings = [rc.Setting("x", [rc.Config("x")], default=1)]
        self.assertEqual(rc.resolve(Args(), None, settings, env={}).x, 1)

    def test_default_env_is_os_environ(self):
        key = "RUNCONFIG_TEST_ENVVAR"
        os.environ[key] = "hit"
        try:
            s = [rc.Setting("v", [rc.Env(key)])]
            self.assertEqual(rc.resolve(Args(), {}, s).v, "hit")
        finally:
            del os.environ[key]


# --- tuple_dumper spec vs the historical inline formulas --------------------

def _old_tuple_dumper_formulas(args, config, env):
    """The resolution exactly as main() used to compute it inline."""
    out = {}
    out["nbins"] = config["nbins"] if config["nbins"] else args.nbins
    out["floor"] = args.floor if args.floor is not None else config["floor"]
    ceiling = args.ceiling if args.ceiling is not None else config["ceiling"]
    out["ceiling"] = 1e12 if ceiling is None else ceiling
    out["omit_arrays"] = (config["omit_arrays"]
                          if config["omit_arrays"] is not None
                          else args.omit_arrays)
    out["omit_sz"] = (config["omit_sz"] if config["omit_sz"] is not None
                      else args.omit_sz)
    out["limit"] = (args.limit if args.limit is not None
                    else config["limit"] if config["limit"] is not None
                    else 50000)
    out["processors"] = (args.processors if args.processors is not None
                         else config["processors"]
                         if config["processors"] is not None else 1)
    out["save_ranges"] = (args.save_ranges if args.save_ranges is not None
                          else config["save_ranges"])
    out["autoscaleN"] = (args.autoscaleN if args.autoscaleN is not None
                         else config["autoscaleN"]
                         if config["autoscaleN"] is not None else 5)
    out["autoscaleX"] = (args.autoscaleX if args.autoscaleX is not None
                         else config["autoscaleX"]
                         if config["autoscaleX"] is not None else "left")
    out["input1"] = args.input1 or config["input1"] or env.get("THENEWESFILE")
    out["input2"] = args.input2 or config["input2"] or env.get("THENEWCCFILE")
    out["label1"] = args.label1 or config["label1"]
    out["label2"] = args.label2 or config["label2"]
    return out


class TupleDumperSpecEquivalenceTests(unittest.TestCase):
    """
    Guard that tuple_dumper._settings_spec() keeps reproducing the old inline
    behaviour. Skipped when tuple_dumper cannot be imported (e.g. no ROOT).
    """

    def setUp(self):
        try:
            import tuple_dumper  # noqa: F401
            self.spec = tuple_dumper._settings_spec()
        except Exception as exc:  # ImportError (no ROOT) or anything at import
            self.skipTest("tuple_dumper not importable here: {}".format(exc))

    def test_matches_old_formulas(self):
        arg_choices = {
            "nbins": [None, 50, 100], "floor": [None, -500.0],
            "ceiling": [None, 2e6], "omit_arrays": [True, False],
            "omit_sz": [True, False], "limit": [None, 0, 100000],
            "processors": [None, 1, 2], "save_ranges": [None, "cli.json"],
            "autoscaleN": [None, 2], "autoscaleX": [None, "off", "both"],
            "input1": [None, "cliA.root"],
            "input2": [None, "cliB.root"], "label1": [None, "A"],
            "label2": [None, "B"],
        }
        cfg_choices = {
            "nbins": [None, 0, 25], "floor": [None, -9999.0],
            "ceiling": [None, 1e5], "omit_arrays": [None, True, False],
            "omit_sz": [None, True, False], "limit": [None, 0, 5000],
            "processors": [None, 1, 2], "save_ranges": [None, "cfg.json"],
            "autoscaleN": [None, 4], "autoscaleX": [None, "left", "right"],
            "input1": [None, "cfg1.root"],
            "input2": [None, "cfg2.root"], "label1": [None, "cfgL1"],
            "label2": [None, "cfgL2"],
        }
        envs = [{}, {"THENEWESFILE": "e1.root", "THENEWCCFILE": "e2.root"}]
        rng = random.Random(1)
        for _ in range(8000):
            a = Args(**{k: rng.choice(v) for k, v in arg_choices.items()})
            c = {k: rng.choice(v) for k, v in cfg_choices.items()}
            e = rng.choice(envs)
            got = rc.resolve(a, c, self.spec, env=e).as_dict()
            self.assertEqual(got, _old_tuple_dumper_formulas(a, c, e),
                             "args={} cfg={} env={}".format(a.__dict__, c, e))


class DumpTests(unittest.TestCase):
    def test_effective_config_drops_include_and_applies_settings(self):
        cfg = {"_comment": "x", "includeJson": "frag.json", "floor": -9999,
               "ceiling": 1e5, "overrides": {"a": {"floor": -1}},
               "ignore": ["Truth:*"], "label1": None}
        ns = rc.resolve(Args(floor=-500, label1="mc"), cfg, [
            rc.Setting("floor", [rc.Cli("floor"), rc.Config("floor")]),
            rc.Setting("label1", [rc.Cli("label1", present=rc.truthy),
                                  rc.Config("label1", present=rc.truthy)]),
        ], env={})
        eff = rc.effective_config(cfg, ns)
        self.assertNotIn("includeJson", eff)          # expanded already -> dropped
        self.assertEqual(eff["floor"], -500)          # resolved setting applied
        self.assertEqual(eff["label1"], "mc")
        self.assertEqual(eff["overrides"], {"a": {"floor": -1}})  # untouched
        self.assertEqual(eff["ignore"], ["Truth:*"])
        self.assertIn("_comment", eff)
        # source dict not mutated
        self.assertIn("includeJson", cfg)
        self.assertIsNone(cfg["label1"])

    def test_effective_config_no_settings(self):
        cfg = {"includeJson": ["a.json", "b.json"], "floor": -9999}
        eff = rc.effective_config(cfg)
        self.assertEqual(eff, {"floor": -9999})

    def test_dump_config_writes_valid_json(self):
        import tempfile
        import json
        cfg = {"includeJson": "frag.json", "floor": -998,
               "ignore": ["Truth:*", "Meta:x"], "overrides": {}}
        d = tempfile.mkdtemp()
        # a nested path that does not exist yet -> dump creates it
        path = os.path.join(d, "run1", "config", "input_config.json")
        returned = rc.dump_config(cfg, path)
        self.assertEqual(returned, path)
        self.assertTrue(os.path.isfile(path))
        with open(path) as fh:
            loaded = json.load(fh)               # must be plain, valid JSON
        self.assertNotIn("includeJson", loaded)
        self.assertEqual(loaded["floor"], -998)
        self.assertEqual(loaded["ignore"], ["Truth:*", "Meta:x"])


class ConfigKeyTests(unittest.TestCase):
    """config_keys() harvesting and check_keys() unknown-key detection."""

    def test_config_keys_harvests_only_config_sources(self):
        spec = [
            rc.Setting("floor", [rc.Cli("floor"), rc.Config("floor")]),
            rc.Setting("nbins", [rc.Config("nbins", present=rc.truthy),
                                 rc.Cli("nbins")]),
            rc.Setting("in1", [rc.Cli("in1"), rc.Config("input1"),
                               rc.Env("THEFILE")]),
            rc.Setting("ceiling", [rc.Const(1e12)]),   # no Config source
        ]
        self.assertEqual(rc.config_keys(spec), {"floor", "nbins", "input1"})

    def test_config_keys_empty(self):
        self.assertEqual(rc.config_keys([]), set())

    def test_check_keys_all_valid_returns_empty(self):
        cfg = {"floor": -1, "ceiling": 10, "_comment": "note", "_x": 1}
        self.assertEqual(rc.check_keys(cfg, {"floor", "ceiling"}), [])

    def test_check_keys_prefix_allows_free_form(self):
        # "_anything" is allowed without being listed; a bare unknown is not.
        self.assertEqual(
            rc.check_keys({"_note": 1, "_help_top_level": "x"}, {"floor"}), [])

    def test_check_keys_fatal_on_unknown(self):
        with self.assertRaises(rc.ConfigKeyError):
            rc.check_keys({"selections": {}}, {"selection", "floor"})

    def test_check_keys_suggests_close_match(self):
        try:
            rc.check_keys({"selections": {}}, {"selection", "floor"})
            self.fail("expected ConfigKeyError")
        except rc.ConfigKeyError as exc:
            self.assertIn("selections", str(exc))
            self.assertIn("did you mean", str(exc))
            self.assertIn("selection", str(exc))

    def test_check_keys_no_hint_when_nothing_close(self):
        try:
            rc.check_keys({"whollyunrelated": 1}, {"floor", "ceiling"})
            self.fail("expected ConfigKeyError")
        except rc.ConfigKeyError as exc:
            self.assertIn("whollyunrelated", str(exc))
            self.assertNotIn("did you mean", str(exc))

    def test_check_keys_warn_mode_collects_without_raising(self):
        findings = rc.check_keys({"selections": {}, "floor": -1},
                                 {"selection", "floor"}, on_unknown="warn")
        self.assertEqual(findings, [("selections", "selection")])

    def test_check_keys_collect_mode(self):
        findings = rc.check_keys({"bogus": 1}, {"floor"}, on_unknown="collect")
        self.assertEqual(findings, [("bogus", None)])

    def test_check_keys_no_prefix_when_disabled(self):
        # allow_prefix="" turns the "_" escape hatch off.
        with self.assertRaises(rc.ConfigKeyError):
            rc.check_keys({"_note": 1}, {"floor"}, allow_prefix="")


class ConfigKeyIntegrationTests(unittest.TestCase):
    """
    tuple_dumper.VALID_CONFIG_KEYS must cover every real config, and overlay.py
    must share the same set. Skipped when tuple_dumper cannot be imported.
    """

    def setUp(self):
        try:
            import tuple_dumper        # noqa: F401
        except Exception:
            self.skipTest("tuple_dumper (ROOT) not importable")

    def test_every_shipped_config_passes(self):
        import glob
        import tuple_dumper as td
        here = os.path.dirname(os.path.abspath(__file__))
        cfg_dir = os.path.join(here, os.pardir, "config")
        configs = glob.glob(os.path.join(cfg_dir, "*.json"))
        self.assertTrue(configs, "no config/*.json found")
        for path in configs:
            cfg = td.load_config(path)
            findings = rc.check_keys(cfg, td.VALID_CONFIG_KEYS,
                                     on_unknown="collect")
            self.assertEqual(findings, [],
                             "{} has unknown keys: {}".format(path, findings))

    def test_spec_keys_are_in_valid_set(self):
        import tuple_dumper as td
        self.assertTrue(
            rc.config_keys(td._settings_spec()).issubset(td.VALID_CONFIG_KEYS))

    def test_overlay_shares_the_same_set(self):
        import tuple_dumper as td
        import overlay
        self.assertIs(overlay.VALID_CONFIG_KEYS, td.VALID_CONFIG_KEYS)


class DuplicateKeyTests(unittest.TestCase):
    """
    tuple_dumper.parse_jsonc must fatally reject a repeated key in one JSON
    object (JSON otherwise silently keeps only the last). Skipped when
    tuple_dumper cannot be imported (e.g. no ROOT).
    """

    def setUp(self):
        try:
            import tuple_dumper
            self.td = tuple_dumper
        except Exception as exc:
            self.skipTest("tuple_dumper not importable here: {}".format(exc))

    def _write(self, text):
        import tempfile
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        return path

    def test_duplicate_key_is_fatal(self):
        path = self._write('{\n'
                           '  "includeJson": "a.json",\n'
                           '  "includeJson": "b.json"\n'
                           '}\n')
        with self.assertRaises(SystemExit) as cm:
            self.td.parse_jsonc(path)
        self.assertIn("duplicate key", str(cm.exception))
        self.assertIn("includeJson", str(cm.exception))

    def test_duplicate_nested_key_is_fatal(self):
        # a repeat inside a nested object (e.g. overrides) is caught too
        path = self._write('{ "overrides": { "a": 1, "a": 2 } }\n')
        with self.assertRaises(SystemExit):
            self.td.parse_jsonc(path)

    def test_list_include_is_fine(self):
        path = self._write('{ "includeJson": ["a.json", "b.json"],\n'
                           '  "floor": -998 }\n')
        cfg = self.td.parse_jsonc(path)   # must NOT raise
        self.assertEqual(cfg["includeJson"], ["a.json", "b.json"])
        self.assertEqual(cfg["floor"], -998)


if __name__ == "__main__":
    unittest.main(verbosity=2)
