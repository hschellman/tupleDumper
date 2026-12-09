# modified using Claude Code with Opus 4.8 by H. Schellman on 2026-12-08 at 03:31 UTC
"""
tuple_dumper.py

Take two inputs -- each either a single ROOT file or a .txt file listing many
ROOT files to chain together (e.g. the ES and CC tpstream samples) -- and,
for every
TTree ("tuple") they contain -- including trees nested inside TDirectories --
write an output ROOT file

    <inputname>_<tuplename>.root

holding one histogram per numeric leaf in that tree.

Key feature: for any (tree, leaf) that appears in BOTH input files the
histogram binning (range + number of bins) is identical in the two output
files, so the two can be overlaid directly.

Scalar floating-point and integer leaves are histogrammed numerically.
Numeric ARRAY leaves -- a C-array / RVec / vector of floats or ints, e.g.
MINERvA's EnergyPointsE or MasterAnaDev_BlobNClusters -- are histogrammed by
flattening ALL their elements (across every entry) into one 1-D histogram; the
per-leaf floor/ceiling sentinel window is applied element by element. This is
on by default; turn it off with --omit_arrays (or "omit_arrays" in the config,
which overrides the flag). Note this is independent of the "_sz" size counters:
those are separate scalar leaves, dropped only by --omit_sz.
Scalar std::string leaves (generator_name, process, ...) are histogrammed as
categorical: one labeled bin per distinct value, with the bin set shared
across both inputs so the two overlay directly (the string values are read
into memory, so cap huge trees with --limit). String arrays (RVec<string>) and
other structures are still skipped.

Implementation uses ROOT's RDataFrame so that, no matter how many leaves a
tree has, each tree is read at most twice: once to find the shared min/max
of every leaf, once to fill every histogram.  Use --limit to cap the number
of entries read per tuple (handy for quick tests on the huge TP trees).

Usage:
    python tuple_dumper.py --input1=$FILE1 --input2=$FILE2
    python tuple_dumper.py --input1=a.root --input2=b.root --limit=100000 -o out
    python tuple_dumper.py --input1=a.root --input2=b.root --config=ranges.json
    python tuple_dumper.py --input1=mc.txt --input2=data.txt   # chain lists
    python tuple_dumper.py ... --floor=-9999 --autoscaleX=both --omit_sz

If --input1/--input2 are omitted they fall back to $THENEWESFILE and
$THENEWCCFILE.  --config points at a JSON file that overrides the automatic
range/#bins for named leaves (e.g. to clip -99999 sentinel values once you
have seen them in the PDFs) and can list leaves -- or whole trees -- to ignore
entirely; see config/dune_escc.json and config/minerva.json. An "ignore" entry
is a leaf key ("<tree>:<leaf>" or bare "<leaf>") or a whole tree (its name, or
"<tree>:*"); python/find_empty.py suggests leaves to add. Its optional "outdir"
sets the default output directory; an explicit -o/--outdir takes precedence.

The config may also carry a "selection" map of per-tree, entry-level cuts:

    "selection": {"MasterAnaDev": "MasterAnaDev_vtx_module>0 && UpstreamInlineEnergy>=0"}

keyed by tree path, tree short name, or "*" (all trees). The value is an
RDataFrame Filter expression; any entry failing it is dropped for EVERY leaf of
that tree, in both the range scan and the fill, so the ranges and histograms
reflect the same selected subset.

Other options:
    --floor X       per leaf, keep only values > X before ranging/filling, so
                    low sentinels (e.g. -9999) are dropped. The cut is applied
                    to each leaf on its own -- an out-of-range value drops the
                    entry from THAT leaf's histogram only, never from the
                    others'.
    --ceiling X     per leaf, keep only values < X (same per-leaf rule as
                    --floor), so blow-up/garbage values are dropped. Defaults
                    to 1e12; set it smaller (e.g. 1e6 for MINERvA) to stop a
                    few huge outliers from stretching the axis (and the 2%
                    padding) into enormous positive/negative edges. A single
                    leaf can opt out or use a different cut with a per-leaf
                    "floor"/"ceiling" in its config override (null = no cut on
                    that side) -- e.g. give a MeV^2 Q^2 leaf a high "ceiling"
                    while the global one stays low. These override keys are
                    separate from "min"/"max", which are only axis bounds.
    --autoscaleX M  trim each leaf's VALUE (x) axis toward mean +/- N*stddev on
                    side M: off | left | right | both  (default: left -- trims
                    the low end only, keeps the real data max, tails stay shown)
    --autoscaleN N  N, the number of stddevs kept on each trimmed side
                    (default 5); 0 disables autoscaling. Both are also config
                    keys (the flag overrides the config).
    --omit_sz       skip array-size counter leaves (names ending in _sz)
    --omit_arrays   skip numeric array (RVec) leaves (default: histogram them
                    by flattening elements); a config "omit_arrays" overrides it
    --processors N  1 = single process (default; best for spinning disk),
                    2 = run the two inputs in separate processes (true
                    parallelism, no GIL); values >2 are capped to 2.

Run inside the `cltest` conda environment (PyROOT / ROOT 6.40).
"""

import argparse
import json
import math
import os
import sys
import time
import multiprocessing as mp
from array import array
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import partial

import runconfig as rc  # local, ROOT-free CLI/config settings resolver
from base_config_keys import BASE_CONFIG_KEYS  # hand-maintained structural keys

import ROOT

ROOT.gROOT.SetBatch(True)
ROOT.gErrorIgnoreLevel = ROOT.kWarning
# Do not auto-register new histograms in the current ROOT directory. We write
# every histogram to its output file explicitly, so registration only invites
# "Replacing existing TH1" name clashes (the same leaf name recurs across the
# two inputs and their trees).
ROOT.TH1.AddDirectory(False)

# Element-wise sentinel window for ARRAY (RVec) leaves. A C-array leaf whose
# size-counter is garbage on some entry is read by RDataFrame as an RVec *view*
# with an absurd length; the first op that materializes it (e.g. the old
# col[(col>lo)&&(col<hi)] mask) then tries to allocate ~2^64 elements and aborts
# ("RVec unable to grow"). This helper does the window in one safe pass and
# treats an insanely long entry as empty, so one corrupt branch cannot crash the
# whole run. Declared once here (so each spawned worker process gets it too).
ROOT.gInterpreter.Declare(r'''
#ifndef TDUMP_WINDOW_DECLARED
#define TDUMP_WINDOW_DECLARED
#include "ROOT/RVec.hxx"
#include <cstddef>
namespace tdump {
template <typename T>
ROOT::VecOps::RVec<T> window(const ROOT::VecOps::RVec<T> &v,
                             double lo, double hi, bool useLo, bool useHi) {
  ROOT::VecOps::RVec<T> out;
  const std::size_t n = v.size();
  if (n > 100000000ULL) return out;   // garbage size counter -> drop this entry
  out.reserve(n);
  for (std::size_t i = 0; i < n; ++i) {
    const double x = static_cast<double>(v[i]);
    if (useLo && !(x > lo)) continue;
    if (useHi && !(x < hi)) continue;
    out.push_back(v[i]);
  }
  return out;
}
}  // namespace tdump
#endif
''')


# RDataFrame column type strings (GetColumnType) we are willing to histogram.
# "Start with just histogramming floats and integers."
FLOAT_TYPES = {"Float_t", "Double_t", "Float16_t", "Double32_t",
               "float", "double"}
INT_TYPES = {
    "Char_t", "UChar_t", "Short_t", "UShort_t",
    "Int_t", "UInt_t", "Long_t", "ULong_t",
    "Long64_t", "ULong64_t", "Bool_t",
    "char", "unsigned char", "short", "unsigned short",
    "int", "unsigned int", "long", "unsigned long",
    "long long", "unsigned long long", "bool",
    "size_t",
}
NUMERIC_TYPES = FLOAT_TYPES | INT_TYPES
# Scalar string leaves are histogrammed as categorical (one labeled bin per
# distinct value); RVec<string>/vector<string> and other structures are not.
STRING_TYPES = {"string", "std::string"}


def input_stem(path):
    """Basename of an input file with a trailing .root removed."""
    base = os.path.basename(path)
    if base.endswith(".root"):
        base = base[:-len(".root")]
    return base


def read_file_list(path):
    """
    Read a text file listing one ROOT file per line.  Blank lines and lines
    starting with '#' are ignored; ~ and $ENV_VARS in each path are expanded.
    """
    files = []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            files.append(os.path.expandvars(os.path.expanduser(line)))
    if not files:
        sys.exit("ERROR: file list {} contains no files".format(path))
    return files


def resolve_inputs(spec):
    """
    Turn one --input value into (list_of_root_files, stem).

    A spec ending in .txt is treated as a list file (one ROOT file per line);
    all of its files are chained together (RDataFrame reads them as one, the
    modern equivalent of a TChain).  Any other spec is a single ROOT file.
    """
    spec = os.path.expandvars(os.path.expanduser(spec))
    if spec.lower().endswith(".txt"):
        files = read_file_list(spec)
        stem = os.path.basename(spec)[:-len(".txt")]
    else:
        files = [spec]
        stem = input_stem(spec)
    missing = [f for f in files if not os.path.exists(f)]
    if missing:
        stillmissing = []
        # try checking the pnfs area:
        for f in missing:
            if "pnfs" not in f:
                stillmissing.append(f)
                continue
                  
            nfsname = f.replace("root://fndcadoor.fnal.gov:1094/pnfs/fnal.gov/usr","/pnfs")

            
            if not os.path.exists(nfsname): 
                print ("fails nfs", f)
                stillmissing.append(f)
                continue

            # # special case of almost empty minerva files
            # if os.path.getsize(nfsname) < 1000000:
            #     print ("skipping a very small file: ",f)
            #     files.remove(f)
            #     continue
            

        if len(stillmissing) > 0:
            sys.exit("ERROR: {} input file(s) not found, e.g.:\n  {}".format(
                len(stillmissing), "\n  ".join(stillmissing[:5])))
    return files, stem


def find_trees(tfile, directory=None, path=""):
    """
    Recursively walk a TFile/TDirectory and return a list of
    (tree_path, short_name) for every TTree found, where tree_path is the
    full path usable by RDataFrame (e.g. "dir/subdir/treename").
    """
    directory = directory or tfile
    out = []
    seen = set()
    for key in directory.GetListOfKeys():
        name = key.GetName()
        cls = ROOT.TClass.GetClass(key.GetClassName())
        if cls is None:
            continue
        full = name if not path else path + "/" + name
        if cls.InheritsFrom("TTree"):
            if full in seen:
                continue            # ignore older cycles of the same key
            seen.add(full)
            out.append((full, name))
        elif cls.InheritsFrom("TDirectory"):
            out.extend(find_trees(tfile, key.ReadObj(), full))
    return out


def tree_tokens(trees):
    """
    Map each tree_path -> a filename token.  The directory path is stripped:
    the token is just the short tree name.  In the rare case that two trees
    in different directories share a name, the colliding ones are prefixed
    with their immediate parent directory so filenames stay unique.
    """
    counts = {}
    for _tp, short in trees:
        counts[short] = counts.get(short, 0) + 1
    tokens = {}
    for tp, short in trees:
        if counts[short] == 1:
            tokens[tp] = short
        else:
            parts = tp.strip("/").split("/")
            parent = parts[-2] if len(parts) >= 2 else ""
            tokens[tp] = (parent + "_" + short) if parent else short
    return tokens


# RVec/vector wrappers RDataFrame reports for a C-array or collection leaf.
_VEC_PREFIXES = ("ROOT::VecOps::RVec<", "ROOT::RVec<", "RVec<",
                 "std::vector<", "vector<")


def array_element_type(tname):
    """
    If `tname` is an RVec/vector column type (what RDataFrame reports for a
    C-array leaf like `EnergyPointsE[EnergyPointsE_sz]` -> RVec<Double_t>),
    return the element type name; otherwise None.
    """
    for pre in _VEC_PREFIXES:
        if tname.startswith(pre) and tname.endswith(">"):
            return tname[len(pre):-1].strip()
    return None


def numeric_columns(df):
    """
    Return [(colname, type_name, is_integer, is_array)] for the numeric columns
    of an RDataFrame worth histogramming.  This includes BOTH scalar numeric
    leaves (is_array=False) and numeric ARRAY leaves -- RVec/vector of a numeric
    element type (is_array=True), e.g. MINERvA's EnergyPointsE or
    MasterAnaDev_BlobNClusters.  An array leaf is histogrammed by flattening all
    its elements across entries into one 1-D histogram.  String leaves, string
    arrays and other structures are skipped.
    """
    out = []
    for col in df.GetColumnNames():
        col = str(col)
        tname = df.GetColumnType(col)
        if tname in NUMERIC_TYPES:
            out.append((col, tname, tname in INT_TYPES, False))
            continue
        elem = array_element_type(tname)
        if elem in NUMERIC_TYPES:
            out.append((col, tname, elem in INT_TYPES, True))
    return out


def string_columns(df):
    """
    Return the names of scalar std::string columns of an RDataFrame -- the
    categorical leaves (generator_name, process, ...) -- skipping numeric
    leaves, string arrays (RVec<string>) and other structures.
    """
    return [str(col) for col in df.GetColumnNames()
            if df.GetColumnType(str(col)) in STRING_TYPES]


def make_binning(lo, hi, nbins, is_integer, override=None):
    """
    (nbins, xlow, xhigh) for a TH1 from a data range.

    `override` is a dict from the JSON config for this leaf and may set any of
    "min", "max", "nbins".  When a bound is given it is used exactly (no
    padding) -- e.g. set "min": 0 to push -99999 sentinels into the underflow
    bin.  Bounds not given fall back to the data range.
    """
    override = override or {}
    nbins = int(override.get("nbins", nbins))

    user_lo = "min" in override
    user_hi = "max" in override
    if user_lo:
        lo = float(override["min"])
    if user_hi:
        hi = float(override["max"])
    if hi < lo:
        lo, hi = hi, lo

    # Any explicit bound means "use what I said": take the range verbatim.
    if user_lo or user_hi:
        if lo == hi:
            hi = lo + (1.0 if not is_integer else 1.0)
        if is_integer and "nbins" not in override:
            span = int(round(hi - lo))
            bins = span if 0 < span <= nbins else nbins
            return (bins, lo, hi)
        return (nbins, lo, hi)

    # Fully automatic range.
    #
    # For integer leaves we use unit-wide bins and pad the axis by 1.5 (rather
    # than the usual 0.5) on each side.  The extra unit of padding adds one
    # guaranteed-empty bin beyond the filled range at each end, so the blank
    # areas on either side of the data are visible instead of the first/last
    # filled bin sitting flush against the axis edge.
    # For a non-negative data minimum, don't let the low-side padding cross
    # zero: a physically non-negative quantity should start its axis at 0
    # rather than at a padded negative edge (which, for a leaf with a huge
    # maximum, can be a large negative number).
    def low_edge(lo, pad):
        xlo = lo - pad
        return 0.0 if (lo >= 0 and xlo < 0) else xlo

    if lo == hi:
        if is_integer:
            return (3, lo - 1.5, lo + 1.5)
        pad = abs(lo) * 0.01 if lo != 0 else 0.5
        return (nbins, low_edge(lo, pad), hi + pad)
    if is_integer:
        lo_i = int(ROOT.TMath.Floor(lo))
        hi_i = int(ROOT.TMath.Ceil(hi))
        span = hi_i - lo_i + 1
        if span <= nbins:
            # Unit-wide bins: add one empty bin on each side (pad by 1.5).
            return (span + 2, lo_i - 1.5, hi_i + 1.5)
        return (nbins, lo_i - 0.5, hi_i + 0.5)
    pad = (hi - lo) * 0.02
    return (nbins, low_edge(lo, pad), hi + pad)


def positive_low(lo, hi):
    """
    A positive lower edge for a log x-axis.  Log bins need lo > 0, so if the
    data (or the configured min) is <= 0 we fall back to four decades below the
    upper edge.  Returns None if no positive range is possible.
    """
    if lo > 0:
        return lo
    if hi > 0:
        return hi / 1.0e4
    return None


def log_edges(lo, hi, nbins):
    """Array of nbins+1 log-spaced bin edges spanning [lo, hi] (lo, hi > 0)."""
    ratio = (hi / lo) ** (1.0 / nbins)
    edges = [lo * (ratio ** i) for i in range(nbins + 1)]
    edges[-1] = hi            # avoid float drift on the last edge
    return array("d", edges)


def log_binning(nbins, xlo, xhi):
    """
    Turn a linear (nbins, xlo, xhi) into log-spaced edges, clamping the lower
    edge positive.  Returns (edges_array, lo_used, hi_used) or None if a log
    axis is impossible (no positive range).
    """
    lo = positive_low(xlo, xhi)
    if lo is None or xhi <= lo:
        return None
    return log_edges(lo, xhi, nbins), lo, xhi


def _strip_jsonc(text):
    """
    Minimal fallback for when commentjson isn't installed: remove // and
    /* */ comments and trailing commas so a commented config still parses.
    Safe for these configs (no '//' appears inside any string value).
    """
    import re
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)   # block comments
    text = re.sub(r"//[^\n]*", "", text)                 # line comments
    text = re.sub(r",(\s*[}\]])", r"\1", text)           # trailing commas
    return text


class _DuplicateKey(Exception):
    """Raised while checking one JSON object for a repeated key."""
    def __init__(self, key):
        super(_DuplicateKey, self).__init__(key)
        self.key = key


def _no_duplicate_keys(pairs):
    """json object_pairs_hook: reject a key that repeats within one object."""
    seen = set()
    for key, _val in pairs:
        if key in seen:
            raise _DuplicateKey(key)
        seen.add(key)
    return dict(pairs)


def parse_jsonc(path):
    """
    Parse a JSON config that may contain comments. Uses commentjson if it is
    installed; otherwise falls back to stripping comments/trailing commas.

    A repeated key within any one JSON object is a FATAL error: JSON silently
    keeps only the last occurrence, so e.g. two "includeJson" keys would quietly
    drop every include but the last. To pull in several files, use a list:
    "includeJson": ["a.json", "b.json"].
    """
    with open(path) as fh:
        text = fh.read()
    stripped = _strip_jsonc(text)
    # Duplicate-key check runs on the comment-stripped text, so it applies
    # whether or not commentjson is installed. If that strict parse fails for
    # some other reason (a construct only commentjson handles), skip the check
    # and let the real parse below surface the error.
    try:
        json.loads(stripped, object_pairs_hook=_no_duplicate_keys)
    except _DuplicateKey as dup:
        sys.exit('ERROR: duplicate key "{}" in {} -- JSON keeps only the last '
                 'occurrence and silently drops the rest. To include several '
                 'files, use a list: "includeJson": ["a.json", "b.json"].'
                 .format(dup.key, path))
    except ValueError:
        pass
    try:
        import commentjson
        return commentjson.loads(text)
    except ImportError:
        return json.loads(stripped)
    except Exception:
        # commentjson is present but choked (e.g. a trailing comma); try the
        # built-in stripper before giving up.
        return json.loads(stripped)


def _merge_config(base, overlay):
    """
    Deep-merge `overlay` onto `base`, returning a new value; `overlay` wins.

    Dicts are merged key by key and recurse (so an included file and the main
    config can each contribute part of the same "overrides" leaf entry -- e.g.
    the common file sets a "floor" and the main file adds a "ceiling"). Lists
    are concatenated with order-preserving de-duplication (so "ignore" lists
    from several files add up without repeats). Anything else -- a scalar, or a
    type mismatch between the two sides -- is replaced wholesale by `overlay`.
    """
    if isinstance(base, dict) and isinstance(overlay, dict):
        out = dict(base)
        for key, val in overlay.items():
            out[key] = _merge_config(out[key], val) if key in out else val
        return out
    if isinstance(base, list) and isinstance(overlay, list):
        out = list(base)
        for item in overlay:
            if item not in out:
                out.append(item)
        return out
    return overlay


def _resolve_include_paths(value, base_dir):
    """
    Normalise an "includeJson" value (a single path string or a list of them)
    into a list of filesystem paths. Each entry has ~ and $VARS expanded and,
    if relative, is resolved against `base_dir` (the directory of the file that
    named the include), so a config can reference a sibling fragment by bare
    name regardless of the current working directory.
    """
    items = value if isinstance(value, list) else [value]
    resolved = []
    for item in items:
        path = os.path.expanduser(os.path.expandvars(str(item)))
        if not os.path.isabs(path):
            path = os.path.join(base_dir, path)
        resolved.append(path)
    return resolved


def _load_config_raw(path, seen):
    """
    Parse one JSON(C) config and fold in any files it names via "includeJson",
    returning the merged dict (before the top-level defaults are filled in).

    "includeJson" may be a single path or a list; included files are merged in
    the order listed, then THIS file's own keys are merged on top -- so the
    file doing the including always wins over what it pulls in, and a later
    include wins over an earlier one. Includes may themselves include (resolved
    relative to their own directory); `seen` guards against include cycles.
    """
    real = os.path.realpath(path)
    if real in seen:
        sys.exit("ERROR: includeJson cycle detected at: {}".format(path))
    seen.add(real)
    cfg = parse_jsonc(path)
    includes = cfg.pop("includeJson", None)
    merged = {}
    if includes:
        base_dir = os.path.dirname(os.path.abspath(path))
        for inc in _resolve_include_paths(includes, base_dir):
            if not os.path.isfile(inc):
                sys.exit("ERROR: includeJson file not found: {} (from {})"
                         .format(inc, path))
            merged = _merge_config(merged, _load_config_raw(inc, seen))
    merged = _merge_config(merged, cfg)
    seen.discard(real)
    return merged


def load_config(path):
    """
    Load the JSON(C) config, or return an empty config.

    A config may pull in one or more shared fragments with a top-level
    "includeJson" key (a path or list of paths), so common overrides/ignore
    lists can live in one file that several configs share. Included files are
    merged first and the including file wins on conflicts (see _merge_config
    and _load_config_raw).
    """
    empty = {"nbins": None, "overrides": {}, "ignore": [], "floor": None,
             "ceiling": None,
             "outdir": None, "input1": None, "input2": None,
             "label1": None, "label2": None, "selection": {},
             "autoscaleN": None, "autoscaleX": None, "omit_arrays": None,
             "omit_sz": None, "limit": None, "processors": None,
             "save_ranges": None}
    if not path:
        return empty
    if not os.path.isfile(path):
        sys.exit("ERROR: config file not found: {}".format(path))
    cfg = _load_config_raw(path, set())
    for key, default in empty.items():
        cfg.setdefault(key, default)
    return cfg


# Default entry limit, in ONE place: the --limit flag defaults to None (so the
# command line only "wins" when actually given), and this is the fallback the
# settings spec uses. scripts/runtest.sh also reads this line to label the run
# directory, so keep "DEFAULT_LIMIT = <number>" on one line.
DEFAULT_LIMIT = 50000


def _settings_spec():
    """
    Declare how each run setting is resolved from its sources (command line,
    config, environment, default), for runconfig.resolve(). Precedence is the
    source ORDER -- the first present source wins:

      * floor, ceiling, autoscaleN, autoscaleX, limit, processors,
        save_ranges, input1/2, label1/2 are command-line-first (a flag
        overrides the config). Fallbacks when neither side sets them: ceiling
        1e12, autoscaleN 5, autoscaleX "left", limit 50000, processors 1; the
        inputs fall back to the legacy THENEWESFILE/THENEWCCFILE env vars.
      * nbins, omit_arrays and omit_sz are config-first (a config value
        overrides the flag), preserving this tool's long-standing behaviour --
        hence the reversed source order. nbins uses a truthy test so a config 0
        falls through to the -n flag.

    Every command-line flag that makes sense in a saved run also has a matching
    config key of the same name, so a run can be driven entirely from --config
    (the exceptions are --config itself, which bootstraps loading, and
    --run-stamp, which is per-run scratch set by scripts/runtest.sh).

    The caller still owns argument parsing; this only maps the parsed args plus
    the loaded config onto resolved values.
    """
    return [
        rc.Setting("nbins",       [rc.Config("nbins", present=rc.truthy),
                                   rc.Cli("nbins")]),
        rc.Setting("floor",       [rc.Cli("floor"), rc.Config("floor")]),
        rc.Setting("ceiling",     [rc.Cli("ceiling"), rc.Config("ceiling")],
                                  default=1e12),
        rc.Setting("omit_arrays", [rc.Config("omit_arrays"),
                                   rc.Cli("omit_arrays")]),
        rc.Setting("omit_sz",     [rc.Config("omit_sz"),
                                   rc.Cli("omit_sz")]),
        rc.Setting("limit",       [rc.Cli("limit"), rc.Config("limit")],
                                  default=DEFAULT_LIMIT),
        rc.Setting("processors",  [rc.Cli("processors"),
                                   rc.Config("processors")], default=1),
        rc.Setting("save_ranges", [rc.Cli("save_ranges"),
                                   rc.Config("save_ranges")]),
        rc.Setting("autoscaleN",  [rc.Cli("autoscaleN"),
                                   rc.Config("autoscaleN")], default=5),
        rc.Setting("autoscaleX",  [rc.Cli("autoscaleX"),
                                   rc.Config("autoscaleX")], default="left"),
        rc.Setting("input1",      [rc.Cli("input1", present=rc.truthy),
                                   rc.Config("input1", present=rc.truthy),
                                   rc.Env("THENEWESFILE")]),
        rc.Setting("input2",      [rc.Cli("input2", present=rc.truthy),
                                   rc.Config("input2", present=rc.truthy),
                                   rc.Env("THENEWCCFILE")]),
        rc.Setting("label1",      [rc.Cli("label1", present=rc.truthy),
                                   rc.Config("label1", present=rc.truthy)]),
        rc.Setting("label2",      [rc.Cli("label2", present=rc.truthy),
                                   rc.Config("label2", present=rc.truthy)]),
    ]


# Valid top-level config keys, for runconfig.check_keys() -- so a misspelled key
# (e.g. "selections" for "selection") is a FATAL error instead of being silently
# ignored. There are two groups, unioned here into one set:
#
#   1. Keys that _settings_spec() already reads: harvested automatically with
#      rc.config_keys(), so adding an rc.Config("x") source there makes "x" a
#      valid key with no change needed here. (These are nbins, floor, ceiling,
#      omit_arrays, autoscaleN, input1/2, label1/2.)
#   2. Structural keys that no Setting names -- kept in the tiny stub file
#      base_config_keys.py (BASE_CONFIG_KEYS). ADD A NEW DIRECTLY-READ TOP-LEVEL
#      CONFIG KEY THERE. overlay.py imports the set below, so the two tools
#      never disagree about what is valid.
#
# Keys starting with "_" (e.g. "_comment", "_help_top_level") are always allowed
# as free-form notes and never need listing. Per-leaf keys like "logy"/"min"/
# "max" live INSIDE "overrides", not at the top level, so they are not here.
VALID_CONFIG_KEYS = rc.config_keys(_settings_spec()) | set(BASE_CONFIG_KEYS)


def run_output_base(config, config_path):
    """
    Base output directory for a run: the config's "outdir" if set, else
    test/<config-basename> (matching the old scripts/runtest.sh default).
    Returned as given (relative paths resolve against the current directory);
    runtest.sh runs these tools from the project root so they land there.
    """
    base = config.get("outdir")
    if base:
        return base
    name = (os.path.splitext(os.path.basename(config_path))[0]
            if config_path else "run")
    return os.path.join("test", name)


def floored(df, col, floor, ceiling=None):
    """
    RDataFrame node that keeps only entries whose value of `col` falls in the
    open window (floor, ceiling), so sentinel/blow-up values (e.g. -9999 or a
    1e15 garbage value) are dropped before a leaf is ranged or histogrammed.

    The cut is per leaf: this builds a fresh filtered node for THIS column
    only, so an out-of-range value removes the entry from this one leaf's
    histogram and leaves every other leaf untouched.  (The entry-level
    "selection" filter is the only thing that drops a whole entry across all
    leaves.)  floor and/or ceiling of None -> no cut on that side.
    """
    cuts = []
    if floor is not None:
        cuts.append("{} > {}".format(col, repr(float(floor))))
    if ceiling is not None:
        cuts.append("{} < {}".format(col, repr(float(ceiling))))
    if not cuts:
        return df
    return df.Filter(" && ".join(cuts))


def windowed_column(df, col, is_array, floor, ceiling):
    """
    Apply the per-leaf (floor, ceiling) sentinel window to `col` and return
    (node, use_col) -- the RDataFrame node to range/fill from and the column
    name to read.

    Scalar leaf: this is just floored() -- the whole ENTRY is dropped from this
    leaf's histogram when the value is out of window, and use_col == col.

    Array (RVec) leaf: an entry-level Filter cannot reduce an RVec to a bool, so
    instead a new column `__win_<col>` is Defined as the ELEMENTS of `col` that
    fall in the window, via the guarded tdump::window() helper (which also drops
    any entry whose array length is absurd -- a corrupt size counter -- rather
    than aborting).  Ranging and filling then flatten the surviving elements.
    With no cut on either side the original column is used unchanged.
    """
    if not is_array:
        return floored(df, col, floor, ceiling), col
    use_lo = floor is not None
    use_hi = ceiling is not None
    if not use_lo and not use_hi:
        return df, col
    lo = repr(float(floor)) if use_lo else "0.0"
    hi = repr(float(ceiling)) if use_hi else "0.0"
    use = "__win_" + col
    expr = "tdump::window({}, {}, {}, {}, {})".format(
        col, lo, hi, "true" if use_lo else "false", "true" if use_hi else "false")
    return df.Define(use, expr), use


def combine_stats(parts):
    """
    Combine per-file (count, mean, sample-stddev) tuples into one
    (count, mean, sample-stddev) for the pooled sample, so --autoscale uses
    statistics over BOTH inputs.  Returns None if fewer than 2 entries total.
    """
    n = sum(p[0] for p in parts)
    if n < 2:
        return None
    mean = sum(p[0] * p[1] for p in parts) / n
    # Pool the sums of squared deviations: SS_i = (n_i - 1) * s_i^2.
    # Use plain multiplication rather than ** 2: a leaf whose sentinel/garbage
    # values are no longer removed by a selection/floor cut can have an
    # enormous mean and stddev, and (mi - mean) ** 2 then exceeds the float
    # range and raises OverflowError.  Multiplication saturates to inf instead.
    ss = 0.0
    for ni, mi, si in parts:
        if ni > 0:
            dev = mi - mean
            ss += (ni - 1) * si * si + ni * dev * dev
    var = ss / (n - 1)
    # Non-finite mean/variance means the leaf's values are too large to yield
    # meaningful autoscale statistics; report "no usable stats" so the caller
    # leaves the range untrimmed rather than propagating inf/nan into the edges.
    if not (math.isfinite(mean) and math.isfinite(var)):
        return None
    return n, mean, math.sqrt(var) if var > 0 else 0.0


def _leaf_keys(tree_path, short_name, col):
    """The three config keys for one leaf, most-specific first."""
    return ("{}:{}".format(tree_path, col),
            "{}:{}".format(short_name, col),
            col)


def resolve_override(overrides, tree_path, short_name, col):
    """
    Pick the override for one leaf.  Keys are tried most-specific first:
        "<full/tree/path>:<col>"  ->  "<treename>:<col>"  ->  "<col>"
    Returns a dict (possibly empty).
    """
    for key in _leaf_keys(tree_path, short_name, col):
        if key in overrides:
            val = overrides[key]
            return val if isinstance(val, dict) else {}
    return {}


def leaf_cut(ov, floor, ceiling):
    """
    Effective (floor, ceiling) cut for one leaf.  A per-leaf "floor"/"ceiling"
    in the override dict replaces the global value for that side -- so e.g. a
    MeV^2 Q^2 leaf can keep a high ceiling while the global one stays low.
    These are the drop-the-entry cut (see floored()), kept as their own keys so
    they never get confused with "min"/"max", which are just axis bounds (out-
    of-range values fall into the under/overflow rather than being dropped).
    A JSON null for either key means "no cut on that side" for this leaf.
    """
    return (ov.get("floor", floor), ov.get("ceiling", ceiling))


def resolve_selection(selection, tree_path, short_name):
    """
    Pick the entry-level selection (an RDataFrame Filter expression) for one
    tree. Keys are tried most-specific first:
        "<full/tree/path>"  ->  "<treename>"  ->  "*" (all trees)
    Any entry failing the expression is dropped for every leaf of that tree,
    in both the range scan and the fill. Returns the expression or None.
    """
    for key in (tree_path, short_name, "*"):
        expr = selection.get(key)
        if expr:
            return expr
    return None


def timestamped_path(path):
    """
    Insert a sortable UTC timestamp before the extension, so successive runs
    keep distinct versions: foo.json -> foo_20261126T181900Z.json.
    Returns (new_path, created_iso).
    """
    now = time.gmtime()
    stamp = time.strftime("%Y%m%dT%H%M%SZ", now)
    created = time.strftime("%Y-%m-%dT%H:%M:%SZ", now)
    base, ext = os.path.splitext(path)
    return "{}_{}{}".format(base, stamp, ext or ".json"), created


def write_found_config(path, found, ignore, default_nbins, created=None,
                       floor=None, selection=None, ceiling=None):
    """
    Write a config-format JSON of the binning actually used, so it can be
    reused verbatim (--config) on another file to get identical axes.
    `found` maps "tree_path:col" -> {min, max, nbins[, logy][, logx]}.
    """
    doc = {
        "_comment": "Auto-generated by tuple_dumper.py: the binning actually "
                    "used for this run. Pass it back with --config to apply "
                    "these exact ranges (and the same ignore/floor/ceiling/"
                    "selection) to another file. Edit freely; keys are "
                    "'tree/path:leaf'.",
        "created": created,
        "nbins": default_nbins,
        "floor": floor,
        "ceiling": ceiling,
        "ignore": sorted(ignore),
        "selection": selection or {},
        "overrides": {k: found[k] for k in sorted(found)},
    }
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    with open(path, "w") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")


def is_ignored(ignore, tree_path, short_name, col):
    """
    True if this leaf should be skipped.  `ignore` is a set of keys using the
    same forms as overrides: a bare "<col>" ignores that leaf in every tree,
    "<treename>:<col>" or "<full/tree/path>:<col>" ignore it in one tree.
    """
    if not ignore:
        return False
    return any(key in ignore for key in _leaf_keys(tree_path, short_name, col))


def tree_ignored(ignore, tree_path, short_name):
    """
    True if a WHOLE tree should be skipped (not scanned, not histogrammed).
    In the config "ignore" list a tree is named either bare -- its short name
    ("MasterAnaDev") or full path -- or with an explicit all-leaves wildcard
    ("MasterAnaDev:*" or "<full/tree/path>:*"). Use this when a whole tree is
    uninteresting, instead of listing its leaves one by one.
    """
    if not ignore:
        return False
    return any(key in ignore for key in (
        tree_path, short_name,
        "{}:*".format(tree_path), "{}:*".format(short_name)))


def open_file(path):
    f = ROOT.TFile.Open(path)
    if not f or f.IsZombie():
        sys.exit("ERROR: could not open ROOT file: {}".format(path))
    return f


def build_dataframe(tree_path, files, limit):
    """
    RDataFrame over one tree chained across all `files` (a list).  A --limit
    is applied with Range, which stops reading after the first `limit` entries.
    """
    vec = ROOT.std.vector("string")()
    for f in files:
        vec.push_back(f)
    df = ROOT.RDataFrame(tree_path, vec)
    if limit and limit > 0:
        df = df.Range(0, limit)
    return df


def scan_input(info, limit, ignore, floor, ceiling, omit_sz, omit_arrays,
               autoscale, selection, overrides):
    """
    Pass 1 for ONE input: scan every tree and return (num, strc) where
        num[tree_path][col]  = (lo, hi, is_integer, stat_or_None)
        strc[tree_path][col] = Counter of the string leaf's values
    `stat` is (n, mean, stddev) when --autoscale is on, else None.  For array
    (RVec) leaves the range and stats are over all ELEMENTS (flattened across
    entries), after the element-wise sentinel window.  No shared state is
    touched, so this is safe to run concurrently for the two inputs.
    """
    num, strc = {}, {}
    for tree_path, short in info["trees"]:
        df = build_dataframe(tree_path, info["files"], limit)
        sel = resolve_selection(selection, tree_path, short)
        if sel:
            df = df.Filter(sel)       # entry-level cut: drops whole entries
        cols = numeric_columns(df)
        # Drop leaves named in the config's "ignore" list, (with --omit_sz) any
        # array-size counter leaf ending in "_sz", and (with --omit_arrays) the
        # numeric array leaves themselves.
        kept = [c for c in cols
                if not is_ignored(ignore, tree_path, short, c[0])
                and not (omit_sz and c[0].endswith("_sz"))
                and not (omit_arrays and c[3])]
        # String (categorical) leaves: honor "ignore", but the numeric-only
        # --floor cut and --omit_sz rule do not apply to them.
        scols = [c for c in string_columns(df)
                 if not is_ignored(ignore, tree_path, short, c)]
        n_skip = len(cols) - len(kept)
        if not kept and not scols:
            continue
        booked = []
        for col, _tname, is_int, is_arr in kept:
            lf, cl = leaf_cut(resolve_override(overrides, tree_path, short, col),
                              floor, ceiling)
            node, use = windowed_column(df, col, is_arr, lf, cl)
            if autoscale:
                # Element count for arrays (Count() is entries, not elements),
                # so the pooled autoscale stats weight the two inputs correctly.
                if is_arr:
                    cnt = node.Define("__len_" + col,
                                      "(int){}.size()".format(use)
                                      ).Sum("__len_" + col)
                else:
                    cnt = node.Count()
                booked.append((col, is_int, node.Min(use), node.Max(use),
                               cnt, node.Mean(use), node.StdDev(use)))
            else:
                booked.append((col, is_int, node.Min(use), node.Max(use),
                               None, None, None))
        # Count each string leaf's values in the SAME event loop (Take is lazy;
        # it triggers together with the numeric actions when first accessed).
        booked_str = [(col, df.Take["std::string"](col)) for col in scols]
        nt = num.setdefault(tree_path, {})
        for col, is_int, rmin, rmax, cnt, cmean, cstd in booked:
            lo, hi = rmin.GetValue(), rmax.GetValue()
            # After the sentinel cut a leaf may have no surviving values;
            # RDataFrame then yields lo > hi -- skip it (no histogram).
            if not (lo <= hi):
                continue
            stat = ((int(cnt.GetValue()), cmean.GetValue(), cstd.GetValue())
                    if autoscale else None)
            nt[col] = (lo, hi, is_int, stat)
        if booked_str:
            st = strc.setdefault(tree_path, {})
            for col, take in booked_str:
                st[col] = Counter(str(v) for v in take.GetValue())
        print("  ranged {}::{} ({} cols{}{})".format(
            info["label"], tree_path, len(kept),
            ", {} string".format(len(scols)) if scols else "",
            ", {} ignored".format(n_skip) if n_skip else ""))
    return num, strc


def fill_input(info, binning, limit, floor, ceiling, outdir, selection,
               overrides):
    """
    Pass 2 for ONE input: write one output ROOT file per tree, filling the
    numeric histograms from a fresh event loop and the string (categorical)
    histograms straight from the pass-1 counts.  Writes only its own files, so
    this is safe to run concurrently for the two inputs.  Returns the number of
    output files written.
    """
    n_out = 0
    for tree_path, short in info["trees"]:
        b_t = binning.get(tree_path, {})
        if not b_t:
            continue
        df = build_dataframe(tree_path, info["files"], limit)
        sel = resolve_selection(selection, tree_path, short)
        if sel:
            df = df.Filter(sel)       # same entry-level cut as the range scan
        # The two inputs may not have the same leaves (e.g. MC-only truth/weight
        # branches): only fill columns present in THIS tree.
        have = {str(c) for c in df.GetColumnNames()}
        # Which present columns are numeric arrays (RVec) -> fill by flattening
        # their elements, with the element-wise sentinel window (same as pass 1).
        is_array_col = {col: bool(array_element_type(df.GetColumnType(col)))
                        for col in have}
        hists = []
        str_hists = []
        file_str_counts = info.get("str_counts", {}).get(tree_path, {})
        for col, spec in b_t.items():
            if col not in have:
                continue
            if spec[0] == "str":
                # Categorical leaf: fill a labeled TH1D straight from the counts
                # gathered in pass 1 (no second read). The shared label list
                # keeps the two inputs' bins aligned.
                _kind, labs = spec
                counts = file_str_counts.get(col, {})
                h = ROOT.TH1D("h_" + col, "{};{};entries".format(col, col),
                              len(labs), 0.0, float(len(labs)))
                xa = h.GetXaxis()
                for i, lab in enumerate(labs, start=1):
                    xa.SetBinLabel(i, lab if lab != "" else "(empty)")
                    h.SetBinContent(i, counts.get(lab, 0))
                h.SetEntries(sum(counts.values()))
                if len(labs) > 6:
                    xa.LabelsOption("v")   # vertical labels when crowded
                str_hists.append((col, h))
                continue
            title = "h_" + col, "{};{};entries".format(col, col)
            if spec[0] == "log":
                _kind, nb, edges = spec
                model = ROOT.RDF.TH1DModel(title[0], title[1], nb, edges)
            else:
                _kind, nb, xlo, xhi = spec
                model = ROOT.RDF.TH1DModel(title[0], title[1], nb, xlo, xhi)
            lf, cl = leaf_cut(resolve_override(overrides, tree_path, short, col),
                              floor, ceiling)
            node, use = windowed_column(df, col, is_array_col.get(col, False),
                                        lf, cl)
            hists.append((col, node.Histo1D(model, use)))

        out_name = "{}_{}.root".format(info["label"], info["tokens"][tree_path])
        out_path = os.path.join(outdir, out_name)
        fout = ROOT.TFile(out_path, "RECREATE")
        for col, hptr in hists:              # GetValue() triggers the loop
            fout.WriteTObject(hptr.GetValue(), "h_" + col)
        for col, h in str_hists:
            fout.WriteTObject(h, "h_" + col)
        fout.Close()
        n_out += 1
        print("  wrote {}  ({} histograms)".format(
            out_path, len(hists) + len(str_hists)))
    return n_out


def run_per_input(func, items, mode, nworkers):
    """
    Apply `func` to each input, returning the results in input order.
      mode "proc"   -> each input in its OWN process (real parallelism, no GIL;
                       uses the 'spawn' start method so ROOT is clean per child)
      mode "serial" -> one at a time
    `func` must be picklable for "proc" (a module-level function or a
    functools.partial of one -- not a local closure).
    """
    if len(items) > 1 and mode == "proc":
        ctx = mp.get_context("spawn")
        with ProcessPoolExecutor(max_workers=nworkers, mp_context=ctx) as ex:
            return list(ex.map(func, items))
    return [func(it) for it in items]


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Histogram every scalar numeric leaf of every tree in two "
                    "ROOT files, with shared binning so the two can overlay.")
    parser.add_argument("--input1", help="first input: a .root file, or a "
                        ".txt file listing one .root file per line (chained). "
                        "$VARS and ~ are expanded. (default: config 'input1', "
                        "else $THENEWESFILE)")
    parser.add_argument("--input2", help="second input: a .root file, or a "
                        ".txt file listing one .root file per line (chained). "
                        "$VARS and ~ are expanded. (default: config 'input2', "
                        "else $THENEWCCFILE)")
    parser.add_argument("--label1", help="output filename prefix for input1 "
                        "(required: this flag or config 'label1')")
    parser.add_argument("--label2", help="output filename prefix for input2 "
                        "(required: this flag or config 'label2')")
    parser.add_argument("-l", "--limit", type=int, default=None,
                        help="max entries read per tuple (default 50000; "
                             "0 = all -- slow, the TP trees have 120-180M "
                             "entries). Also a config key 'limit'; the flag "
                             "overrides it.")
    parser.add_argument("-p", "--processors", type=int, default=None,
                        help="process-level parallelism (default 1 = single, "
                             "safe for spinning disk). 2 = process input1 and "
                             "input2 in two separate processes (true "
                             "parallelism, no GIL). Values >2 are treated as 2 "
                             "(there are only two inputs). Also a config key "
                             "'processors'; the flag overrides it.")
    parser.add_argument("-o", "--outdir",
                        help="output directory (overrides the 'outdir' in "
                             "--config; default: current dir / $PWD)")
    parser.add_argument("-n", "--nbins", type=int, default=100,
                        help="bins for floating-point leaves (default: 100)")
    parser.add_argument("-c", "--config", help="JSON file of per-leaf range/bin "
                        "overrides and an 'ignore' list (see "
                        "config/dune_escc.json, config/minerva.json)")
    parser.add_argument("--save-ranges", dest="save_ranges", default=None,
                        help="write the binning actually used to this JSON "
                             "file (default: <outdir>/binning_found.json); a "
                             "UTC timestamp is inserted before .json so runs "
                             "keep distinct versions. Reuse it with --config. "
                             "Pass 'none' to disable. Also a config key "
                             "'save_ranges'; the flag overrides it.")
    parser.add_argument("--floor", type=float, default=None,
                        help="per leaf, keep only values strictly > FLOOR "
                             "before ranging/filling, dropping low sentinels "
                             "like -9999. The cut is per leaf, so it drops the "
                             "entry only from that leaf's histogram (overrides "
                             "a 'floor' in --config)")
    parser.add_argument("--ceiling", type=float, default=None,
                        help="per leaf, keep only values strictly < CEILING "
                             "before ranging/filling (same per-leaf rule as "
                             "--floor), dropping blow-up/garbage values that "
                             "would otherwise stretch the axis. Default 1e12; "
                             "e.g. --ceiling 1e6 for MINERvA. Overrides a "
                             "'ceiling' in --config; set very large to disable")
    parser.add_argument("--autoscaleX", choices=["off", "left", "right", "both"],
                        default=None,
                        help="trim each leaf's VALUE (x) axis toward mean +/- "
                             "N*stddev (N from --autoscaleN) instead of the full "
                             "data range, on the chosen side(s): 'left' trims the "
                             "low end only (keeps the real data maximum, so long "
                             "tails stay visible), 'right' trims the high end "
                             "only, 'both' trims both, 'off' uses the full "
                             "[min, max] range. Leaves with an explicit min/max "
                             "in --config are always left as configured. May "
                             "also be set with an 'autoscaleX' config key; the "
                             "flag overrides it. Default 'left'.")
    parser.add_argument("--autoscaleN", type=int, default=None, metavar="N",
                        help="number of standard deviations to keep on each "
                             "autoscaled side (the N in mean +/- N*stddev); "
                             "0 disables autoscaling just like --autoscaleX off. "
                             "Default 5. Overrides an 'autoscaleN' in --config.")
    parser.add_argument("--omit_sz", action="store_true",
                        help="skip leaves whose name ends in '_sz' (array-size "
                             "counters). A config \"omit_sz\": true/false "
                             "OVERRIDES this flag (like omit_arrays).")
    parser.add_argument("--omit_arrays", action="store_true",
                        help="skip numeric ARRAY (RVec) leaves. By default each "
                             "array leaf (e.g. MasterAnaDev_BlobNClusters) is "
                             "histogrammed by flattening all its elements. A "
                             "config \"omit_arrays\": true/false OVERRIDES this "
                             "flag.")
    parser.add_argument("--run-stamp", dest="run_stamp", default=None,
                        help="put this run under a fresh subdirectory "
                             "<outdir>/RUN_STAMP/ (root/ holds the histograms, "
                             "config/ the saved binning). Used by "
                             "scripts/runtest.sh so each run is self-contained; "
                             "the directories are created here as needed. "
                             "Omit to write straight into --outdir.")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    # Reject unknown top-level config keys (typos) before using anything -- a
    # misspelled key is silently ignored otherwise. See VALID_CONFIG_KEYS.
    try:
        rc.check_keys(config, VALID_CONFIG_KEYS)
    except rc.ConfigKeyError as exc:
        sys.exit("ERROR: {} in {}".format(exc, args.config))
    # Where output goes. With --run-stamp, carve a fresh self-contained run dir
    # out of the config's outdir (histograms in root/, saved binning in
    # config/) -- this is how scripts/runtest.sh keeps runs apart without
    # having to parse the config itself. -o/--outdir still wins if given.
    run_cfg_dir = None
    if args.outdir is not None:
        outdir = args.outdir
    elif args.run_stamp:
        base = run_output_base(config, args.config)
        outdir = os.path.join(base, args.run_stamp, "root")
        run_cfg_dir = os.path.join(base, args.run_stamp, "config")
    else:
        outdir = config["outdir"] or os.getcwd()
    overrides = config["overrides"]
    ignore = set(config["ignore"])
    selection = config["selection"] or {}
    # Resolve the settings that can come from the command line, the config, an
    # env var, or a default (sources and precedence declared in
    # _settings_spec()). ceiling defaults to a high 1e12 so run-away values
    # never stretch an axis even with no config; it is a per-leaf drop cut,
    # exactly like the floor. nbins and omit_arrays stay config-first (a config
    # value OVERRIDES the flag); the rest are command-line-first.
    settings = rc.resolve(args, config, _settings_spec())
    default_nbins = settings.nbins
    floor = settings.floor
    ceiling = settings.ceiling
    omit_arrays = settings.omit_arrays
    print("Array leaves: {}".format(
        "omitted" if omit_arrays
        else "histogrammed (flatten elements)"))
    if args.config:
        print("Loaded {} leaf override(s) and {} ignore rule(s) from {}".format(
            len(overrides), len(ignore), args.config))
    if floor is not None:
        print("Floor cut: per leaf, keeping only values > {}".format(floor))
    print("Ceiling cut: per leaf, keeping only values < {:g}".format(ceiling))
    for key in sorted(selection):
        print("Selection [{}]: keep entries with  {}".format(
            key, selection[key]))
    # autoscaleN is the number of stddevs kept on each trimmed side; 0 disables
    # autoscaling entirely (resolved in _settings_spec(): --autoscaleN, else
    # the config "autoscaleN", else the historical default of 5).
    nsigma = settings.autoscaleN
    # autoscaleX is the side(s) to trim; it may come from the config, which
    # argparse's 'choices' does not police, so validate the resolved value here.
    autoscale_x = settings.autoscaleX
    if autoscale_x not in ("off", "left", "right", "both"):
        sys.exit("ERROR: autoscaleX must be one of off/left/right/both, got {!r} "
                 "(from --autoscaleX or the config 'autoscaleX')"
                 .format(autoscale_x))
    need_stats = autoscale_x != "off" and nsigma != 0
    if need_stats:
        sides = {"left": "low end", "right": "high end",
                 "both": "both ends"}[autoscale_x]
        print("Autoscale: {} -- trim the {} toward mean +/- {}*stddev.".format(
            autoscale_x, sides, nsigma))
    elif autoscale_x == "off":
        print("Autoscale: off -- full [min, max] data range.")
    else:
        print("Autoscale: off (autoscaleN=0) -- full [min, max] data range.")

    # Input files and labels: a command-line flag wins, else the --config
    # ("input1"/"input2"/"label1"/"label2"), else the legacy env vars
    # THENEWESFILE/THENEWCCFILE (all resolved in _settings_spec()).
    file1 = settings.input1
    file2 = settings.input2
    if not file1 or not file2:
        sys.exit("ERROR: need two inputs. Give 'input1'/'input2' in the "
                 "--config file, pass --input1=... --input2=..., or set "
                 "THENEWESFILE and THENEWCCFILE.")
    specs = [file1, file2]
    labels = [settings.label1, settings.label2]
    if not labels[0] or not labels[1]:
        sys.exit("ERROR: need both labels. Give 'label1'/'label2' in the "
                 "--config file, or pass --label1=... --label2=...")

    # Record the config this run actually used -- every "includeJson" expanded
    # and the resolved command-line settings applied -- as input_config.json in
    # the run's config area (the --run-stamp config/ dir, else the output dir).
    # runconfig.dump_config takes the path from here, so it stays independent of
    # this tool's directory layout.
    cfg_area = run_cfg_dir if run_cfg_dir else outdir
    print("Effective config -> {}".format(
        rc.dump_config(config, os.path.join(cfg_area, "input_config.json"),
                       settings=settings)))

    # Parallelism policy (default: single process -- safe for spinning disk).
    # --processors splits the work across the two inputs, so it is capped to 2.
    if settings.processors > 2:
        print("NOTE: --processors {} capped to 2 (there are two inputs)."
              .format(settings.processors))
    nproc = max(1, min(2, settings.processors))
    if nproc > 1:
        mode, nworkers = "proc", nproc
        print("Processors: 2 -- input1 and input2 in separate processes.")
    else:
        mode, nworkers = "serial", 1
        print("Single process (safe for spinning disk).")
    if settings.limit and settings.limit > 0:
        print("Entry limit {} per tuple.".format(settings.limit))

    if not os.path.isdir(outdir):
        os.makedirs(outdir)

    # Discover trees and the reference schema from the FIRST file of each input,
    # then preflight the remaining files.  Every file chained for a tree must
    # contain that tree AND all of the first file's branches for it: a file
    # missing a tree or any branch (e.g. the ev_* run/gate leaves, which every
    # valid entry carries) is dropped with a warning and the run continues on
    # the rest.  Without this, RDataFrame sets up its column readers from the
    # first file and aborts mid-loop the moment it reaches a file lacking one of
    # those branches ("error while notifying the proxies" / TChain LoadTree -6).
    # per_file: list of dicts, in file order:
    #   {"stem", "label", "files", "trees": [(tree_path, short_name), ...], ...}
    per_file = []
    for spec, want_label in zip(specs, labels):
        file_list, stem = resolve_inputs(spec)
        f0 = open_file(file_list[0])         # structure/schema from first file
        trees = find_trees(f0)
        # Drop whole trees named in the config "ignore" list before anything
        # reads them (so they cost nothing).
        dropped_trees = [s for tp, s in trees if tree_ignored(ignore, tp, s)]
        trees = [(tp, s) for tp, s in trees if not tree_ignored(ignore, tp, s)]
        ref_branches = {}                    # tree_path -> set(branch names)
        for tp, _short in trees:
            t0 = f0.Get(tp)
            ref_branches[tp] = set(b.GetName() for b in t0.GetListOfBranches())
        f0.Close()
        label = want_label

        # Keep the first file (it defines the schema), preflight the rest.
        good_files = [file_list[0]]
        for fn in file_list[1:]:
            ff = ROOT.TFile.Open(fn)
            if (not ff) or ff.IsZombie():
                print("  WARNING: skipping unreadable file: {}".format(fn))
                if ff:
                    ff.Close()
                continue
            reason = None
            for tp, _short in trees:
                t = ff.Get(tp)
                if not t:
                    reason = "missing tree '{}'".format(tp)
                    break
                missing = ref_branches[tp] - set(
                    b.GetName() for b in t.GetListOfBranches())
                if missing:
                    reason = ("{} missing {} branch(es), e.g. {}".format(
                        tp, len(missing), ", ".join(sorted(missing)[:5])))
                    break
            ff.Close()
            if reason:
                print("  WARNING: skipping {} -- {}".format(
                    os.path.basename(fn), reason))
                continue
            good_files.append(fn)

        per_file.append({"stem": stem, "label": label, "files": good_files,
                         "trees": trees, "tokens": tree_tokens(trees)})
        print("\n{}".format(spec))
        nskip = len(file_list) - len(good_files)
        if nskip:
            print("  label: {}  ({} of {} file{} chained; {} skipped on schema "
                  "mismatch)".format(label, len(good_files), len(file_list),
                                     "" if len(file_list) == 1 else "s", nskip))
        else:
            print("  label: {}  ({} file{} chained)".format(
                label, len(good_files), "" if len(good_files) == 1 else "s"))
        for tp, _short in trees:
            print("  tree : {}".format(tp))
        for s in dropped_trees:
            print("  tree : {}  (ignored)".format(s))

    # ---- Pass 1: shared binning from combined min/max across both files ----
    print("\nPass 1/2: scanning ranges ...")
    # Scan each input (optionally the two in parallel processes), then MERGE the
    # partials deterministically so the output never depends on worker ordering.
    scan_fn = partial(scan_input, limit=settings.limit, ignore=ignore, floor=floor,
                      ceiling=ceiling, omit_sz=settings.omit_sz,
                      omit_arrays=omit_arrays,
                      autoscale=need_stats, selection=selection,
                      overrides=overrides)
    scanned = run_per_input(scan_fn, per_file, mode, nworkers)

    # ranges[tree_path][col] = [lo, hi]; integer[tree_path][col] = bool
    # stats[tree_path][col] = [(n, mean, stddev), ...] per file (--autoscale)
    # str_labels[tree_path][col] = set of label values, unioned across files.
    ranges, integer, stats, str_labels = {}, {}, {}, {}
    for info, (num, strc) in zip(per_file, scanned):
        info["str_counts"] = strc
        for tree_path, cols in num.items():
            r_t = ranges.setdefault(tree_path, {})
            i_t = integer.setdefault(tree_path, {})
            s_t = stats.setdefault(tree_path, {})
            for col, (lo, hi, is_int, stat) in cols.items():
                if col in r_t:
                    r_t[col][0] = min(r_t[col][0], lo)
                    r_t[col][1] = max(r_t[col][1], hi)
                else:
                    r_t[col] = [lo, hi]
                i_t[col] = i_t.get(col, False) or is_int
                if stat is not None:
                    s_t.setdefault(col, []).append(stat)
        for tree_path, cols in strc.items():
            lab_t = str_labels.setdefault(tree_path, {})
            for col, counter in cols.items():
                lab_t.setdefault(col, set()).update(counter.keys())

    # Map tree_path -> short tree name, for resolving config overrides.
    short_of = {tp: short for info in per_file
                for tp, short in info["trees"]}

    # binning[tree_path][col] = ("lin", nbins, xlo, xhi)
    #                        or  ("log", nbins, edges_array)   when logx is set
    # found["tree_path:col"] = {min, max, nbins[, logy][, logx]} (--save-ranges)
    binning = {}
    found = {}
    for tree_path, cols in ranges.items():
        b_t = binning.setdefault(tree_path, {})
        short = short_of.get(tree_path, tree_path)
        for col, (lo, hi) in cols.items():
            ov = resolve_override(overrides, tree_path, short, col)
            # --autoscale: trim the data range toward mean +/- nsigma stddev
            # (pooled over both files) on the chosen side(s). 'left' moves the low edge
            # up but keeps the real data max (so long tails stay visible),
            # 'right' moves the high edge down, 'both' does both. Skipped when
            # the config fixes this leaf's min/max.
            if (need_stats and "min" not in ov and "max" not in ov):
                st = combine_stats(stats.get(tree_path, {}).get(col, []))
                if st and st[2] > 0:
                    _n, mean, std = st
                    new_lo, new_hi = lo, hi
                    if autoscale_x in ("left", "both"):
                        new_lo = max(lo, mean - nsigma * std)
                    if autoscale_x in ("right", "both"):
                        new_hi = min(hi, mean + nsigma * std)
                    if new_hi > new_lo:
                        lo, hi = new_lo, new_hi
            nb, xlo, xhi = make_binning(lo, hi, default_nbins,
                                        integer[tree_path][col], ov)
            entry = {"nbins": nb}
            if ov.get("logx"):
                # Log-spaced bins (needs a positive range).
                logb = log_binning(nb, xlo, xhi)
                if logb is None:
                    print("  WARNING: {}:{} logx ignored (no positive range "
                          "[{}, {}])".format(short, col, xlo, xhi))
                    b_t[col] = ("lin", nb, xlo, xhi)
                    entry["min"], entry["max"] = xlo, xhi
                else:
                    edges, xlo, xhi = logb
                    b_t[col] = ("log", nb, edges)
                    entry["min"], entry["max"] = xlo, xhi
                    entry["logx"] = True
            else:
                b_t[col] = ("lin", nb, xlo, xhi)
                entry["min"], entry["max"] = xlo, xhi
            if ov.get("logy"):
                entry["logy"] = True
            # Carry a per-leaf floor/ceiling override into the saved config so
            # reusing it reproduces the SAME cut (the global floor/ceiling are
            # written at the top level; these record only where a leaf differs).
            lf, cl = leaf_cut(ov, floor, ceiling)
            if lf != floor:
                entry["floor"] = lf
            if cl != ceiling:
                entry["ceiling"] = cl
            found["{}:{}".format(tree_path, col)] = entry
            if ov:
                print("  override {}:{} -> {}".format(short, col, b_t[col]))

    # String leaves: the shared x-axis is the sorted union of label values seen
    # in either input, so the two output histograms have identical labeled bins.
    for tree_path, cols in str_labels.items():
        b_t = binning.setdefault(tree_path, {})
        short = short_of.get(tree_path, tree_path)
        for col, labels in cols.items():
            if not labels:
                continue
            labs = sorted(labels)
            b_t[col] = ("str", labs)
            ov = resolve_override(overrides, tree_path, short, col)
            entry = {"nbins": len(labs), "labels": labs}
            if ov.get("logy"):
                entry["logy"] = True
            found["{}:{}".format(tree_path, col)] = entry

    # Save the binning actually used, as a reusable config.
    save_path = settings.save_ranges
    if save_path is None:
        save_dir = run_cfg_dir if run_cfg_dir else outdir
        save_path = os.path.join(save_dir, "binning_found.json")
    if str(save_path).lower() != "none":
        save_path, created = timestamped_path(save_path)
        write_found_config(save_path, found, ignore, default_nbins, created,
                           floor, selection, ceiling)
        print("\nSaved binning of {} leaves -> {}".format(
            len(found), save_path))

    # ---- Pass 2: fill and write one output file per (input file, tree) -----
    print("\nPass 2/2: filling histograms -> {} ...".format(
        os.path.abspath(outdir)))
    fill_fn = partial(fill_input, binning=binning, limit=settings.limit,
                      floor=floor, ceiling=ceiling, outdir=outdir,
                      selection=selection, overrides=overrides)
    n_out = sum(run_per_input(fill_fn, per_file, mode, nworkers))

    print("\nDone: {} output file(s) written.".format(n_out))


if __name__ == "__main__":
    main()
