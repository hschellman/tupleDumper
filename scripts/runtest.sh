#!/usr/bin/env bash
# modified using Claude Code with Opus 4.8 by H. Schellman on 2026-12-08 at 03:31 UTC
#
# runtest.sh -- GENERIC config-driven dump + overlay. One script for any test
# (DUNE escc, DUNE ccbkg, MINERvA, ...).
#
# This script deliberately does NOT parse the config itself. It just hands the
# --config straight to python/tuple_dumper.py and python/overlay.py and lets
# THEM read the inputs/labels/outdir and create whatever directory structure is
# missing. The only thing it adds is a fresh per-run stamp (--run-stamp), named
# <config-basename>_<UTC>_<limit>, so each run lands in its own self-contained
# directory and runs for different configs -- or for the same config at a
# different entry limit -- stay visibly apart. The <limit> tag tells big
# production runs from small test runs at a glance: with no --limit given it is
# tuple_dumper.py's own default (read from its argparse, e.g. 50000 -- a small
# test), "all" means --limit 0 (every entry), otherwise it is the number of
# entries requested:
#
#     <config outdir>/<config>_<UTC>_<limit>/root    histograms (tuple_dumper.py)
#     <config outdir>/<config>_<UTC>_<limit>/config  the binning actually used
#     <config outdir>/<config>_<UTC>_<limit>/pdf     overlay PDFs (overlay.py)
#
# Defaults (limit, processors, autoscale, ...) live in the python code, not
# here: any option you do not pass is simply left off, so tuple_dumper.py /
# overlay.py apply their own defaults.
#
# Usage (RUN it, do NOT 'source' it).  Every option takes a short OR long form
# (and a long option may be written --opt=value), matching tuple_dumper.py:
#   scripts/runtest.sh -c CONFIG [-l LIMIT] [-p PROCS] [-a MODE] [-N N]
#   scripts/runtest.sh --config CONFIG [--limit LIMIT] [--processors PROCS]
#   scripts/runtest.sh -h | --help
#
#   -c, --config CONFIG      path to the JSON config (required).
#   -l, --limit LIMIT        max entries read per tuple (default in
#                            tuple_dumper.py). Pass 0 for all (slow).
#   -p, --processors PROCS   1 = single process, 2 = the two inputs in separate
#                            processes (default in tuple_dumper.py).
#   -a, --autoscaleX MODE    value-axis trimming: off | left | right | both
#                            (default in tuple_dumper.py).
#   -N, --autoscaleN N       stddevs kept per trimmed side (0 disables; default
#                            in tuple_dumper.py). Forwarded to the dump step.
#   -h, --help               show usage and exit.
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
  scripts/runtest.sh -c CONFIG [-l LIMIT] [-p PROCESSORS] [-a MODE] [-N N] [--ratio]

Options (each takes a short OR long form; defaults live in the python code):
  -c, --config CONFIG        JSON config carrying input1/label1/input2/label2
                             and outdir (required), e.g. config/dune_ccbkg.json
  -l, --limit LIMIT          max entries read per tuple (0 = all, slow)
  -p, --processors PROCS     1 = single process, 2 = the two inputs in
                             separate processes
  -a, --autoscaleX MODE      trim the value (x) axis toward mean +/- N*stddev:
                             off | left | right | both
  -N, --autoscaleN N         N, the number of stddevs kept on each trimmed
                             side (0 disables, same as -a off). Default 5.
  --ratio, --no-ratio        forwarded to overlay.py: add (or suppress) the
                             label1/label2 ratio panel under each overlay.
                             Overrides the config's "ratio" key.
  -h, --help                 show this help and exit

A long option may also be written --opt=value. Any option you omit is left off
so tuple_dumper.py / overlay.py use their own default. The two inputs, their
labels and the output directory are read from the config by the python code,
which also creates any missing directories.

First run 'source setup.sh' once per session (activates the cltest conda env
and exports the $VARS that the config's input paths expand to).
USG
}

CONFIG=""
# Optional dump flags are collected only when actually given, so we never
# impose a default here -- tuple_dumper.py owns the defaults.
DUMP_OPTS=()
# Overlay-only flags (forwarded to overlay.py, not the dump step).
OVERLAY_OPTS=()
# Label for the run-stamp directory that records the entry limit, so big
# production runs and small test runs stay visibly apart. Empty means no --limit
# was given; at stamp-build time we then read tuple_dumper.py's own default and
# show that number (so the value stays owned by the python -- we never hardcode
# it here). A passed --limit sets this below to its value (0 becomes "all").
LIMIT_TAG=""

# No arguments at all: show usage and stop.
if [ "$#" -eq 0 ]; then
    echo "ERROR: no arguments given." >&2
    echo >&2
    usage
    exit 1
fi

need_arg() {   # need_arg <flag> <value>
    if [ -z "${2:-}" ]; then
        echo "ERROR: option $1 requires an argument." >&2
        echo >&2; usage; exit 1
    fi
}
while [ "$#" -gt 0 ]; do
    case "$1" in
        -c|--config)      need_arg "$1" "${2:-}"; CONFIG="$2";                 shift 2;;
        -l|--limit)       need_arg "$1" "${2:-}"; DUMP_OPTS+=(--limit "$2"); LIMIT_TAG="$2"; shift 2;;
        -p|--processors)  need_arg "$1" "${2:-}"; DUMP_OPTS+=(--processors "$2"); shift 2;;
        -a|--autoscaleX)  need_arg "$1" "${2:-}"; DUMP_OPTS+=(--autoscaleX "$2"); shift 2;;
        -N|--autoscaleN)  need_arg "$1" "${2:-}"; DUMP_OPTS+=(--autoscaleN "$2"); shift 2;;
        --ratio)          OVERLAY_OPTS+=(--ratio);                 shift;;
        --no-ratio)       OVERLAY_OPTS+=(--no-ratio);              shift;;
        -h|--help)        usage; exit 0;;
        --config=*)       CONFIG="${1#*=}";                        shift;;
        --limit=*)        DUMP_OPTS+=(--limit "${1#*=}"); LIMIT_TAG="${1#*=}"; shift;;
        --processors=*)   DUMP_OPTS+=(--processors "${1#*=}");     shift;;
        --autoscaleX=*)   DUMP_OPTS+=(--autoscaleX "${1#*=}");     shift;;
        --autoscaleN=*)   DUMP_OPTS+=(--autoscaleN "${1#*=}");     shift;;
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
# Absolute-ize the config now (while still in the invoking directory), so the
# later 'cd' to the project root does not change which file python opens.
CONFIG="$(cd "$(dirname "$CONFIG")" && pwd)/$(basename "$CONFIG")"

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

# Run from the project root so a relative "outdir" in the config resolves there
# (the python tools create the run directory under it).
cd "$PROJECT"

# One run-stamp for this run; both python steps share it via --run-stamp so
# they write into (and read from) the same fresh <outdir>/<stamp>/ directory.
# The stamp is <config-basename>_<UTC>_<limit>, so runs for different configs --
# or the same config at a different entry limit -- stay visibly apart in a
# shared outdir (e.g. minerva_p6_5A_ignore_20261203T000405Z_all for a full run,
# ..._50000 for a small default test). No --limit => tuple_dumper.py's default
# number, "all" => --limit 0 (every entry).
CFG_BASE="$(basename "$CONFIG")"
CFG_BASE="${CFG_BASE%.*}"          # drop the .json / .jsonc extension
LIMIT_TAG_DIR="$LIMIT_TAG"
if [ -z "$LIMIT_TAG_DIR" ]; then
    # No --limit given: show tuple_dumper.py's own default, read from its
    # DEFAULT_LIMIT constant so the value is never duplicated here. Fall back to
    # "def" if that line can't be found (file moved or reformatted).
    LIMIT_TAG_DIR="$(sed -n 's/^DEFAULT_LIMIT *= *\([0-9][0-9]*\).*/\1/p' \
                     "$HERE/../python/tuple_dumper.py" | head -1)"
    [ -z "$LIMIT_TAG_DIR" ] && LIMIT_TAG_DIR="def"
fi
[ "$LIMIT_TAG_DIR" = "0" ] && LIMIT_TAG_DIR="all"   # --limit 0 means every entry
STAMP="${CFG_BASE}_$(date -u +%Y%m%dT%H%M%SZ)_${LIMIT_TAG_DIR}"

echo "=============================================================="
echo " tupleDumper runtest"
echo "   config    : $CONFIG"
echo "   run stamp : $STAMP"
if [ "${#DUMP_OPTS[@]}" -gt 0 ]; then
    echo "   options   : ${DUMP_OPTS[*]}"
else
    echo "   options   : (none -- using tuple_dumper.py defaults)"
fi
echo "   output    : <config outdir>/$STAMP/{root,config,pdf}"
echo "               (resolved and created by the python code)"
echo "=============================================================="

echo
echo ">>> Step 1/2: dumping histograms ..."
python "$PROJECT/python/tuple_dumper.py" \
    --config "$CONFIG" \
    --run-stamp "$STAMP" \
    --omit_sz \
    ${DUMP_OPTS[@]+"${DUMP_OPTS[@]}"}

echo
echo ">>> Step 2/2: building overlay PDFs ..."
python "$PROJECT/python/overlay.py" \
    --config "$CONFIG" \
    --run-stamp "$STAMP" \
    --norm \
    --autoscaleY \
    ${OVERLAY_OPTS[@]+"${OVERLAY_OPTS[@]}"}

echo
echo "Done. Everything for this run is under the config's outdir, in:"
echo "    $STAMP/root/    (histograms)"
echo "    $STAMP/config/  (binning actually used)"
echo "    $STAMP/pdf/     (overlays)"
