# modified using Claude Code with Opus 4.8 by H. Schellman on 2026-11-29 at 23:08 UTC
"""
find_empty.py

Scan the per-tree output of tuple_dumper.py -- the

    <label1>_<tuple>.root   and   <label2>_<tuple>.root

pairs that overlay.py draws -- and report every leaf for which ONE (or both)
of the two samples' histograms is "all zeros": either empty (no entries) or
with every entry piled into a single value so ROOT's GetStdDev() is ~0 (the
usual case is a spike at mean 0). Those pairs give an uninformative overlay --
the KS test can't run on them -- and clog long reports, so this prints them in
the "<tree>:<leaf>" form used by the config "ignore" list.

It only reads and reports; it never edits a config. Paste the printed keys
into the "ignore" list yourself (or write them to a JSON fragment with
--json and merge that in) if you decide you want them dropped from the next run.

Detection uses only ROOT's own per-histogram methods: GetEntries() == 0 (empty)
or GetStdDev() <= --max-std (all entries in one value). Pass --max-std to treat
a very small but nonzero spread as "all zeros" too.

You can scan a whole directory of pairs (--indir) or name one or more specific
files; a named file may be either sample (e.g. data_MasterAnaDev.root) -- the
script finds its partner (mc_MasterAnaDev.root) in the same directory.

Usage:
    python find_empty.py --indir out
    python find_empty.py --indir out --label1=es --label2=cc
    python find_empty.py --run-stamp 20261129T... -c config/minerva_p6_5A.json
    # one tuple, MINERvA labels (mc/data):
    python find_empty.py test/minerva5A/.../root/data_MasterAnaDev.root \
        --label1=mc --label2=data
    python find_empty.py --indir out --json out/suggested_ignore.json

Run inside the `cltest` conda environment (PyROOT / ROOT 6.40).
"""

import argparse
import glob
import json
import os
import sys

import ROOT

# Reuse the same config helpers and detached-histogram reader as overlay.py, so
# the file pairing and label/run-stamp handling match exactly.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tuple_dumper import load_config, run_output_base   # noqa: E402
from overlay import read_hists                            # noqa: E402

ROOT.gROOT.SetBatch(True)
ROOT.gErrorIgnoreLevel = ROOT.kWarning


def all_zero(h, zero_tol, include_constant):
    """
    Decide whether a histogram is "all zeros", using only ROOT's own methods.
    Returns (flag, entries, mean, stddev) so the caller can report.

    By default a histogram counts as all-zero when every entry sits within
    `zero_tol` of zero -- GetStdDev() <= zero_tol AND |GetMean()| <= zero_tol
    -- i.e. the "lots of entries but all at 0 (or nothing in range)" case the
    ignore list is meant for. An empty histogram (GetEntries()==0) always
    counts. With include_constant=True the |mean| test is dropped, so any
    single-valued leaf (a constant like run/subrun/detid, even a nonzero one)
    is flagged too.
    """
    n = h.GetEntries()
    mean = h.GetMean()
    std = h.GetStdDev()
    if n == 0:
        flag = True
    elif std > zero_tol:
        flag = False                       # has real spread -> keep it
    else:
        flag = include_constant or abs(mean) <= zero_tol
    return flag, n, mean, std


def already_ignored(ignore, token, leaf):
    """True if this leaf (or its whole tree) is already in the config 'ignore'."""
    return any(k in ignore for k in (
        "{}:{}".format(token, leaf), leaf,          # leaf forms
        token, "{}:*".format(token)))               # whole-tree forms


def has_override(overrides, token, leaf):
    """
    True if this leaf has a config override, so it shouldn't be suggested for
    'ignore': the user has deliberately shaped it (e.g. a high 'ceiling' on a
    Q^2 leaf that would otherwise look empty under a low global ceiling).
    """
    return ("{}:{}".format(token, leaf) in overrides) or (leaf in overrides)


def infer_labels(indir):
    """
    The distinct sample prefixes among the <label>_<tuple>.root files in
    `indir` -- the first underscore-delimited token of each name -- sorted.
    A valid output directory has exactly two (e.g. ['cc', 'es'] or
    ['data', 'mc']); the caller decides what to do otherwise.
    """
    names = [os.path.basename(p) for p in glob.glob(os.path.join(indir, "*.root"))]
    return sorted({n.split("_", 1)[0] for n in names if "_" in n})


def collect_pairs(roots, indir, label1, label2):
    """
    [(f1, f2, token)] file pairs to compare. If `roots` names specific files,
    each is split on whichever label prefix it carries to get its tuple token,
    and its partner is the same token under the other label in that directory
    (so naming either sample's file works). Otherwise every <label1>_*.root in
    `indir` is matched to its <label2> partner.
    """
    pre1, pre2 = label1 + "_", label2 + "_"
    pairs, seen = [], set()
    if roots:
        for path in roots:
            d = os.path.dirname(path) or "."
            base = os.path.basename(path)
            if base.startswith(pre1):
                token = base[len(pre1):-len(".root")]
            elif base.startswith(pre2):
                token = base[len(pre2):-len(".root")]
            else:
                print("  skip {} (name doesn't start with {} or {})".format(
                    base, pre1, pre2), file=sys.stderr)
                continue
            key = (d, token)
            if key in seen:
                continue
            seen.add(key)
            pairs.append((os.path.join(d, pre1 + token + ".root"),
                          os.path.join(d, pre2 + token + ".root"), token))
    else:
        files1 = sorted(glob.glob(os.path.join(indir, pre1 + "*.root")))
        if not files1:
            sys.exit("No files matching {}".format(
                os.path.join(indir, pre1 + "*.root")))
        for f1 in files1:
            token = os.path.basename(f1)[len(pre1):-len(".root")]
            pairs.append((f1, os.path.join(indir, pre2 + token + ".root"),
                          token))
    return pairs


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Report leaves whose histogram is all-zero in one of the "
                    "two samples, as <tree>:<leaf> keys for the config "
                    "'ignore' list. Read-only; never edits a config.")
    parser.add_argument("roots", nargs="*",
                        help="specific output .root file(s) to scan; each may "
                             "be either sample (e.g. data_MasterAnaDev.root) "
                             "and its partner is found in the same directory. "
                             "If none are given, --indir is scanned instead.")
    parser.add_argument("--indir", default=".",
                        help="directory with the *_<tuple>.root files "
                             "(used when no files are named)")
    parser.add_argument("--label1", default=None,
                        help="prefix of the first sample's files (default: "
                             "config 'label1', else auto-detected from the "
                             "filenames)")
    parser.add_argument("--label2", default=None,
                        help="prefix of the second sample's files (default: "
                             "config 'label2', else auto-detected from the "
                             "filenames)")
    parser.add_argument("-c", "--config",
                        help="JSON config: used for label1/label2, --run-stamp "
                             "output base, and to SKIP leaves already in its "
                             "'ignore' list")
    parser.add_argument("--zero-tol", dest="zero_tol", type=float, default=0.0,
                        help="a histogram is 'all zeros' when every entry is "
                             "within this of 0 (|mean| <= tol and stddev <= "
                             "tol); default 0.0 (exactly zero). Raise it to "
                             "allow a tiny spread/offset.")
    parser.add_argument("--include-constant", dest="include_constant",
                        action="store_true",
                        help="also flag single-valued leaves whose constant is "
                             "NOT zero (run, subrun, detid, ...) -- i.e. drop "
                             "the |mean| test and flag any leaf with no spread")
    parser.add_argument("--run-stamp", dest="run_stamp", default=None,
                        help="read the histograms from <base>/RUN_STAMP/root, "
                             "where <base> comes from the config 'outdir' (the "
                             "same run dir tuple_dumper.py --run-stamp wrote); "
                             "overrides --indir")
    parser.add_argument("--json", dest="json_out", default=None,
                        help="also write the keys to this file as a JSON "
                             'fragment {"ignore": [...]} for merging into a '
                             "config")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    if args.run_stamp:
        base = run_output_base(cfg, args.config)
        indir = os.path.join(base, args.run_stamp, "root")
    else:
        indir = args.indir
    ignore = set(cfg.get("ignore") or [])
    overrides = cfg.get("overrides") or {}
    # Labels: an explicit flag wins, then the config; otherwise auto-detect the
    # two sample prefixes from the <label>_<tuple>.root files themselves (so a
    # MINERvA mc/data run needs no flags), rather than assuming es/cc.
    label1 = args.label1 or cfg.get("label1")
    label2 = args.label2 or cfg.get("label2")
    if not (label1 and label2):
        look = (os.path.dirname(args.roots[0]) or ".") if args.roots else indir
        prefixes = infer_labels(look)
        if label1 or label2:
            given = label1 or label2
            others = [p for p in prefixes if p != given]
            if len(others) != 1:
                sys.exit("Gave one label ({}) but couldn't pick the other from "
                         "{} (prefixes found: {}). Pass both --label1/--label2."
                         .format(given, look, prefixes or "none"))
            other = others[0]
            label1, label2 = (label1 or other), (label2 or other)
        elif len(prefixes) == 2:
            label1, label2 = prefixes
        else:
            sys.exit("Could not auto-detect the two sample labels in {} "
                     "(prefixes found: {}). Pass --label1/--label2 or -c "
                     "<config>.".format(look, prefixes or "no *_*.root files"))
        print("Using labels: {} / {}  (auto-detected)".format(label1, label2),
              file=sys.stderr)

    pairs = collect_pairs(args.roots, indir, label1, label2)

    keys = []                 # <tree>:<leaf> to ignore, in discovery order
    n_pairs = 0               # common leaves examined
    for f1, f2, token in pairs:
        missing = [p for p in (f1, f2) if not os.path.exists(p)]
        if missing:
            print("  skip {} (missing {})".format(
                token, ", ".join(os.path.basename(p) for p in missing)),
                file=sys.stderr)
            continue

        h1s, h2s = read_hists(f1), read_hists(f2)
        common = sorted(n for n in h1s if n in h2s)
        for name in common:
            leaf = name[2:] if name.startswith("h_") else name
            if already_ignored(ignore, token, leaf):
                continue
            if has_override(overrides, token, leaf):
                continue
            n_pairs += 1
            z1, n1, m1, s1 = all_zero(h1s[name], args.zero_tol,
                                      args.include_constant)
            z2, n2, m2, s2 = all_zero(h2s[name], args.zero_tol,
                                      args.include_constant)
            if not (z1 or z2):
                continue
            which = (label1 if z1 and not z2 else
                     label2 if z2 and not z1 else "both")
            keys.append("{}:{}".format(token, leaf))
            print("  {:<40s} all-zero in {:<6s}  "
                  "[{} n={:g} mean={:.3g} std={:.3g} | {} n={:g} mean={:.3g} "
                  "std={:.3g}]".format(
                      "{}:{}".format(token, leaf), which,
                      label1, n1, m1, s1, label2, n2, m2, s2),
                  file=sys.stderr)

    # De-dupe while keeping order (a leaf can't repeat within a tree, but be safe).
    seen = set()
    keys = [k for k in keys if not (k in seen or seen.add(k))]

    print("\n# {} of {} common leaf/leaves are all-zero in one sample"
          " -- paste into the config \"ignore\" list:".format(
              len(keys), n_pairs), file=sys.stderr)
    # The keys themselves go to stdout so they can be piped/redirected cleanly.
    for k in keys:
        print('    "{}",'.format(k))

    if args.json_out:
        with open(args.json_out, "w") as fh:
            json.dump({"ignore": keys}, fh, indent=2)
            fh.write("\n")
        print("\nWrote {} key(s) -> {}".format(len(keys), args.json_out),
              file=sys.stderr)


if __name__ == "__main__":
    main()
