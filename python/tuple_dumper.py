# modified using Claude Code with Opus 4.8 by H. Schellman on 2026-11-26 at 18:33 UTC
"""
tuple_dumper.py

Take two inputs -- each either a single ROOT file or a .txt file listing many
ROOT files to chain together (e.g. the ES and CC tpstream samples) -- and,
for every
TTree ("tuple") they contain -- including trees nested inside TDirectories --
write an output ROOT file

    <inputname>_<tuplename>.root

holding one histogram per scalar float/integer leaf in that tree.

Key feature: for any (tree, leaf) that appears in BOTH input files the
histogram binning (range + number of bins) is identical in the two output
files, so the two can be overlaid directly.

Only scalar leaves whose type is a floating point or integer type are
histogrammed for now; strings, arrays (RVec/vector) and other structures
are skipped.

Implementation uses ROOT's RDataFrame so that, no matter how many leaves a
tree has, each tree is read at most twice: once to find the shared min/max
of every leaf, once to fill every histogram.  Use --limit to cap the number
of entries read per tuple (handy for quick tests on the huge TP trees).

Usage:
    python tuple_dumper.py --input1=$FILE1 --input2=$FILE2
    python tuple_dumper.py --input1=a.root --input2=b.root --limit=100000 -o out
    python tuple_dumper.py --input1=a.root --input2=b.root --config=ranges.json
    python tuple_dumper.py --input1=mc.txt --input2=data.txt   # chain lists
    python tuple_dumper.py ... --floor=-9999 --autoscale --omit_sz

If --input1/--input2 are omitted they fall back to $THENEWESFILE and
$THENEWCCFILE.  --config points at a JSON file that overrides the automatic
range/#bins for named leaves (e.g. to clip -99999 sentinel values once you
have seen them in the PDFs) and can list leaves to ignore entirely; see
config/dune_escc.json and config/minerva.json.

Other options:
    --floor X     drop entries with any leaf <= X (sentinels) before binning
    --autoscale   set each axis to mean +/- 5*stddev instead of the full range
    --omit_sz     skip array-size counter leaves (names ending in _sz)

Run inside the `cltest` conda environment (PyROOT / ROOT 6.40).
"""

import argparse
import hashlib
import json
import math
import os
import sys
import time
from array import array

import ROOT

ROOT.gROOT.SetBatch(True)
ROOT.gErrorIgnoreLevel = ROOT.kWarning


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
    if spec.lower().endswith(".txt"):
        files = read_file_list(spec)
        stem = os.path.basename(spec)[:-len(".txt")]
    else:
        files = [spec]
        stem = input_stem(spec)
    missing = [f for f in files if not os.path.exists(f)]
    if missing:
        sys.exit("ERROR: {} input file(s) not found, e.g.:\n  {}".format(
            len(missing), "\n  ".join(missing[:5])))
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


def short_label(stem, maxlen=60):
    """
    A filesystem-friendly label for an input file.  These tpstream names can
    be ~190 chars, which blows past the 255-byte filename limit once a tree
    name is appended, so long stems are truncated and tagged with a short
    hash of the full stem to keep the two inputs distinct.
    """
    if len(stem) <= maxlen:
        return stem
    tag = hashlib.md5(stem.encode()).hexdigest()[:8]
    return stem[:maxlen] + "_" + tag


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


def numeric_columns(df):
    """
    Return [(colname, type_name, is_integer)] for scalar numeric columns of
    an RDataFrame, skipping strings, arrays (RVec/vector) and other types.
    """
    out = []
    for col in df.GetColumnNames():
        col = str(col)
        tname = df.GetColumnType(col)
        if tname not in NUMERIC_TYPES:
            continue              # skips string, RVec<...>, vector<...>, etc.
        out.append((col, tname, tname in INT_TYPES))
    return out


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
    if lo == hi:
        if is_integer:
            return (1, lo - 0.5, lo + 0.5)
        pad = abs(lo) * 0.01 if lo != 0 else 0.5
        return (nbins, lo - pad, hi + pad)
    if is_integer:
        lo_i = int(ROOT.TMath.Floor(lo))
        hi_i = int(ROOT.TMath.Ceil(hi))
        span = hi_i - lo_i + 1
        bins = span if span <= nbins else nbins
        return (bins, lo_i - 0.5, hi_i + 0.5)
    pad = (hi - lo) * 0.02
    return (nbins, lo - pad, hi + pad)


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


def parse_jsonc(path):
    """
    Parse a JSON config that may contain comments. Uses commentjson if it is
    installed; otherwise falls back to stripping comments/trailing commas.
    """
    with open(path) as fh:
        text = fh.read()
    try:
        import commentjson
        return commentjson.loads(text)
    except ImportError:
        return json.loads(_strip_jsonc(text))
    except Exception:
        # commentjson is present but choked (e.g. a trailing comma); try the
        # built-in stripper before giving up.
        return json.loads(_strip_jsonc(text))


def load_config(path):
    """Load the JSON(C) config, or return an empty config."""
    if not path:
        return {"nbins": None, "overrides": {}, "ignore": [], "floor": None}
    if not os.path.isfile(path):
        sys.exit("ERROR: config file not found: {}".format(path))
    cfg = parse_jsonc(path)
    cfg.setdefault("overrides", {})
    cfg.setdefault("nbins", None)
    cfg.setdefault("ignore", [])
    cfg.setdefault("floor", None)
    return cfg


def floored(df, col, floor):
    """
    RDataFrame node that keeps only entries with col > floor, so sentinel
    values (e.g. -9999) are dropped before a leaf is ranged or histogrammed.
    floor is None -> no cut.
    """
    if floor is None:
        return df
    return df.Filter("{} > {}".format(col, repr(float(floor))))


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
    ss = 0.0
    for ni, mi, si in parts:
        if ni > 0:
            ss += (ni - 1) * si * si + ni * (mi - mean) ** 2
    var = ss / (n - 1)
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
                       floor=None):
    """
    Write a config-format JSON of the binning actually used, so it can be
    reused verbatim (--config) on another file to get identical axes.
    `found` maps "tree_path:col" -> {min, max, nbins[, logy][, logx]}.
    """
    doc = {
        "_comment": "Auto-generated by tuple_dumper.py: the binning actually "
                    "used for this run. Pass it back with --config to apply "
                    "these exact ranges (and the same ignore/floor) to another "
                    "file. Edit freely; keys are 'tree/path:leaf'.",
        "created": created,
        "nbins": default_nbins,
        "floor": floor,
        "ignore": sorted(ignore),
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


def open_file(path):
    f = ROOT.TFile.Open(path)
    if not f or f.IsZombie():
        sys.exit("ERROR: could not open ROOT file: {}".format(path))
    return f


def build_dataframe(tree_path, files, limit):
    """RDataFrame over one tree chained across all `files` (a list)."""
    vec = ROOT.std.vector("string")()
    for f in files:
        vec.push_back(f)
    df = ROOT.RDataFrame(tree_path, vec)
    if limit and limit > 0:
        df = df.Range(0, limit)
    return df


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Histogram every scalar numeric leaf of every tree in two "
                    "ROOT files, with shared binning so the two can overlay.")
    parser.add_argument("--input1", help="first input: a .root file, or a "
                        ".txt file listing one .root file per line (chained). "
                        "(default: $THENEWESFILE)")
    parser.add_argument("--input2", help="second input: a .root file, or a "
                        ".txt file listing one .root file per line (chained). "
                        "(default: $THENEWCCFILE)")
    parser.add_argument("--label1", help="output filename prefix for input1 "
                        "(default: a shortened form of its filename)")
    parser.add_argument("--label2", help="output filename prefix for input2 "
                        "(default: a shortened form of its filename)")
    parser.add_argument("--limit", type=int, default=0,
                        help="max entries read per tuple (0 = all). Using a "
                             "limit disables multithreading.")
    parser.add_argument("-o", "--outdir", default=os.getcwd(),
                        help="output directory (default: current dir / $PWD)")
    parser.add_argument("-n", "--nbins", type=int, default=100,
                        help="bins for floating-point leaves (default: 100)")
    parser.add_argument("--config", help="JSON file of per-leaf range/bin "
                        "overrides and an 'ignore' list (see "
                        "config/dune_escc.json, config/minerva.json)")
    parser.add_argument("--save-ranges", dest="save_ranges", default=None,
                        help="write the binning actually used to this JSON "
                             "file (default: <outdir>/binning_found.json); a "
                             "UTC timestamp is inserted before .json so runs "
                             "keep distinct versions. Reuse it with --config. "
                             "Pass 'none' to disable.")
    parser.add_argument("--floor", type=float, default=None,
                        help="require every leaf value be strictly > FLOOR "
                             "before ranging/filling, dropping sentinels like "
                             "-9999 entirely (overrides a 'floor' in --config)")
    parser.add_argument("--autoscale", action="store_true",
                        help="set each leaf's axis to mean +/- 5*stddev "
                             "(clamped to the data range) instead of the full "
                             "range; leaves with an explicit min/max in "
                             "--config are left as configured")
    parser.add_argument("--omit_sz", action="store_true",
                        help="skip leaves whose name ends in '_sz' (array-size "
                             "counters)")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    overrides = config["overrides"]
    ignore = set(config["ignore"])
    default_nbins = config["nbins"] if config["nbins"] else args.nbins
    floor = args.floor if args.floor is not None else config["floor"]
    if args.config:
        print("Loaded {} leaf override(s) and {} ignore rule(s) from {}".format(
            len(overrides), len(ignore), args.config))
    if floor is not None:
        print("Floor cut: keeping only entries with each leaf > {}".format(
            floor))
    if args.autoscale:
        print("Autoscale: axes set to mean +/- 5*stddev (clamped to data).")

    file1 = args.input1 or os.environ.get("THENEWESFILE")
    file2 = args.input2 or os.environ.get("THENEWCCFILE")
    if not file1 or not file2:
        sys.exit("ERROR: need two inputs. Pass --input1=... --input2=... or "
                 "set THENEWESFILE and THENEWCCFILE.")
    specs = [file1, file2]
    labels = [args.label1, args.label2]

    # --limit uses RDataFrame::Range, which is incompatible with implicit MT.
    if args.limit and args.limit > 0:
        print("Entry limit {} per tuple (single-threaded).".format(args.limit))
    else:
        ROOT.EnableImplicitMT()
        print("Multithreading enabled ({} threads).".format(
            ROOT.GetThreadPoolSize()))

    if not os.path.isdir(args.outdir):
        os.makedirs(args.outdir)

    # Discover trees in each file.  per_file: list of dicts, in file order:
    #   {"stem", "path", "trees": [(tree_path, short_name), ...]}
    per_file = []
    for spec, want_label in zip(specs, labels):
        file_list, stem = resolve_inputs(spec)
        f = open_file(file_list[0])          # structure from the first file
        trees = find_trees(f)
        f.Close()
        label = want_label or short_label(stem)
        per_file.append({"stem": stem, "label": label, "files": file_list,
                         "trees": trees, "tokens": tree_tokens(trees)})
        print("\n{}".format(spec))
        print("  label: {}  ({} file{} chained)".format(
            label, len(file_list), "" if len(file_list) == 1 else "s"))
        for tp, _short in trees:
            print("  tree : {}".format(tp))

    # ---- Pass 1: shared binning from combined min/max across both files ----
    print("\nPass 1/2: scanning ranges ...")
    # ranges[tree_path][col] = [lo, hi]; integer[tree_path][col] = bool
    # stats[tree_path][col] = [(n, mean, stddev), ...] per file (--autoscale)
    ranges, integer, stats = {}, {}, {}
    for info in per_file:
        for tree_path, short in info["trees"]:
            df = build_dataframe(tree_path, info["files"], args.limit)
            cols = numeric_columns(df)
            # Drop leaves named in the config's "ignore" list, and (with
            # --omit_sz) any array-size counter leaf ending in "_sz".
            kept = [c for c in cols
                    if not is_ignored(ignore, tree_path, short, c[0])
                    and not (args.omit_sz and c[0].endswith("_sz"))]
            n_skip = len(cols) - len(kept)
            if not kept:
                continue
            booked = []
            for col, _tname, is_int in kept:
                node = floored(df, col, floor)
                if args.autoscale:
                    booked.append((col, is_int, node.Min(col), node.Max(col),
                                   node.Count(), node.Mean(col),
                                   node.StdDev(col)))
                else:
                    booked.append((col, is_int, node.Min(col), node.Max(col),
                                   None, None, None))
            # Access forces a single event loop that fills every action.
            r_t = ranges.setdefault(tree_path, {})
            i_t = integer.setdefault(tree_path, {})
            s_t = stats.setdefault(tree_path, {})
            for col, is_int, rmin, rmax, cnt, cmean, cstd in booked:
                lo, hi = rmin.GetValue(), rmax.GetValue()
                # After the floor cut a leaf may have no surviving entries;
                # RDataFrame then yields lo > hi -- skip it (no histogram).
                if not (lo <= hi):
                    continue
                if col in r_t:
                    r_t[col][0] = min(r_t[col][0], lo)
                    r_t[col][1] = max(r_t[col][1], hi)
                else:
                    r_t[col] = [lo, hi]
                i_t[col] = i_t.get(col, False) or is_int
                if args.autoscale:
                    s_t.setdefault(col, []).append(
                        (int(cnt.GetValue()), cmean.GetValue(),
                         cstd.GetValue()))
            print("  ranged {}::{} ({} cols{})".format(
                info["label"], tree_path, len(kept),
                ", {} ignored".format(n_skip) if n_skip else ""))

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
            # --autoscale: narrow the data range to mean +/- 5 stddev (over
            # both files), clamped to [lo, hi]. Skipped when the config fixes
            # this leaf's min/max.
            if (args.autoscale and "min" not in ov and "max" not in ov):
                st = combine_stats(stats.get(tree_path, {}).get(col, []))
                if st and st[2] > 0:
                    _n, mean, std = st
                    a_lo = max(lo, mean - 5.0 * std)
                    a_hi = min(hi, mean + 5.0 * std)
                    if a_hi > a_lo:
                        lo, hi = a_lo, a_hi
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
            found["{}:{}".format(tree_path, col)] = entry
            if ov:
                print("  override {}:{} -> {}".format(short, col, b_t[col]))

    # Save the binning actually used, as a reusable config.
    save_path = args.save_ranges
    if save_path is None:
        save_path = os.path.join(args.outdir, "binning_found.json")
    if str(save_path).lower() != "none":
        save_path, created = timestamped_path(save_path)
        write_found_config(save_path, found, ignore, default_nbins, created,
                           floor)
        print("\nSaved binning of {} leaves -> {}".format(
            len(found), save_path))

    # ---- Pass 2: fill and write one output file per (input file, tree) -----
    print("\nPass 2/2: filling histograms -> {} ...".format(
        os.path.abspath(args.outdir)))
    n_out = 0
    for info in per_file:
        for tree_path, short in info["trees"]:
            b_t = binning.get(tree_path, {})
            if not b_t:
                continue
            df = build_dataframe(tree_path, info["files"], args.limit)
            # The two inputs may not have the same leaves (e.g. MC-only
            # truth/weight branches): only fill columns present in THIS tree.
            have = {str(c) for c in df.GetColumnNames()}
            hists = []
            for col, spec in b_t.items():
                if col not in have:
                    continue
                title = "h_" + col, "{};{};entries".format(col, col)
                if spec[0] == "log":
                    _kind, nb, edges = spec
                    model = ROOT.RDF.TH1DModel(title[0], title[1], nb, edges)
                else:
                    _kind, nb, xlo, xhi = spec
                    model = ROOT.RDF.TH1DModel(title[0], title[1], nb, xlo, xhi)
                node = floored(df, col, floor)
                hists.append((col, node.Histo1D(model, col)))

            out_name = "{}_{}.root".format(
                info["label"], info["tokens"][tree_path])
            out_path = os.path.join(args.outdir, out_name)
            fout = ROOT.TFile(out_path, "RECREATE")
            for col, hptr in hists:          # GetValue() triggers the loop
                hptr.GetValue().Write("h_" + col)
            fout.Close()
            n_out += 1
            print("  wrote {}  ({} histograms)".format(out_path, len(hists)))

    print("\nDone: {} output file(s) written.".format(n_out))


if __name__ == "__main__":
    main()
