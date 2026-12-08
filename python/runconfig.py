# modified using Claude Code with Opus 4.8 by H. Schellman on 2026-12-08 at 03:31 UTC
"""
runconfig.py -- resolve a tool's effective settings from several sources.

A small, dependency-free helper (no ROOT, no third-party imports) for the
common pattern: a command-line tool parses its own flags with argparse AND
loads a JSON config, and each setting may come from the command line, the
config file, an environment variable, or a built-in default -- with a
per-setting rule for which source wins.

The CALLER owns argument parsing: it builds its own ArgumentParser, calls
parse_args(), loads its config dict however it likes, and then hands both to
resolve() along with a list of Setting specs. This module never defines or
parses arguments itself, so it stays usable by any tool.

Example
-------
    import argparse, runconfig as rc

    args = parser.parse_args()          # caller's own parser
    config = load_my_config(args.config)  # caller's own loader -> dict

    settings = [
        # command line wins, else config, else default None
        rc.Setting("floor",   [rc.Cli("floor"), rc.Config("floor")]),
        rc.Setting("ceiling", [rc.Cli("ceiling"), rc.Config("ceiling")],
                   default=1e12),
        # config wins over the flag (note the source ORDER): the config value
        # is used when "truthy", otherwise the parsed arg
        rc.Setting("nbins",   [rc.Config("nbins", present=rc.truthy),
                               rc.Cli("nbins")]),
        # command line, else config, else an environment variable
        rc.Setting("input1",  [rc.Cli("input1", present=rc.truthy),
                               rc.Config("input1", present=rc.truthy),
                               rc.Env("THENEWESFILE")]),
    ]

    settings_ns = rc.resolve(args, config, settings)
    print(settings_ns.floor, settings_ns["ceiling"])

Precedence is simply the ORDER of the sources in a Setting: the first source
that reports a value "present" wins; if none do, the Setting's default is used.
So "command line wins" is [Cli(...), Config(...)] and "config wins" is
[Config(...), Cli(...)] -- the mechanism is identical either way, which lets a
single tool mix both policies per setting.
"""


# --- presence predicates ----------------------------------------------------
#
# A source yields a value only when that value is "present". The default test
# treats None as absent (matching the common argparse convention of defaulting
# optional flags to None so an unset flag is distinguishable). `truthy` instead
# treats any falsey value -- None, "", 0, False, [] -- as absent, matching the
# older `args.x or config["x"] or default` idiom.

def not_none(value):
    """Present unless the value is None (the default test)."""
    return value is not None


def truthy(value):
    """Present only when the value is truthy (None/""/0/False/[] -> absent)."""
    return bool(value)


# --- sources -----------------------------------------------------------------
#
# Each source knows how to fetch a candidate value for a setting and whether
# that candidate counts as present. lookup(args, config, env) returns a
# (present, value) pair.

class Cli(object):
    """A value from the parsed-args namespace attribute `attr`."""

    def __init__(self, attr, present=not_none):
        self.attr = attr
        self.present = present

    def lookup(self, args, config, env):
        value = getattr(args, self.attr, None)
        return (self.present(value), value)


class Config(object):
    """A value from the config mapping under `key`."""

    def __init__(self, key, present=not_none):
        self.key = key
        self.present = present

    def lookup(self, args, config, env):
        value = config.get(self.key) if config is not None else None
        return (self.present(value), value)


class Env(object):
    """A value from environment variable `var` (absent when unset or empty)."""

    def __init__(self, var, present=truthy):
        self.var = var
        self.present = present

    def lookup(self, args, config, env):
        value = env.get(self.var)
        return (self.present(value), value)


class Const(object):
    """A literal value that is always present (a default that cannot be None)."""

    def __init__(self, value):
        self.value = value

    def lookup(self, args, config, env):
        return (True, self.value)


# --- settings and resolution -------------------------------------------------

class Setting(object):
    """
    One resolved setting.

    name     attribute name on the resolved namespace.
    sources  ordered list of sources; the first present one wins.
    default  used when no source is present (default None).
    cast     optional one-arg callable applied to the chosen value when it is
             not None (e.g. int, float, set) -- handy for normalising types.
    """

    def __init__(self, name, sources, default=None, cast=None):
        self.name = name
        self.sources = list(sources)
        self.default = default
        self.cast = cast

    def resolve(self, args, config, env):
        for source in self.sources:
            present, value = source.lookup(args, config, env)
            if present:
                chosen = value
                break
        else:
            chosen = self.default
        if self.cast is not None and chosen is not None:
            chosen = self.cast(chosen)
        return chosen


class Resolved(object):
    """
    The result of resolve(): resolved values reachable as attributes
    (ns.floor) or by key (ns["floor"]); also supports `in`, iteration over
    names, and as_dict().
    """

    def __init__(self, values):
        self.__dict__.update(values)

    def __getitem__(self, name):
        try:
            return self.__dict__[name]
        except KeyError:
            raise KeyError(name)

    def __contains__(self, name):
        return name in self.__dict__

    def __iter__(self):
        return iter(self.__dict__)

    def as_dict(self):
        return dict(self.__dict__)

    def __repr__(self):
        items = ", ".join("{}={!r}".format(k, v)
                          for k, v in sorted(self.__dict__.items()))
        return "Resolved({})".format(items)


def resolve(args, config, settings, env=None):
    """
    Resolve `settings` (a list of Setting) against the parsed-args namespace
    `args` and the `config` mapping, returning a Resolved namespace.

    `env` defaults to os.environ; pass a dict to make resolution deterministic
    in tests. `config` may be None (treated as empty). `args` may be any object
    with the expected attributes (argparse.Namespace, or a stand-in in tests).
    """
    if env is None:
        import os
        env = os.environ
    if config is None:
        config = {}
    resolved = {}
    for setting in settings:
        resolved[setting.name] = setting.resolve(args, config, env)
    return Resolved(resolved)


# --- validating config keys -------------------------------------------------
#
# A config file is just a dict, so a misspelled top-level key (e.g. "selections"
# for "selection") is silently ignored -- nothing reads it, and the run quietly
# does the wrong thing. check_keys() turns that into an explicit error.
#
# "Valid" is not something code can infer: it has to be declared. The point of
# config_keys() is to declare it ONCE, in the place where a key already gets its
# meaning -- the settings spec. Every Config("x") source both makes resolve()
# read config["x"] AND vouches for "x" as a valid key, so harvesting those keys
# can never drift from what the tool actually reads. Structural keys that no
# Setting names (e.g. "overrides") are the only ones the caller lists by hand.

class ConfigKeyError(Exception):
    """Raised by check_keys() when a config has unknown top-level key(s)."""


def config_keys(settings):
    """
    Return the set of config keys a settings spec declares: the `key` of every
    Config source, across all the Settings (Cli/Env/Const sources contribute
    nothing). Union the result with the structural keys no Setting names to get
    the full set of valid keys to hand to check_keys().
    """
    keys = set()
    for setting in settings:
        for source in setting.sources:
            if isinstance(source, Config):
                keys.add(source.key)
    return keys


def check_keys(config, allowed, allow_prefix="_", on_unknown="error"):
    """
    Check every top-level key in `config` against `allowed` (a set/iterable of
    valid key names). A key passes if it is in `allowed`, or -- when
    `allow_prefix` is set -- starts with it (the free-form escape hatch, so
    "_comment", "_note", etc. are always allowed without being listed). For each
    key that is neither, a message is built with a difflib "did you mean X?"
    hint when the key is close to a known one, so a typo like "selections"
    points straight at "selection".

    on_unknown decides what happens when there ARE unknown keys:
      "error" (default) -- raise ConfigKeyError with all the messages (fatal).
      "warn"            -- write each message to stderr (prefixed "WARNING: ")
                           and carry on.
      "collect"         -- do neither; just return the findings.

    Returns a list of (key, suggestion_or_None) for the unknown keys (empty when
    every key is valid), whatever on_unknown is.
    """
    import difflib
    import sys
    allowed = set(allowed)
    findings = []
    for key in config:
        if key in allowed:
            continue
        if allow_prefix and isinstance(key, str) and key.startswith(allow_prefix):
            continue
        match = difflib.get_close_matches(key, [k for k in allowed
                                                if isinstance(k, str)], n=1)
        findings.append((key, match[0] if match else None))
    if not findings:
        return findings
    messages = []
    for key, hint in findings:
        msg = "unknown config key {!r}".format(key)
        if hint:
            msg += " -- did you mean {!r}?".format(hint)
        messages.append(msg)
    if on_unknown == "error":
        raise ConfigKeyError("; ".join(messages))
    if on_unknown == "warn":
        for msg in messages:
            sys.stderr.write("WARNING: " + msg + "\n")
    return findings


# --- dumping the effective config -------------------------------------------
#
# A run usually wants a record of the config it actually used: the merged
# config (with every "includeJson" already folded in by the caller's loader)
# and, optionally, the resolved command-line settings written over it. These
# helpers build and write that record. They take an explicit destination path
# from the caller, so this module never needs to know the tool's output-
# directory layout.

def effective_config(config, settings=None, drop_keys=("includeJson",)):
    """
    Return the effective config as a new plain dict: a shallow copy of `config`
    (which the caller has already loaded with any includes merged in) with
    `drop_keys` removed (by default "includeJson", since it is already
    expanded) and, when `settings` (a Resolved, or any mapping/namespace with
    as_dict()) is given, each resolved value written over the matching top-level
    key -- so floor, labels, inputs, etc. reflect what the run really used.
    """
    out = dict(config)
    for key in drop_keys:
        out.pop(key, None)
    if settings is not None:
        values = settings.as_dict() if hasattr(settings, "as_dict") else dict(settings)
        out.update(values)
    return out


def dump_config(config, path, settings=None, drop_keys=("includeJson",),
                indent=2):
    """
    Write effective_config(config, settings, drop_keys) to `path` as JSON,
    creating parent directories as needed, and return `path`.

    The CALLER chooses `path` (e.g. <run>/config/input_config.json), so this
    resolver stays independent of any directory structure. The output is plain,
    comment-free JSON so it can be reloaded as a config to reproduce the run.
    """
    import json
    import os
    doc = effective_config(config, settings, drop_keys)
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    with open(path, "w") as handle:
        json.dump(doc, handle, indent=indent)
        handle.write("\n")
    return path
