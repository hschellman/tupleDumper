# modified using Claude Code with Opus 4.8 by H. Schellman on 2026-11-26 at 18:40 UTC
"""
overlay.py

Overlay the histograms produced by tuple_dumper.py for the two samples.

For every pair of output files

    <label1>_<tuple>.root   and   <label2>_<tuple>.root

in the input directory, draw each histogram that both contain on the same
axes (they already share binning) into a multi-page PDF

    <tuple>_overlay.pdf

one leaf per page, so the two samples can be compared directly.  Tuples with
more than --grid-threshold histograms (default 100) are packed 4-per-page in a
2x2 landscape grid instead.

Because the two samples have different total statistics, --norm scales each
histogram to unit area so the SHAPES can be compared.  The same JSON config
used by tuple_dumper.py is read (optionally) so that leaves marked
"logy": true / "logx": true are drawn with a log y- / x-axis.

Usage:
    python overlay.py --indir out
    python overlay.py --indir out --label1=es --label2=cc --norm
    python overlay.py --indir out --config ranges.json -o out/pdfs

Run inside the `cltest` conda environment (PyROOT / ROOT 6.40).
"""

import argparse
import glob
import os
import sys

import ROOT

# Reuse the config helpers from tuple_dumper so override keys behave the same.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tuple_dumper import load_config   # noqa: E402

ROOT.gROOT.SetBatch(True)
ROOT.gErrorIgnoreLevel = ROOT.kWarning
ROOT.gStyle.SetOptStat(0)


def override_for(overrides, tuple_token, leaf):
    """
    Per-tuple override lookup for overlay.  `tuple_token` is the short tree
    name taken from the filename; the config may key a leaf by its full tree
    path, its short name, or bare.  We match, most-specific first:
      1. a full-path key "<...>/<tuple_token>:<leaf>" (what binning_found.json
         emits -- so same-named leaves in different tuples stay distinct),
      2. the short "<tuple_token>:<leaf>",
      3. the bare "<leaf>".
    Returns a dict (possibly empty).
    """
    suffix = "/{}:{}".format(tuple_token, leaf)
    for key, val in overrides.items():
        if key.endswith(suffix) and isinstance(val, dict):
            return val
    for key in ("{}:{}".format(tuple_token, leaf), leaf):
        val = overrides.get(key)
        if isinstance(val, dict):
            return val
    return {}

COLOR1 = ROOT.kAzure + 2
COLOR2 = ROOT.kRed + 1


def read_hists(path):
    """{hist_name: TH1} for every TH1 in a file (detached from the file)."""
    f = ROOT.TFile.Open(path)
    if not f or f.IsZombie():
        sys.exit("ERROR: could not open {}".format(path))
    out = {}
    for key in f.GetListOfKeys():
        obj = key.ReadObj()
        if isinstance(obj, ROOT.TH1):
            obj.SetDirectory(0)          # keep it after the file closes
            out[obj.GetName()] = obj
    f.Close()
    return out


def style(h, color):
    h.SetLineColor(color)
    h.SetLineWidth(2)
    h.SetMarkerColor(color)
    h.SetStats(0)


def spike_needs_logy(h):
    """
    True if this histogram has a single dominating bin -- its tallest bin is
    more than 5x every other bin.  That is the case where a linear y-axis
    buries all the structure and a log y-axis helps.  (Empty bins are fine:
    the log drawing handles them.)
    """
    n = h.GetNbinsX()
    if n < 2:
        return False
    top = sorted((h.GetBinContent(b) for b in range(1, n + 1)), reverse=True)
    return top[0] > 0 and top[0] > 5.0 * top[1]


def autoscale_logy(h1, h2):
    """True if either histogram of the pair wants a log y-axis (spike rule)."""
    return spike_needs_logy(h1) or spike_needs_logy(h2)


def draw_pair(h1, h2, label1, label2, logy, norm, logx=False):
    """
    Draw two histograms overlaid on the CURRENT pad (ROOT.gPad), so this works
    both for a full-page canvas and for one pad of a 2x2 grid.
    """
    pad = ROOT.gPad
    h1 = h1.Clone(h1.GetName() + "_1")
    h2 = h2.Clone(h2.GetName() + "_2")
    n1, n2 = h1.GetEntries(), h2.GetEntries()

    if norm:
        if h1.Integral() > 0:
            h1.Scale(1.0 / h1.Integral())
        if h2.Integral() > 0:
            h2.Scale(1.0 / h2.Integral())
        h1.GetYaxis().SetTitle("normalized")

    style(h1, COLOR1)
    style(h2, COLOR2)

    ymax = max(h1.GetMaximum(), h2.GetMaximum())
    ymin = 0.0
    if logy:
        pad.SetLogy(True)
        # a sensible positive floor for log scale
        pos = [h.GetMinimum(0) for h in (h1, h2)]
        pos = [p for p in pos if p and p > 0]
        ymin = (min(pos) * 0.5) if pos else 1e-6
        h1.SetMaximum(ymax * 3.0)
        h1.SetMinimum(ymin)
    else:
        pad.SetLogy(False)
        h1.SetMaximum(ymax * 1.30 if ymax > 0 else 1.0)
        h1.SetMinimum(ymin)

    # Log x-axis. ROOT needs a positive axis range, so if the binning starts
    # at <= 0 we restrict the drawn range to the first positive bin edge.
    if logx:
        ax = h1.GetXaxis()
        xlo, xhi = ax.GetXmin(), ax.GetXmax()
        if xlo <= 0:
            first_pos = None
            for b in range(1, ax.GetNbins() + 1):
                edge = ax.GetBinLowEdge(b)
                if edge > 0:
                    first_pos = edge
                    break
            if first_pos is not None and first_pos < xhi:
                ax.SetRangeUser(first_pos, xhi)
        pad.SetLogx(True)
    else:
        pad.SetLogx(False)

    h1.Draw("HIST")
    h2.Draw("HIST SAME")

    leg = ROOT.TLegend(0.68, 0.78, 0.90, 0.90)
    leg.SetBorderSize(0)
    leg.SetFillStyle(0)
    leg.AddEntry(h1, "{} ({:g})".format(label1, n1), "l")
    leg.AddEntry(h2, "{} ({:g})".format(label2, n2), "l")
    leg.Draw()
    pad.Update()
    # keep references alive until the page is printed
    return (h1, h2, leg)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Overlay tuple_dumper.py histograms for two samples into "
                    "per-tuple PDFs.")
    parser.add_argument("--indir", default=".",
                        help="directory with the *_<tuple>.root files")
    parser.add_argument("--label1", default="es",
                        help="prefix of the first sample's files (default: es)")
    parser.add_argument("--label2", default="cc",
                        help="prefix of the second sample's files (default: cc)")
    parser.add_argument("-o", "--outdir",
                        help="directory for the PDFs (default: --indir)")
    parser.add_argument("--config",
                        help="JSON config (only 'logy'/'logx' per leaf are "
                             "used here)")
    parser.add_argument("--norm", action="store_true",
                        help="normalize each histogram to unit area (compare "
                             "shapes despite different statistics)")
    parser.add_argument("--grid-threshold", dest="grid_threshold", type=int,
                        default=100,
                        help="if a tuple has more than this many histograms, "
                             "pack them 4-per-page (2x2 landscape) instead of "
                             "one per page (default: 100)")
    parser.add_argument("--autoscaleY", dest="autoscaleY", action="store_true",
                        help="auto log-Y when one bin is > 5x every other bin "
                             "(per plot; also honors 'logy' from the config)")
    args = parser.parse_args(argv)

    outdir = args.outdir or args.indir
    if not os.path.isdir(outdir):
        os.makedirs(outdir)
    overrides = load_config(args.config)["overrides"]

    pattern = os.path.join(args.indir, "{}_*.root".format(args.label1))
    files1 = sorted(glob.glob(pattern))
    if not files1:
        sys.exit("No files matching {}".format(pattern))

    prefix1 = args.label1 + "_"
    n_pdf = 0
    for f1 in files1:
        token = os.path.basename(f1)[len(prefix1):-len(".root")]
        f2 = os.path.join(args.indir, "{}_{}.root".format(args.label2, token))
        if not os.path.exists(f2):
            print("  skip {} (no matching {} file)".format(token, args.label2))
            continue

        h1s, h2s = read_hists(f1), read_hists(f2)
        common = sorted(n for n in h1s if n in h2s)
        if not common:
            print("  skip {} (no shared histograms)".format(token))
            continue

        # Many histograms -> pack 4 per landscape page (2x2); otherwise one
        # per page.
        grid = len(common) > args.grid_threshold
        if grid:
            canvas = ROOT.TCanvas("c_" + token, token, 1200, 850)  # landscape
            per_page = 4
            canvas.Divide(2, 2)
        else:
            canvas = ROOT.TCanvas("c_" + token, token, 900, 650)
            per_page = 1

        pdf = os.path.join(outdir, "{}_overlay.pdf".format(token))
        canvas.Print(pdf + "[")          # open multipage PDF
        keep = []                        # hold object refs until page printed
        slot = 0
        for name in common:
            leaf = name[2:] if name.startswith("h_") else name
            ov = override_for(overrides, token, leaf)
            logy = bool(ov.get("logy", False))
            logx = bool(ov.get("logx", False))
            if args.autoscaleY and not logy:
                logy = autoscale_logy(h1s[name], h2s[name])
            slot += 1
            canvas.cd(slot if grid else 0)
            keep.append(draw_pair(h1s[name], h2s[name],
                                  args.label1, args.label2, logy,
                                  args.norm, logx))
            if slot == per_page:
                canvas.Print(pdf)        # finished page
                if grid:
                    canvas.Clear()
                    canvas.Divide(2, 2)
                keep = []
                slot = 0
        if slot > 0:                     # flush a partial final page
            canvas.Print(pdf)
        canvas.Print(pdf + "]")          # close multipage PDF
        n_pdf += 1
        pages = -(-len(common) // per_page)   # ceil
        print("  wrote {}  ({} hists, {} page{}{})".format(
            pdf, len(common), pages, "" if pages == 1 else "s",
            ", 2x2 landscape" if grid else ""))

    print("\nDone: {} PDF(s) written to {}.".format(
        n_pdf, os.path.abspath(outdir)))


if __name__ == "__main__":
    main()
