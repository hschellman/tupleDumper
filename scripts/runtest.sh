#!/usr/bin/env bash
# modified using Claude Code with Opus 4.8 by H. Schellman on 2026-11-27 at 17:52 UTC
#
# runtest.sh -- GENERIC config-driven dump + overlay. One script for any test
# (DUNE escc, DUNE ccbkg, MINERvA, ...): it reads the two inputs and their
# labels straight out of the --config JSON
#
#     "input1": "...", "label1": "...",
#     "input2": "...", "label2": "...",
#
# ($VARS and ~ in the input paths are expanded), runs python/tuple_dumper.py to
# dump the histograms, then python/overlay.py to build the overlay PDFs. It
# COMPLAINS and stops if any of those four fields is missing from the config,
# or if an input file cannot be found.
#
# Usage (RUN it, do NOT 'source' it).  Every option takes a short OR long form
# (and a long option may be written --opt=value), matching tuple_dumper.py:
#   scripts/runtest.sh -c CONFIG [-l LIMIT] [-p PROCS] [-a MODE]
#   scripts/runtest.sh --config CONFIG [--limit LIMIT] [--processors PROCS]
#   scripts/runtest.sh -h | --help
#
#   -c, --config CONFIG      path to the JSON config (required).
#   -l, --limit LIMIT        max entries read per tuple (default 50000). Pass 0
#                            for all (slow: the TP trees have 120-180M entries).
#   -p, --processors PROCS   1 = single process (default, safe for spinning
#                            disk), 2 = run the two inputs in separate processes
#                            (true parallelism, no GIL).
#   -a, --autoscale MODE     axis trimming: off | left | right | both
#                            (default left -- trim the low end only, keep the
#                            real data max so long tails stay visible).
#   -h, --help               show usage and exit.
#
# Output goes under the config's "outdir" (default test/<config-name>), in a
# fresh timestamped run dir:  <outdir>/<UTC>/{root,pdf,config}.
#
# Run `source setup.sh` ONCE per session first -- it activates the cltest conda
# environment AND exports the env vars that the config's $VARS expand to.

# --- refuse to be sourced -------------------------------------------------
if [ -n "${ZSH_VERSION:-}" ]; then
    case "${ZSH_EVAL_CONTEXT:-}" in *:file*) _srcd=1;; *) _srcd=0;; esac
elif [ -n "${BASH_VERSION:-}" ]; then
    [ "${BASH_SOURCE[0]}" != "${0}" ] && _srcd=1 || _srcd=0
else
    _srcd=0
fi
if [ "${_srcd}" = 1 ]; then
    echo "Do not 'source' this script -- run it:  bash scripts/runtest.sh" >&2
    return 1 2>/dev/null || exit 1
fi

set -euo pipefail

SELF="${BASH_SOURCE[0]:-$0}"
HERE="$(cd "$(dirname "$SELF")" && pwd)"
PROJECT="$(cd "$HERE/.." && pwd)"

usage() {
    cat >&2 <<'USG'
runtest.sh -- generic config-driven histogram dump + overlay.

Usage:
  scripts/runtest.sh -c CONFIG [-l LIMIT] [-p PROCESSORS] [-a MODE]

Options (each takes a short OR long form):
  -c, --config CONFIG        JSON config carrying input1/label1/input2/label2
                             (required), e.g.  config/dune_ccbkg.json
  -l, --limit LIMIT          max entries read per tuple (default 50000;
                             0 = all, slow)
  -p, --processors PROCS     1 = single process (default, safe for spinning
                             disk), 2 = run the two inputs in separate
                             processes (true parallelism, no GIL)
  -a, --autoscale MODE       trim axes toward mean+/-5*stddev: off | left |
                             right | both (default left = trim low end only,
                             keep the real data max so tails stay visible)
  -h, --help                 show this help and exit

A long option may also be written --opt=value.

First run 'source setup.sh' once per session (activates the cltest conda env
and exports the $VARS that the config's input paths expand to).
USG
}

CONFIG=""
LIMIT=50000
PROCESSORS=1
AUTOSCALE=left
# No arguments at all: show usage and stop.
if [ "$#" -eq 0 ]; then
    echo "ERROR: no arguments given." >&2
    echo >&2
    usage
    exit 1
fi

# Accept both short (-c) and long (--config, --config=VAL) forms for every
# option, so the flags match tuple_dumper.py / overlay.py throughout.
need_arg() {   # need_arg <flag> <value>
    if [ -z "${2:-}" ]; then
        echo "ERROR: option $1 requires an argument." >&2
        echo >&2; usage; exit 1
    fi
}
while [ "$#" -gt 0 ]; do
    case "$1" in
        -c|--config)      need_arg "$1" "${2:-}"; CONFIG="$2";     shift 2;;
        -l|--limit)       need_arg "$1" "${2:-}"; LIMIT="$2";      shift 2;;
        -p|--processors)  need_arg "$1" "${2:-}"; PROCESSORS="$2"; shift 2;;
        -a|--autoscale)   need_arg "$1" "${2:-}"; AUTOSCALE="$2";  shift 2;;
        -h|--help)        usage; exit 0;;
        --config=*)       CONFIG="${1#*=}";     shift;;
        --limit=*)        LIMIT="${1#*=}";      shift;;
        --processors=*)   PROCESSORS="${1#*=}"; shift;;
        --autoscale=*)    AUTOSCALE="${1#*=}";  shift;;
        --)            shift; break;;
        -*)            echo "ERROR: unknown option '$1'." >&2
                       echo >&2; usage; exit 1;;
        *)             echo "ERROR: unexpected argument '$1' (the config goes" >&2
                       echo "       with -c/--config, e.g. -c $1)." >&2
                       echo >&2; usage; exit 1;;
    esac
done
# Anything left after '--' is also unexpected.
if [ -n "${1:-}" ]; then
    echo "ERROR: unexpected argument '$1'." >&2
    echo >&2; usage; exit 1
fi

if [ -z "$CONFIG" ]; then
    echo "ERROR: no config given (use -c/--config CONFIG)." >&2
    echo >&2
    usage
    exit 1
fi
[ -f "$CONFIG" ] || { echo "ERROR: config file not found: $CONFIG" >&2; exit 1; }

# --- check that setup.sh has been sourced this session --------------------
if ! python -c "import ROOT" >/dev/null 2>&1; then
    echo "ERROR: PyROOT is not available." >&2
    echo "       Run 'source setup.sh' once in this shell first to activate" >&2
    echo "       the cltest conda environment, then re-run this script." >&2
    exit 1
fi
if [ "${CONDA_DEFAULT_ENV:-}" != "cltest" ]; then
    echo "WARNING: conda env is '${CONDA_DEFAULT_ENV:-none}', expected 'cltest'." >&2
    echo "         Did you 'source setup.sh'? Continuing anyway." >&2
fi

# --- pull the inputs/labels/outdir out of the config ----------------------
# Done in Python so JSONC parsing and $VAR/~ expansion match tuple_dumper.py
# exactly. The helper exits non-zero (with a message) if any of the four
# required fields is missing or an input file is absent.
FIELDS="$(PROJECT="$PROJECT" CONFIG="$CONFIG" python - <<'PY'
import os, sys
sys.path.insert(0, os.path.join(os.environ["PROJECT"], "python"))
from tuple_dumper import load_config, resolve_inputs

cfg = load_config(os.environ["CONFIG"])
missing = [k for k in ("input1", "label1", "input2", "label2") if not cfg.get(k)]
if missing:
    sys.exit("ERROR: config {} is missing required field(s): {}.\n"
             "       Add them, e.g.  \"input1\": \"$THENEWCCFILE\", "
             "\"label1\": \"cc\", \"input2\": ..., \"label2\": ...".format(
                 os.environ["CONFIG"], ", ".join(missing)))

# resolve_inputs() exits with a clear message if a file/list is missing.
in1, _ = resolve_inputs(cfg["input1"])
in2, _ = resolve_inputs(cfg["input2"])

outdir = cfg.get("outdir") or os.path.join(
    "test", os.path.splitext(os.path.basename(os.environ["CONFIG"]))[0])

# Five lines, fixed order: label1, label2, input1-desc, input2-desc, outdir.
# The shell reads them with `read` (one whole line each), so values may
# contain spaces/parens.
print(cfg["label1"])
print(cfg["label2"])
print("{} ({} file{})".format(in1[0], len(in1), "" if len(in1) == 1 else "s"))
print("{} ({} file{})".format(in2[0], len(in2), "" if len(in2) == 1 else "s"))
print(outdir)
PY
)" || exit 1
{
    IFS= read -r LABEL1
    IFS= read -r LABEL2
    IFS= read -r IN1
    IFS= read -r IN2
    IFS= read -r OUTBASE
} <<EOF
$FIELDS
EOF

# Make a relative outdir project-relative.
case "$OUTBASE" in
    /*) ;;
    *)  OUTBASE="$PROJECT/$OUTBASE";;
esac

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
RUNDIR="$OUTBASE/$STAMP"
OUTROOT="$RUNDIR/root"
OUTPDF="$RUNDIR/pdf"
SAVED="$RUNDIR/config/binning_found.json"
mkdir -p "$OUTROOT" "$OUTPDF" "$(dirname "$SAVED")"

echo "=============================================================="
echo " tupleDumper runtest"
echo "   config   : $CONFIG"
echo "   input1   : $IN1   [label: $LABEL1]"
echo "   input2   : $IN2   [label: $LABEL2]"
echo "   limit    : $LIMIT entries/tuple"
echo "   processors: $PROCESSORS"
echo "   autoscale: $AUTOSCALE"
echo "   run dir  : $RUNDIR"
echo "              (root/  pdf/  config/binning_found_<UTC>.json)"
echo "=============================================================="

echo
echo ">>> Step 1/2: dumping histograms ..."
python "$PROJECT/python/tuple_dumper.py" \
    --config "$CONFIG" \
    --limit "$LIMIT" \
    --processors "$PROCESSORS" \
    --autoscale "$AUTOSCALE" \
    --save-ranges "$SAVED" \
    --omit_sz \
    -o "$OUTROOT"

echo
echo ">>> Step 2/2: building overlay PDFs ..."
python "$PROJECT/python/overlay.py" \
    --indir "$OUTROOT" \
    --config "$CONFIG" \
    --norm \
    --autoscaleY \
    -o "$OUTPDF"

echo
echo "Done.  Everything for this run is under:"
echo "  $RUNDIR"
echo "    root/   (histograms)"
echo "    pdf/    (overlays)"
echo "    config/ (binning_found_<UTC>.json)"
