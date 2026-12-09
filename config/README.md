<!-- modified using Claude Code with Opus 4.8 by H. Schellman on 2026-12-08 at 03:31 UTC -->
## Config files

These configure the jobs - they can overriden by command line variables. 

you can include other json files in a json file using the "includeJson" key

Specials:

selection - by tree - a root format cut

ignore - just skip these leaves

overrides - overrides the limits

## Valid keys (unknown-key checking)

A JSON config is just a dictionary, so a **misspelled top-level key is silently
ignored** - nothing reads it and the run quietly does the wrong thing (this bit
us once with `selections` written for `selection`). To stop that, both
`tuple_dumper.py` and `overlay.py` check every top-level key right after loading
the config and **exit with an error on an unknown one**, e.g.:

    ERROR: unknown config key 'selections' -- did you mean 'selection'? in config/minerva_p6_5A_target_ignore.json

The "did you mean" hint comes from a nearest-match search, so typos point
straight at the intended key.

### What counts as valid

Two groups, both in one place - `VALID_CONFIG_KEYS` near the top of
`python/tuple_dumper.py` (`overlay.py` imports the same set, so the two tools
never disagree):

1. **Keys the settings resolver already reads.** These are harvested
   automatically from `_settings_spec()` by `runconfig.config_keys()`: every
   `rc.Config("x")` source both makes the resolver read `config["x"]` *and*
   marks `"x"` valid. You do **not** list these by hand.
   (Currently: `nbins`, `floor`, `ceiling`, `omit_arrays`, `omit_sz`, `limit`,
   `processors`, `save_ranges`, `autoscaleN`, `autoscaleX`, `input1`, `input2`,
   `label1`, `label2`.) Nearly every command-line flag has a matching config
   key of the same name, so a run can be driven entirely from the config; the
   flag overrides the config when both are given (except `nbins`, `omit_arrays`
   and `omit_sz`, where the config value wins, by long-standing convention).
   The only flags with **no** config key are `--config` itself (it bootstraps
   loading) and `--run-stamp` (per-run scratch set by `scripts/runtest.sh`).

2. **Structural keys no setting names**, kept in the tiny stub file
   `python/base_config_keys.py` as the plain list `BASE_CONFIG_KEYS`:
   `overrides`, `ignore`, `selection`, `outdir`, `includeJson`, `ratio`.
   `tuple_dumper.py` unions this list with group 1.

Any key **starting with `_`** (e.g. `_comment`, `_help_top_level`, or a
`_note` you add) is always allowed as a free-form annotation and never needs
listing. Per-leaf keys like `logy`/`min`/`max` live *inside* `overrides`, not at
the top level, so they are not in this set.

### How to set it up / change it the first time (no AI needed)

* **Adding a key that the resolver reads** (has a command-line flag and/or a
  default): add an `rc.Setting(..., [..., rc.Config("newkey"), ...])` to
  `_settings_spec()` in `python/tuple_dumper.py`. That one line makes the
  resolver read it **and** makes `"newkey"` valid - nothing else to touch.

* **Adding a purely structural top-level key** (read directly in the code, not
  through the resolver): add its name to the `BASE_CONFIG_KEYS` list in
  `python/base_config_keys.py` - a one-line stub file with nothing but that
  list, so there is no surrounding logic to disturb.

* **Just need a one-off note in a config:** prefix it with `_` and it is
  accepted with no code change.

* **Want a warning instead of a hard error:** the check is
  `rc.check_keys(config, VALID_CONFIG_KEYS)` in `main()` of both tools. Call it
  as `rc.check_keys(config, VALID_CONFIG_KEYS, on_unknown="warn")` to print the
  message to stderr and keep running instead of exiting.

The generic helpers `config_keys()` and `check_keys()` live in
`python/runconfig.py` (dependency-free, ROOT-free) and are covered by
`python/test_runconfig.py` (`ConfigKeyTests`, `ConfigKeyIntegrationTests`); run
`python -m unittest test_runconfig` from `python/` after any change.