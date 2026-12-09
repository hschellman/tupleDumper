# modified using Claude Code with Opus 4.8 by H. Schellman on 2026-12-08 at 03:31 UTC
"""
base_config_keys.py -- the hand-maintained part of the valid config vocabulary.

This is deliberately a tiny, logic-free stub: just the list of top-level config
keys that are read directly by the code (not through the runconfig settings
spec). tuple_dumper.py unions this with rc.config_keys(_settings_spec()) to get
the full set of valid keys, so that an unknown/misspelled key is a fatal error
instead of being silently ignored.

TO ADD A NEW TOP-LEVEL CONFIG KEY that is read directly (no command-line flag /
resolver setting), just add its name to the list below. Keys that DO have a
resolver setting are picked up automatically from _settings_spec() in
tuple_dumper.py and must NOT be listed here. Keys starting with "_" (e.g.
"_comment") are always allowed as free-form notes and never need listing.

It is a plain list for easy editing (order does not matter; a trailing comma is
fine); tuple_dumper.py turns it into a set when it unions it.
"""

BASE_CONFIG_KEYS = [
    "overrides",    # per-leaf override dict
    "ignore",       # list of leaves/trees to skip
    "selection",    # per-tree entry-level Filter expressions
    "outdir",       # output directory (CLI -o/--outdir overrides; bespoke, not
                    # a settings-spec entry, so it stays listed here)
    "includeJson",  # shared fragment file(s) to merge in
    "ratio",        # overlay.py ratio panel (read by overlay, shared config)
]
