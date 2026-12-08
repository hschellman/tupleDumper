# modified using Claude Code with Opus 4.8 by H. Schellman on 2026-12-08 at 03:31 UTC
"""
overlay.py

Overlay the histograms produced by tuple_dumper.py for the two samples.

For every pair of output files

    <label1>_<tuple>.root   and   <label2>_<tuple>.root

in the input directory, draw each histogram that both contain on the same
axes (they already share binning) into multi-page PDFs, one leaf per page, so
the two samples can be compared directly.  Two PDFs are written per tuple, so
the filename alone says which is which:

    <tuple>_overlay.pdf       only the pairs the KS test can run on (both
                              samples non-empty), to keep long reports readable
    <tuple>_overlay_all.pdf   every shared pair, including the ones where one
                              sample is empty (so no KS-shape prob)

The histograms themselves always stay in the input .root files; this only
decides which PDF they appear in.  Tuples with
more than --grid-threshold histograms (default 100) are packed 4-per-page in a
2x2 landscape grid instead.  Each plot also shows, just below the legend, the
shape-based Kolmogorov-Smirnov probability ("KS-shape prob"): TH1::Kolmogorov-
Test run on copies of the two histograms scaled to unit area, i.e. a SHAPE
comparison independent of the samples' relative normalization.

Because the two samples have different total statistics, --norm rescales the
SECOND sample (label2) by integral1/integral2, i.e. to the first sample's
integral, so the SHAPES can be compared while the y-axis keeps label1's real
entry counts (label1 itself is left untouched).  The same JSON config used by
tuple_dumper.py is read (optionally) so that leaves marked "logy": true /
"logx": true are drawn with a log y- / x-axis.

Two arbitrary files (any source, not just tuple_dumper output) can instead be
compared directly with

    python overlay.py --input1 a.root --label1 old --input2 b.root --label2 new

Here --input1/--input2 point straight at the two histogram files and
label1/label2 are only the names shown in the legend; the directory/prefix
glob is bypassed and the PDFs are named <label1>_vs_<label2>_overlay[_all].pdf.
In either mode, a histogram present in both files but with incompatible binning
(different number of bins or different bin edges) is reported with an ERROR line
and skipped, so the rest of the comparison still runs.

With --ratio, a panel is added under each overlay (1/4 its height, sharing the
x-axis) showing the bin-by-bin ratio label1/label2 (i.e. input1/input2) of the
drawn curves; the ratio y-axis auto-ranges, with a dashed reference line at 1.
It applies to both the PDFs and the --macros .C files (plain TPad primitives are
used rather than ROOT's TRatioPlot so the .C files reproduce the ratio too).
It can also be turned on from the config with a top-level "ratio": true (like
"label1"/"label2"); the command line --ratio/--no-ratio overrides the config.

Usage:
    python overlay.py --indir out
    python overlay.py --indir out --label1=es --label2=cc --norm
    python overlay.py --indir out --config ranges.json -o out/pdfs
    python overlay.py --input1 a.root --label1 old --input2 b.root --label2 new
    python overlay.py --input1 a.root --input2 b.root --macros   # + .C per hist
    python overlay.py --input1 a.root --input2 b.root --ratio     # + ratio panel

With --macros, one editable ROOT .C macro per histogram is also written to
<outdir>/macros/ (<token>_<leaf>.C); each recreates that single overlay and can
be replayed with `root -l <file>.C` or hand-edited.

Run inside the `cltest` conda environment (PyROOT / ROOT 6.40).
"""

import argparse
import glob
import os
import sys

import ROOT

# Reuse the config helpers from tuple_dumper so override keys behave the same.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tuple_dumper import (load_config, run_output_base,   # noqa: E402
                          VALID_CONFIG_KEYS)
import runconfig as rc   # noqa: E402  (local, ROOT-free settings resolver)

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
    """
    {hist_name: TH1} for every 1-D histogram in a file (detached from the
    file).

    A key is only read if its class is (a) a TH1 subclass and (b) actually has
    a loaded dictionary.  Both tests matter for files written by other programs
    (the --input1/--input2 mode): e.g. MINERvA PlotUtils MnvH1D/MnvH2D objects
    are TH1 subclasses, but with no dictionary loaded TKey::ReadObj() on them
    SEGFAULTS rather than failing cleanly.  Such keys are reported once per
    class and skipped; pass --load <lib> (e.g. the PlotUtils library) to supply
    the dictionary and have them read as ordinary histograms.  TH2/TH3 are left
    out -- this is a 1-D overlay.
    """
    f = ROOT.TFile.Open(path)
    if not f or f.IsZombie():
        sys.exit("ERROR: could not open {}".format(path))
    out = {}
    nodict = {}
    for key in f.GetListOfKeys():
        cls = ROOT.TClass.GetClass(key.GetClassName())
        if not cls or not cls.InheritsFrom("TH1"):
            continue                      # not a histogram at all
        if cls.InheritsFrom("TH2") or cls.InheritsFrom("TH3"):
            continue                      # 2-D/3-D: not overlaid here
        if not cls.IsLoaded():
            # No dictionary -> ReadObj() would segfault; skip and remember.
            nodict[key.GetClassName()] = nodict.get(key.GetClassName(), 0) + 1
            continue
        obj = key.ReadObj()
        if isinstance(obj, ROOT.TH1):
            obj.SetDirectory(0)          # keep it after the file closes
            out[obj.GetName()] = obj
    f.Close()
    for cname, n in sorted(nodict.items()):
        print("  WARNING: {}: {} {} object(s) have no loaded dictionary -- "
              "skipped. Pass --load for the library that defines {} to include "
              "them.".format(os.path.basename(path), n, cname, cname))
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


def pair_has_ks(h1, h2):
    """
    True if a Kolmogorov-Smirnov test can be run on this pair, i.e. BOTH
    histograms have a positive integral.  When --keepEmpty is not set, pairs
    that fail this test (typically only one of the two samples has any entries)
    are skipped rather than plotted, to keep long reports readable.
    """
    return h1.Integral() > 0 and h2.Integral() > 0


def compatible_binning(h1, h2):
    """
    True if the two histograms share binning and so can be overlaid and
    KS-tested: same number of x-bins and the same bin edges.  Both an overlaid
    "HIST SAME" draw and TH1::KolmogorovTest assume identical binning; two
    same-named histograms read from arbitrary files (the --input1/--input2
    mode) are not guaranteed to match, so callers skip any pair that fails.
    """
    n = h1.GetNbinsX()
    if n != h2.GetNbinsX():
        return False
    ax1, ax2 = h1.GetXaxis(), h2.GetXaxis()
    # Compare every bin boundary (bin 1..n low edges plus the last up edge);
    # this handles uniform and variable binning alike.
    for b in range(1, n + 2):
        e1, e2 = ax1.GetBinLowEdge(b), ax2.GetBinLowEdge(b)
        tol = 1e-6 * max(abs(e1), abs(e2), 1.0)
        if abs(e1 - e2) > tol:
            return False
    return True


def draw_pair(h1, h2, label1, label2, logy, norm, logx=False, ratio=False):
    """
    Draw two histograms overlaid on the CURRENT pad (ROOT.gPad), so this works
    both for a full-page canvas and for one pad of a 2x2 grid.

    With ratio=True a panel is added UNDER the overlay, sharing its x-axis,
    showing the bin-by-bin ratio label1/label2 (i.e. input1/input2) of the
    curves as drawn.  The ratio panel is 1/4 the height of the main plot and its
    y-axis auto-ranges to the ratio values, with a dashed reference line at 1.
    When --norm is in effect the ratio uses the displayed (scaled) curves, so it
    sits around 1.  Plain TPad/TH1/TLine primitives are used (rather than ROOT's
    TRatioPlot) so the same drawing also serialises into the --macros .C files.
    """
    outer = ROOT.gPad

    # Optional ratio layout: split the current pad into a tall main pad (top
    # 4/5) and a short ratio pad (bottom 1/5, so the ratio is 1/4 the height of
    # the main plot), sharing the x-axis.
    p_main = p_ratio = None
    if ratio:
        draw_pair._seq += 1
        base = "{}_{}".format(outer.GetName(), draw_pair._seq)
        p_main = ROOT.TPad(base + "_main", "", 0.0, 0.2, 1.0, 1.0)
        p_ratio = ROOT.TPad(base + "_rat", "", 0.0, 0.0, 1.0, 0.2)
        p_main.SetBottomMargin(0.0)        # butt the two pads together (no gap)
        p_ratio.SetTopMargin(0.0)
        p_ratio.SetBottomMargin(0.32)      # room for the x title/labels
        for p in (p_main, p_ratio):
            p.SetLeftMargin(outer.GetLeftMargin() or 0.1)
            p.SetRightMargin(outer.GetRightMargin() or 0.1)
            p.SetTicks(1, 1)
        outer.cd()
        p_main.Draw()
        p_ratio.Draw()
        p_main.cd()

    pad = ROOT.gPad     # the pad the overlay itself is drawn on (main pad)
    # Shape-based Kolmogorov-Smirnov probability: compare the two (shared-
    # binning) histograms after scaling each to unit area, so the test is about
    # SHAPE only. (ROOT's KS p-value is already normalization-independent; the
    # explicit unit-area scaling makes the "shape" intent clear and is labelled
    # as such on the plot.) Computed on throwaway copies detached from any
    # directory, before the display clone/--norm scaling below.
    ks = None
    if pair_has_ks(h1, h2):
        k1 = h1.Clone(h1.GetName() + "_ksn1"); k1.SetDirectory(0)
        k2 = h2.Clone(h2.GetName() + "_ksn2"); k2.SetDirectory(0)
        k1.Scale(1.0 / k1.Integral())
        k2.Scale(1.0 / k2.Integral())
        ks = k1.KolmogorovTest(k2)

    h1 = h1.Clone(h1.GetName() + "_1")
    h2 = h2.Clone(h2.GetName() + "_2")
    n1, n2 = h1.GetEntries(), h2.GetEntries()
    xtitle = h1.GetXaxis().GetTitle()     # moved to the ratio pad when ratio=True

    if norm:
        # Leave label1 at its own (real) counts and scale label2 to the same
        # integral. The two shapes still compare directly, but the y-axis
        # stays in label1's actual entries rather than unit-area fractions.
        i1, i2 = h1.Integral(), h2.Integral()
        if i1 > 0 and i2 > 0:
            h2.Scale(i1 / i2)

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
    # x_lo/x_hi capture the drawn range so the ratio pad below can match it.
    ax = h1.GetXaxis()
    x_lo, x_hi = ax.GetXmin(), ax.GetXmax()
    x_restricted = False
    if logx:
        if x_lo <= 0:
            first_pos = None
            for b in range(1, ax.GetNbins() + 1):
                edge = ax.GetBinLowEdge(b)
                if edge > 0:
                    first_pos = edge
                    break
            if first_pos is not None and first_pos < x_hi:
                ax.SetRangeUser(first_pos, x_hi)
                x_lo = first_pos
                x_restricted = True
        pad.SetLogx(True)
    else:
        pad.SetLogx(False)

    # With a ratio pad below, the main plot's x labels/title are hidden (the
    # ratio pad carries them) so the two panels read as one shared axis.
    if ratio:
        ax.SetLabelSize(0.0)
        ax.SetTitleSize(0.0)

    h1.Draw("HIST")
    h2.Draw("HIST SAME")

    leg = ROOT.TLegend(0.68, 0.78, 0.90, 0.90)
    leg.SetBorderSize(0)
    leg.SetFillStyle(0)
    leg.AddEntry(h1, "{} ({:g})".format(label1, n1), "l")
    leg.AddEntry(h2, "{} ({:g})".format(label2, n2), "l")
    leg.Draw()

    # Shape-based Kolmogorov-Smirnov probability, just below the legend.
    ks_text = None
    if ks is not None:
        ks_text = ROOT.TLatex()
        ks_text.SetNDC(True)
        ks_text.SetTextSize(0.033)
        ks_text.SetTextAlign(13)          # left / top, anchored under the key
        ks_text.DrawLatex(0.68, 0.76, "KS-shape prob = {:.3g}".format(ks))

    pad.Update()

    # --- ratio panel (label1/label2) under the main plot ------------------
    ratio_keep = ()
    if ratio:
        p_ratio.cd()
        if logx:
            p_ratio.SetLogx(True)
        rh = h1.Clone(h1.GetName() + "_ratio")
        rh.SetDirectory(0)
        rh.Divide(h2)                     # bin-by-bin h1/h2 of the drawn curves
        rh.SetTitle("")
        rh.SetStats(0)
        rh.SetLineColor(ROOT.kBlack)
        rh.SetLineWidth(1)                # thin error bars (the clone inherited 2)
        rh.SetMarkerColor(ROOT.kBlack)
        rh.SetMarkerStyle(20)
        rh.SetMarkerSize(0.7)

        # Auto-range the y-axis to the defined ratio bins (both inputs non-zero
        # there, so the ratio is meaningful), with a small margin.
        ys = [rh.GetBinContent(b) for b in range(1, rh.GetNbinsX() + 1)
              if h1.GetBinContent(b) != 0 and h2.GetBinContent(b) != 0]
        if ys:
            lo, hi = min(ys), max(ys)
            if hi <= lo:
                lo, hi = lo - 0.5, hi + 0.5
            span = hi - lo
            # Asymmetric margin: extra headroom on top so the ratio's highest
            # y-label clears the seam with the main pad (they now butt together).
            rh.SetMinimum(lo - 0.12 * span)
            rh.SetMaximum(hi + 0.30 * span)
        else:
            rh.SetMinimum(0.0)
            rh.SetMaximum(2.0)

        # Enlarge axis text: the ratio pad is ~1/4 the height, so sizes (pad-
        # relative) are scaled up to read the same as the main plot's.
        rax, ray = rh.GetXaxis(), rh.GetYaxis()
        rax.SetTitle(xtitle)
        rax.SetTitleSize(0.16)
        rax.SetLabelSize(0.12)
        rax.SetTitleOffset(0.95)
        ray.SetTitle("{}/{}".format(label1, label2))
        ray.SetTitleSize(0.14)
        ray.SetLabelSize(0.11)
        ray.SetTitleOffset(0.33)
        ray.SetNdivisions(505)
        if x_restricted:
            rax.SetRangeUser(x_lo, x_hi)

        rh.Draw("EP")
        line = ROOT.TLine(x_lo, 1.0, x_hi, 1.0)   # reference at ratio = 1
        line.SetLineStyle(2)
        line.SetLineColor(ROOT.kGray + 2)
        line.Draw()
        p_ratio.Update()
        ratio_keep = (p_main, p_ratio, rh, line)
        outer.cd()

    # keep references alive until the page is printed
    return (h1, h2, leg, ks_text) + ratio_keep


draw_pair._seq = 0


def leaf_logscale(name, token, overrides, h1s, h2s, args):
    """
    (logy, logx) for one histogram, honoring the per-leaf config overrides and
    --autoscaleY -- exactly the choice render_pdf makes, factored out so the
    .C macros drawn by --macros match the PDF.
    """
    leaf = name[2:] if name.startswith("h_") else name
    ov = override_for(overrides, token, leaf)
    logy = bool(ov.get("logy", False))
    logx = bool(ov.get("logx", False))
    if args.autoscaleY and not logy:
        logy = autoscale_logy(h1s[name], h2s[name])
    return logy, logx


def _safe_name(s):
    """Reduce a histogram/leaf name to filesystem- and C-identifier-safe chars."""
    return "".join(c if (c.isalnum() or c in "_-") else "_" for c in s)


def write_macros(names, outdir, token, h1s, h2s, overrides, label1, label2, args):
    """
    Write one ROOT .C macro per histogram in `names` into <outdir>/macros/,
    named <token>_<leaf>.C.  Each macro is a standalone single-pad canvas that
    recreates that one overlay (same log scaling and --norm as the PDF), so it
    can be replayed or hand-edited in ROOT and read as plain text.  Returns the
    number of macros written.
    """
    if not names:
        return 0
    mdir = os.path.join(outdir, "macros")
    if not os.path.isdir(mdir):
        os.makedirs(mdir)
    n = 0
    for name in names:
        leaf = name[2:] if name.startswith("h_") else name
        logy, logx = leaf_logscale(name, token, overrides, h1s, h2s, args)
        cname = "c_" + _safe_name("{}_{}".format(token, leaf))
        canvas = ROOT.TCanvas(cname, token, 900, 650)
        keep = draw_pair(h1s[name], h2s[name], label1, label2, logy,  # noqa: F841
                         args.norm, logx, args.ratio)
        canvas.Update()
        cpath = os.path.join(mdir, "{}_{}.C".format(
            _safe_name(token), _safe_name(leaf)))
        canvas.SaveAs(cpath)
        canvas.Close()
        n += 1
    print("  wrote {} .C macro(s) to {}".format(n, mdir))
    return n


def render_pdf(names, pdf, token, h1s, h2s, overrides, label1, label2, args):
    """
    Draw the shared histograms `names` into the multipage PDF `pdf`, one leaf
    per page (or 4-per-page in a 2x2 landscape grid when there are more than
    --grid-threshold of them).  Prints a one-line summary and returns the
    number of pages written; returns 0 (and writes nothing) if `names` is
    empty.
    """
    if not names:
        return 0

    # Many histograms -> pack 4 per landscape page (2x2); otherwise one per
    # page.
    grid = len(names) > args.grid_threshold
    cname = "c_" + os.path.splitext(os.path.basename(pdf))[0]
    if grid:
        canvas = ROOT.TCanvas(cname, token, 1200, 850)   # landscape
        per_page = 4
        canvas.Divide(2, 2)
    else:
        canvas = ROOT.TCanvas(cname, token, 900, 650)
        per_page = 1

    canvas.Print(pdf + "[")          # open multipage PDF
    keep = []                        # hold object refs until page printed
    slot = 0
    for name in names:
        logy, logx = leaf_logscale(name, token, overrides, h1s, h2s, args)
        slot += 1
        canvas.cd(slot if grid else 0)
        keep.append(draw_pair(h1s[name], h2s[name],
                              label1, label2, logy,
                              args.norm, logx, args.ratio))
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

    pages = -(-len(names) // per_page)   # ceil
    print("  wrote {}  ({} hists, {} page{}{})".format(
        pdf, len(names), pages, "" if pages == 1 else "s",
        ", 2x2 landscape" if grid else ""))
    return pages


def process_pair(token, h1s, h2s, outdir, overrides, label1, label2, args):
    """
    Write the overlay PDFs for one matched pair of files (histograms already
    read into h1s/h2s) named `token` into `outdir`.  Returns the number of PDFs
    written.

    Histograms present in both files but with incompatible binning are reported
    with an ERROR line and skipped; the rest of the pair is still drawn.
    """
    common = sorted(n for n in h1s if n in h2s)
    if not common:
        print("  skip {} (no shared histograms)".format(token))
        return 0

    # Overlay + KS need identical binning.  Same-named histograms from
    # arbitrary files (--input1/--input2) may disagree, so report and drop any
    # mismatched pair but keep going with the compatible ones.
    drawable = []
    for n in common:
        if compatible_binning(h1s[n], h2s[n]):
            drawable.append(n)
        else:
            a1, a2 = h1s[n].GetXaxis(), h2s[n].GetXaxis()
            print("  ERROR: {}: incompatible binning, skipped "
                  "({}: {} bins [{:g}, {:g}]  vs  {}: {} bins [{:g}, {:g}])"
                  .format(n,
                          label1, h1s[n].GetNbinsX(), a1.GetXmin(), a1.GetXmax(),
                          label2, h2s[n].GetNbinsX(), a2.GetXmin(), a2.GetXmax()))
    if not drawable:
        print("  skip {} (no compatible shared histograms)".format(token))
        return 0

    # Two PDFs per tuple, so the filename says which is which (see module docstring):
    #   <token>_overlay.pdf      -- only pairs the KS test can run on;
    #   <token>_overlay_all.pdf  -- every compatible shared pair.
    ks_names = [n for n in drawable if pair_has_ks(h1s[n], h2s[n])]
    n_skipped = len(drawable) - len(ks_names)

    n_pdf = 0
    pdf = os.path.join(outdir, "{}_overlay.pdf".format(token))
    if render_pdf(ks_names, pdf, token, h1s, h2s,
                  overrides, label1, label2, args):
        n_pdf += 1
    else:
        print("  {}: no KS-testable pairs; {}_overlay.pdf not written"
              .format(token, token))
    if n_skipped:
        print("    ({} of {} hist(s) have one empty sample -> in "
              "{}_overlay_all.pdf only)".format(
                  n_skipped, len(drawable), token))

    pdf_all = os.path.join(outdir, "{}_overlay_all.pdf".format(token))
    if render_pdf(drawable, pdf_all, token, h1s, h2s,
                  overrides, label1, label2, args):
        n_pdf += 1

    # One editable .C macro per compatible shared histogram (same set as the
    # _all PDF), independent of the PDF's page packing.
    if args.macros:
        write_macros(drawable, outdir, token, h1s, h2s,
                     overrides, label1, label2, args)
    return n_pdf


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Overlay tuple_dumper.py histograms for two samples into "
                    "per-tuple PDFs.")
    parser.add_argument("--indir", default=".",
                        help="directory with the *_<tuple>.root files")
    parser.add_argument("--input1", default=None,
                        help="compare two arbitrary histogram files directly: "
                             "path to the first file (needs --input2). Bypasses "
                             "--indir and the <label>_<tuple>.root glob; "
                             "label1/label2 are then only legend labels.")
    parser.add_argument("--input2", default=None,
                        help="path to the second file for the --input1 direct "
                             "comparison mode.")
    parser.add_argument("--load", action="append", default=[], metavar="LIB",
                        help="ROOT library to gSystem.Load before reading "
                             "(repeatable). Needed for files holding classes "
                             "with no built-in dictionary, e.g. MINERvA "
                             "PlotUtils MnvH1D: --load libMAT. Without it such "
                             "objects are reported and skipped.")
    parser.add_argument("--label1", default=None,
                        help="prefix of the first sample's files "
                             "(required: this flag or config 'label1')")
    parser.add_argument("--label2", default=None,
                        help="prefix of the second sample's files "
                             "(required: this flag or config 'label2')")
    parser.add_argument("-o", "--outdir",
                        help="directory for the PDFs (default: --indir)")
    parser.add_argument("-c", "--config",
                        help="JSON config (only 'logy'/'logx' per leaf are "
                             "used here)")
    parser.add_argument("--norm", action="store_true",
                        help="scale label2 to label1's integral (compare "
                             "shapes despite different statistics, while the "
                             "y-axis keeps label1's real entry counts)")
    parser.add_argument("--grid-threshold", dest="grid_threshold", type=int,
                        default=100,
                        help="if a tuple has more than this many histograms, "
                             "pack them 4-per-page (2x2 landscape) instead of "
                             "one per page (default: 100)")
    parser.add_argument("--macros", action="store_true",
                        help="also write one ROOT .C macro per histogram into "
                             "<outdir>/macros/ (<token>_<leaf>.C). Each is a "
                             "standalone canvas that recreates that overlay, "
                             "for replaying or hand-editing in ROOT.")
    parser.add_argument("--autoscaleY", dest="autoscaleY", action="store_true",
                        help="auto log-Y when one bin is > 5x every other bin "
                             "(per plot; also honors 'logy' from the config)")
    parser.add_argument("--ratio", action=argparse.BooleanOptionalAction,
                        default=None,
                        help="add a panel under each overlay (1/4 its height, "
                             "shared x-axis) showing the bin-by-bin ratio "
                             "label1/label2 (input1/input2); the ratio y-axis "
                             "auto-ranges, with a dashed reference line at 1. "
                             "Applies to both the PDFs and the --macros .C "
                             "files. Default comes from the config key \"ratio\" "
                             "(true/false); --ratio/--no-ratio overrides it.")
    parser.add_argument("--run-stamp", dest="run_stamp", default=None,
                        help="read the histograms from <outdir>/RUN_STAMP/root "
                             "and write the PDFs to <outdir>/RUN_STAMP/pdf, "
                             "where <outdir> comes from the config (same run "
                             "dir tuple_dumper.py --run-stamp wrote). Used by "
                             "scripts/runtest.sh; overrides --indir/-o.")
    args = parser.parse_args(argv)

    # Load any extra dictionaries (e.g. PlotUtils) before touching the files.
    for lib in args.load:
        if ROOT.gSystem.Load(lib) < 0:
            sys.exit("ERROR: could not load library: {}".format(lib))

    cfg = load_config(args.config)
    # Same unknown-key guard as tuple_dumper.py, reusing its VALID_CONFIG_KEYS
    # so both tools agree on what is valid in the shared config files.
    try:
        rc.check_keys(cfg, VALID_CONFIG_KEYS)
    except rc.ConfigKeyError as exc:
        sys.exit("ERROR: {} in {}".format(exc, args.config))
    overrides = cfg["overrides"]
    # Resolve the settings that may come from the command line or the config
    # (via runconfig): each label is the flag, else the config key -- both are
    # required, with no built-in default. The ratio panel is --ratio/--no-ratio,
    # else the config "ratio" key, else off; it is written back onto args so
    # process_pair sees it.
    settings = rc.resolve(args, cfg, [
        rc.Setting("label1", [rc.Cli("label1", present=rc.truthy),
                              rc.Config("label1", present=rc.truthy)]),
        rc.Setting("label2", [rc.Cli("label2", present=rc.truthy),
                              rc.Config("label2", present=rc.truthy)]),
        rc.Setting("ratio", [rc.Cli("ratio"), rc.Config("ratio")],
                   default=False, cast=bool),
    ])
    label1 = settings.label1
    label2 = settings.label2
    if not label1 or not label2:
        sys.exit("ERROR: need both labels. Give 'label1'/'label2' in the "
                 "--config file, or pass --label1=... --label2=...")
    args.ratio = settings.ratio

    # Direct two-file mode: --input1/--input2 point straight at the files and
    # the directory/prefix glob is bypassed.
    if args.input1 or args.input2:
        if not (args.input1 and args.input2):
            sys.exit("ERROR: --input1 and --input2 must be given together")
        if args.run_stamp:
            sys.exit("ERROR: --input1/--input2 cannot be combined with "
                     "--run-stamp")
        for p in (args.input1, args.input2):
            if not os.path.isfile(p):
                sys.exit("ERROR: no such file: {}".format(p))
        outdir = args.outdir or os.path.dirname(os.path.abspath(args.input1))
        if not os.path.isdir(outdir):
            os.makedirs(outdir)
        token = "{}_vs_{}".format(label1, label2)
        h1s, h2s = read_hists(args.input1), read_hists(args.input2)
        n_pdf = process_pair(token, h1s, h2s, outdir,
                             overrides, label1, label2, args)
        print("\nDone: {} PDF(s) written to {}.".format(
            n_pdf, os.path.abspath(outdir)))
        return

    # With --run-stamp, read/write the self-contained run dir that
    # tuple_dumper.py --run-stamp created; otherwise use --indir / -o directly.
    if args.run_stamp:
        base = run_output_base(cfg, args.config)
        indir = os.path.join(base, args.run_stamp, "root")
        outdir = os.path.join(base, args.run_stamp, "pdf")
    else:
        indir = args.indir
        outdir = args.outdir or args.indir
    if not os.path.isdir(outdir):
        os.makedirs(outdir)

    pattern = os.path.join(indir, "{}_*.root".format(label1))
    files1 = sorted(glob.glob(pattern))
    if not files1:
        sys.exit("No files matching {}".format(pattern))

    prefix1 = label1 + "_"
    n_pdf = 0
    for f1 in files1:
        token = os.path.basename(f1)[len(prefix1):-len(".root")]
        f2 = os.path.join(indir, "{}_{}.root".format(label2, token))
        if not os.path.exists(f2):
            print("  skip {} (no matching {} file)".format(token, label2))
            continue

        h1s, h2s = read_hists(f1), read_hists(f2)
        n_pdf += process_pair(token, h1s, h2s, outdir,
                              overrides, label1, label2, args)

    print("\nDone: {} PDF(s) written to {}.".format(
        n_pdf, os.path.abspath(outdir)))


if __name__ == "__main__":
    main()
