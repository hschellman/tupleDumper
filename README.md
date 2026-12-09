<!-- modified using Claude Code with Opus 4.8 by H. Schellman on 2026-12-08 at 03:31 UTC -->
# tupleDumper

Histogram every scalar float/integer leaf of every tree ("tuple") in two
inputs, with **shared binning** so the two samples can be overlaid, then draw
the overlays to PDF.

Each input is either a single `.root` file or a `.txt` file listing many
`.root` files, one per line, which are **chained** together (RDataFrame reads
the list as one dataset, the modern equivalent of a `TChain`).

Built for the DUNE low-energy (SNB) tpstream samples, where you typically
compare an **ES** (elastic-scattering) file against a **CC** (charged-current)
file, but works for any such pair (e.g. a MINERvA MC list vs a Data list).
Trees nested inside `TDirectory`s are found automatically, and leaves that
exist in only one input are simply histogrammed there and skipped in the
overlay.

## Contents

| Path | What it does |
|------|--------------|
| `setup.sh` | Activates the `cltest` conda env and exports `THENEWESFILE` / `THENEWCCFILE`. **Edit the dir paths first.** `source` it **once per session**. |
| `python/tuple_dumper.py` | Reads the two inputs, writes one `<label>_<tree>.root` per input per tree, each holding one histogram per scalar numeric leaf. |
| `python/overlay.py` | Pairs the `es_*`/`cc_*` outputs and writes, per tree, `<tree>_overlay.pdf` (KS-testable pairs only) and `<tree>_overlay_all.pdf` (every shared pair), the two samples overlaid. |
| `python/find_empty.py` | Scans the same output pairs and prints the `<tree>:<leaf>` keys of leaves that are **all-zero in one sample** (empty, or every entry at 0), ready to paste into a config `ignore` list so the next run skips them. Read-only. |
| `config/dune_escc.json`, `config/dune_ccbkg.json`, `config/minerva.json` | Per-leaf range/bin overrides + `ignore` lists for the samples (e.g. to clip `-99999` sentinels); DUNE configs also set a default output directory. |
| `scripts/run_escc_test.sh` | Dumps **and** draws the DUNE ES vs CC files into a fresh timestamped run dir `test/escc/<UTC>/{root,pdf,config}`. |
| `scripts/run_minerva_tests.sh` | Same for the MINERvA list files → `test/minerva/<UTC>/{root,pdf,config}`. |
| `scripts/draw_escc.sh`, `scripts/draw_minerva.sh` | **Re-draw only**: rebuild the overlay PDFs from an already-dumped run dir, without repeating the (slow) dump. Default to the newest run; `draw_escc.sh <run>` picks one. |
| `test/*.txt` | Example input list files (MINERvA MC and Data) used by `run_minerva_tests.sh`. |

## Requirements

ROOT 6.40 with PyROOT, provided by the `cltest` conda environment. `setup.sh`
activates it for you; `source` it **once per session**.

## Quick test

With the environment active, run one of the bundled end-to-end tests:

```bash
source setup.sh                 # once per session

# DUNE ES vs CC (single files via $THENEWESFILE / $THENEWCCFILE, + config):
scripts/run_escc_test.sh        # or: scripts/run_escc_test.sh 0   (all entries)
#   -> test/escc/<UTC>/{root,pdf,config}/   (a fresh timestamped run dir)

# MINERvA MC vs Data (chained .txt list files in test/):
scripts/run_minerva_tests.sh    # or: scripts/run_minerva_tests.sh 50000  (limit)
#   -> test/minerva/<UTC>/{root,pdf,config}/

# Re-draw the overlays of the newest run (or a named one) WITHOUT re-dumping:
scripts/draw_escc.sh                       # newest test/escc/<UTC> run
scripts/draw_escc.sh test/escc/<UTC>       # a specific run
scripts/draw_escc.sh test/escc/<UTC> config/my_ranges.json   # + a config
```

Both scripts run with `--omit_sz --autoscale` (and the ES/CC one applies the
`floor: -9999` from its config), and the overlays use `--autoscaleY`. Each
takes an optional entry-limit argument and refuses to run if
`setup.sh` has not been sourced this session.

## Calling sequence

```bash
# 0. One-time: edit setup.sh so THENEWESDIR / THENEWCCDIR point at your files,
#    then load the environment + file paths into your shell.
source setup.sh

# 1. First pass: dump with the starter config (automatic ranges for anything
#    not named there). Every run also writes out/binning_found_<UTC>.json -- a
#    timestamped, config-format record of the exact binning it used.
python python/tuple_dumper.py \
       --input1=$THENEWESFILE --input2=$THENEWCCFILE \
       --label1=es --label2=cc --limit=50000 \
       --config config/dune_escc.json -o out

# 2. Make the overlay PDFs (normalized, so shapes compare despite
#    different statistics).
python python/overlay.py --indir out --label1=es --label2=cc --norm -o out/pdfs

# 3. Find sentinel-polluted ranges in the newest emitted config, and which leaves:
latest=$(ls -t out/binning_found_*.json | head -1)
grep -B2 -E '"min": -9{3,}' "$latest"
#    Copy it and edit those "min"/"max" values (and add any leaves to "ignore",
#    or "logy"/"logx": true for wide-range leaves):
cp "$latest" config/ranges.json
#    ... edit config/ranges.json ...

# 4. Re-run BOTH steps with the edited config so ranges are fixed and shared:
python python/tuple_dumper.py \
       --input1=$THENEWESFILE --input2=$THENEWCCFILE \
       --label1=es --label2=cc --limit=50000 \
       --config config/ranges.json -o out
python python/overlay.py --indir out --label1=es --label2=cc --norm \
       --config config/ranges.json -o out/pdfs

# 5. When happy, drop --limit for the full-statistics run. The same
#    config/ranges.json can also be reused on a THIRD input file later.
#    (Reads the 120-180M-entry TP trees fully twice; minutes-scale,
#     multithreaded.)
python python/tuple_dumper.py \
       --input1=$THENEWESFILE --input2=$THENEWCCFILE \
       --label1=es --label2=cc \
       --config config/ranges.json -o out
python python/overlay.py --indir out --label1=es --label2=cc --norm \
       --config config/ranges.json -o out/pdfs
```

## `tuple_dumper.py` options

| Option | Meaning |
|--------|---------|
| `--input1`, `--input2` | The two inputs. Each is either a `.root` file or a `.txt` file listing one `.root` file per line (chained). Default to `$THENEWESFILE` / `$THENEWCCFILE`. |
| `--label1`, `--label2` | Output filename prefixes (default: a shortened form of each filename). Use short tags like `es` / `cc`. |
| `--limit N` | Read at most `N` entries per tuple (0 = all). A limit disables multithreading. Handy for quick looks at the huge TP trees. |
| `-o`, `--outdir` | Output directory (overrides the config's `outdir`; otherwise uses that value or `$PWD`). |
| `-n`, `--nbins` | Bins for floating-point leaves (default: 100). |
| `--config FILE` | JSON per-leaf range/bin overrides + `ignore`/`floor` (see `config/dune_escc.json`, `config/minerva.json`). |
| `--save-ranges FILE` | Where to write the binning actually used (default: `<outdir>/binning_found.json`). A UTC timestamp is inserted before `.json`. `none` disables it. |
| `--floor X` | Require each leaf value be **strictly > X** before ranging/filling, so low sentinels like `-9999` are dropped. The cut is **per leaf** — an out-of-range value drops the entry from that leaf's histogram only, not the others'. Overrides a `floor` in `--config`. |
| `--ceiling X` | Require each leaf value be **strictly < X** (same per-leaf rule as `--floor`), so blow-up/garbage values are dropped before they stretch the axis (and its 2% padding) into huge edges. **Default `1e12`**; e.g. `--ceiling 1e6` for MINERvA. Overrides a `ceiling` in `--config`; set very large to disable. |

Auto-ranged axes get 2% padding on each side, **except** that a non-negative data minimum is never padded below zero — the axis just starts at `0` (genuinely negative data is still padded normally).
| `--autoscaleX M` | Trim each leaf's **value (x) axis** toward **mean ± N·stddev** (N from `--autoscaleN`, default 5; computed over both files, clamped to the data range) on side `M` = `off` \| `left` \| `right` \| `both`. **Default `left`** — trims the **low** end only (keeps the high end), so low tails/sentinels don't dominate while peaks stay visible. `right` trims only the high end, `both` trims both, `off` uses the full data range (no trimming). Leaves with an explicit `min`/`max` in `--config` are always left as configured. Also a config key (`"autoscaleX"`); the flag overrides it. To stop the default left-side trim, pass `--autoscaleX off` (or `-a off` to `runtest.sh`). |
| `--omit_sz` | Skip leaves whose name ends in `_sz` (array-size counters). |
| `--omit_arrays` | Skip numeric **array** (`RVec`/`vector`) leaves. By **default** each array leaf (e.g. `MasterAnaDev_BlobNClusters`, `EnergyPointsE`) is histogrammed by flattening **all its elements** across entries into one 1-D histogram, with the per-leaf `--floor`/`--ceiling` window applied element by element. This is independent of `--omit_sz` (the `_sz` counters are separate scalar leaves). A config `"omit_arrays": true`/`false` **overrides** this flag. |

Output files are named `<label>_<treename>.root` (the directory path of a
nested tree is stripped to just its short name). Shared binning is computed
from the **combined** min/max of each leaf across *both* files, so the same
leaf has identical axes in the two outputs.

Every run also writes **`binning_found_<UTC>.json`** (in the output dir): a
timestamped, config-format record of the exact binning used, keyed by
`tree/path:leaf`, with a `created` field. The timestamp means successive runs
keep distinct versions (`ls -t …/binning_found_*.json` for the newest). Grep
it for sentinel-polluted ranges (`grep -B2 '"min": -9999' …`), edit the
offending `min`/`max`, and feed it back with `--config` — on the same files
or a third one — to apply those ranges verbatim.

## `overlay.py` options

| Option | Meaning |
|--------|---------|
| `--indir` | Directory holding the `*_<tree>.root` files (default: `.`). |
| `--label1`, `--label2` | Prefixes to pair (default: `es` / `cc`). |
| `-o`, `--outdir` | Where to write the PDFs (default: `--indir`). |
| `--norm` | Normalize each histogram to unit area (compare shapes). |
| `--config FILE` | Reads `logy` / `logx` per leaf from the same config file. |
| `--grid-threshold N` | Tuples with more than `N` histograms (default 100) are packed 4-per-page in a 2×2 landscape grid; smaller ones stay one-per-page. |
| `--autoscaleY` | Auto log-Y per plot when one bin is > 5× every other bin (so a spike doesn't bury the structure). Still honors `logy` from the config. |
| `--ratio` / `--no-ratio` | Add a panel under each overlay (¼ its height, sharing the x-axis) showing the bin-by-bin ratio `label1`/`label2` (i.e. `input1`/`input2`) of the curves as drawn. The ratio y-axis auto-ranges, with a dashed reference line at 1. With `--norm` the ratio sits around 1. Built from plain `TPad` primitives (not ROOT's `TRatioPlot`), so it also appears in the `--macros` `.C` files. Can also be set in the config with a top-level `"ratio": true`; `--ratio`/`--no-ratio` overrides the config. |

Each run writes **two** PDFs per tree: `<tree>_overlay.pdf` holds only the pairs the KS test can run on (both samples non-empty), to keep long reports readable, and `<tree>_overlay_all.pdf` holds every shared pair including the ones where one sample is empty (no KS). The histograms always stay in the `.root` files; this only decides which PDF they land in.

## `find_empty.py` — suggest leaves to `ignore`

Many leaves are filled in only one of the two samples (e.g. MC-only truth /
systematic branches), so one histogram ends up all-zero and the overlay is
uninformative. `find_empty.py` scans the output pairs and prints those leaves
as `<tree>:<leaf>` keys for the config `ignore` list, so the **next** run skips
them (no ranging, no filling — less work). It only reads; it never edits a
config.

```bash
# whole run directory (labels auto-detected), keys to stdout, detail to stderr:
python python/find_empty.py --indir test/minerva5A/<stamp>/root
# or name one file (its partner is found automatically) and save a JSON fragment:
python python/find_empty.py .../root/data_MasterAnaDev.root --json suggested_ignore.json
```

| Option | Meaning |
|--------|---------|
| `roots…` | Specific `.root` file(s) to scan (either sample; the partner is found in the same dir). If none given, `--indir` is scanned. |
| `--indir` | Directory of `*_<tree>.root` files (used when no files are named). |
| `--label1`, `--label2` | Sample prefixes to pair. Default: the config's, else **auto-detected** from the filenames (so `mc`/`data` or `es`/`cc` just work with no flags). |
| `-c`, `--config` | Supplies `label1`/`label2`, the `--run-stamp` base, and an existing `ignore` list whose leaves are **skipped** (not re-suggested). |
| `--run-stamp S` | Read from `<outdir>/S/root` (the dir `tuple_dumper.py --run-stamp` wrote). |
| `--zero-tol T` | A leaf is "all-zero" when `|mean| ≤ T` **and** `stddev ≤ T` (default `0.0`, exactly zero). Raise to allow a tiny spread/offset. |
| `--include-constant` | Also flag single-valued leaves whose constant is **nonzero** (`run`, `detid`, …) — drops the `|mean|` test. |
| `--json FILE` | Also write the keys as `{"ignore": [...]}` for merging into a config. |

The keys go to **stdout** (ready to paste); the per-leaf detail and the summary
count go to **stderr**, so `… > keys.txt` captures just the list.

## Config file format

Configs ship in `config/`: **`dune_escc.json`**, **`dune_ccbkg.json`**, and
**`minerva.json`**. A run's emitted `binning_found.json` is the same format.

Configs may contain `//` and `/* */` **comments** (and trailing commas), so you
can comment leaves in/out. This uses [`commentjson`](https://pypi.org/project/commentjson/)
if it is installed (`conda install -c conda-forge commentjson` or `pip install
commentjson`); without it, a built-in fallback strips the comments.

The optional top-level `outdir` sets the default directory for tuple ROOT
files and the generated `binning_found_<UTC>.json`. For example,
`config/dune_escc.json` uses `"outdir": "test/escc"` and
`config/dune_ccbkg.json` uses `"outdir": "test/ccbkg"`. Relative paths are
resolved from the current working directory. An explicit `-o/--outdir` always
takes precedence over the config value; if neither is supplied, output goes
to the current directory.

Keys are matched **most-specific first**:

```
"triggerAna/mcneutrinos:qsqr"   # exact tree path + leaf
"mcneutrinos:qsqr"              # tree short name + leaf
"qsqr"                          # bare leaf: applies in every tree
"mcneutrinos:*"                 # (ignore only) a whole tree, by short name
"mcneutrinos"                   # (ignore only) a whole tree, bare name
```

Top-level keys:

| Key | Effect |
|-----|--------|
| `outdir` | Default output directory for ROOT files and the saved binning config. Relative paths are from the current working directory; `-o/--outdir` overrides it. |
| `nbins` | Default bin count for all float leaves (overrides `-n`); a per-leaf `nbins` still wins. |
| `floor` | Per-leaf lower cut (same as `--floor`): for each leaf, drop values `<= floor` before ranging/filling (that leaf's histogram only). `--floor` on the command line overrides this. |
| `ceiling` | Per-leaf upper cut (same as `--ceiling`): for each leaf, drop values `>= ceiling`. Defaults to `1e12` when unset; MINERvA configs set a lower value (e.g. `1e5`–`1e6`). A single leaf can override it in `overrides` (below). `--ceiling` on the command line overrides the global value. |
| `ignore` | List of things to skip entirely — not ranged, not histogrammed. Each entry is a **leaf** key (any of the three forms above) or a **whole tree**: its name (`"Meta"`) / full path, or the all-leaves wildcard `"MasterAnaDev:*"`. `find_empty.py` can suggest the leaf keys. |
| `overrides` | Map of leaf key → per-leaf settings (below). |

Per-leaf `overrides` fields:

| Field | Effect |
|-------|--------|
| `min`, `max` | Axis bounds, used verbatim (no padding). Give one or both. Values outside land in under/overflow — this is how you hide `-99999` sentinels. |
| `floor`, `ceiling` | This leaf's **drop-the-entry cut** (like the global `--floor`/`--ceiling`), overriding the global value for that side. `null` means no cut on that side. Kept separate from `min`/`max` on purpose: these *drop* entries before ranging, while `min`/`max` only set axis bounds (out-of-range values survive in the overflow). Use e.g. `"mc_Q2": {"ceiling": 1e9}` so a MeV² Q² leaf isn't clipped by a low global ceiling. |
| `nbins` | Number of bins for this leaf. |
| `logy` | `true` → `overlay.py` draws this leaf with a log y-axis. |
| `logx` | `true` → **log-spaced bins** in the dump (so the leaf is binned logarithmically), and `overlay.py` draws it with a log x-axis. Needs a positive range; if the low edge is ≤ 0 it is clamped up (four decades below the max). |

A leaf with an override entry but no `min`/`max` (e.g. only `logy`, only
`nbins`, or `{}`) is still histogrammed, using its automatic data range.

## Notes / limitations

- Only **scalar** float/integer leaves are histogrammed. Strings, arrays
  (`RVec` / `vector`) and other structures are skipped for now.
- With `--limit`, the shared range is taken from each file's first `N`
  entries; drop it for ranges that cover all entries.
