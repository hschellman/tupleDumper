#!/usr/bin/env bash
# modified using Claude Code with Opus 4.8 by H. Schellman on 2026-11-26 at 18:45 UTC
#
# run_escc_test.sh -- run tuple_dumper.py + overlay.py on the DUNE ES vs CC
# tpstream files pointed to by $THENEWESFILE and $THENEWCCFILE, writing the
# output ROOT files to test/escc/root/ and the overlay PDFs to test/escc/pdf/.
#
# Usage (RUN it, do NOT 'source' it):
#   scripts/run_escc_test.sh [LIMIT]
#   bash scripts/run_escc_test.sh [LIMIT]
#
#   LIMIT  max entries read per tuple (default 50000). Pass 0 for all entries
#          (slow: the TP trees have 120-180M entries each).
#
# Run `source setup.sh` ONCE per session first -- it activates the cltest
# conda environment AND exports THENEWESFILE / THENEWCCFILE. This script
# assumes that has already been done.

# --- refuse to be sourced -------------------------------------------------
# Sourcing would apply 'set -e' to your interactive shell and let an 'exit'
# close your terminal; it also breaks path detection under zsh. Bail out
# with 'return' (valid only when sourced) before enabling any shell options.
if [ -n "${ZSH_VERSION:-}" ]; then
    case "${ZSH_EVAL_CONTEXT:-}" in *:file*) _srcd=1;; *) _srcd=0;; esac
elif [ -n "${BASH_VERSION:-}" ]; then
    [ "${BASH_SOURCE[0]}" != "${0}" ] && _srcd=1 || _srcd=0
else
    _srcd=0
fi
if [ "${_srcd}" = 1 ]; then
    echo "Do not 'source' this script -- run it:  bash scripts/run_escc_test.sh" >&2
    return 1 2>/dev/null || exit 1
fi

set -euo pipefail

SELF="${BASH_SOURCE[0]:-$0}"
HERE="$(cd "$(dirname "$SELF")" && pwd)"
PROJECT="$(cd "$HERE/.." && pwd)"
LIMIT="${1:-50000}"

# Each run goes in its own timestamped subdir: test/escc/<UTC>/{root,pdf,config}
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
RUNDIR="$PROJECT/test/escc/$STAMP"
OUTROOT="$RUNDIR/root"
OUTPDF="$RUNDIR/pdf"
SAVED="$RUNDIR/config/binning_found.json"
CONFIG="$PROJECT/config/dune_escc.json"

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
if [ -z "${THENEWESFILE:-}" ] || [ -z "${THENEWCCFILE:-}" ]; then
    echo "ERROR: THENEWESFILE / THENEWCCFILE are not set." >&2
    echo "       Run 'source setup.sh' first (after editing its dir paths)." >&2
    exit 1
fi
for f in "$THENEWESFILE" "$THENEWCCFILE"; do
    [ -e "$f" ] || { echo "ERROR: input file not found: $f" >&2; exit 1; }
done

mkdir -p "$OUTROOT" "$OUTPDF" "$(dirname "$SAVED")"

echo "=============================================================="
echo " tupleDumper ES/CC test run"
echo "   ES   file: $THENEWESFILE"
echo "   CC   file: $THENEWCCFILE"
echo "   limit    : $LIMIT entries/tuple"
echo "   config   : $CONFIG"
echo "   run dir  : $RUNDIR"
echo "              (root/  pdf/  config/binning_found_<UTC>.json)"
echo "=============================================================="

echo
echo ">>> Step 1/2: dumping histograms ..."
python "$PROJECT/python/tuple_dumper.py" \
    --input1="$THENEWESFILE" --input2="$THENEWCCFILE" \
    --label1=es --label2=cc \
    --limit="$LIMIT" \
    --config "$CONFIG" \
    --save-ranges "$SAVED" \
    --omit_sz --autoscale \
    -o "$OUTROOT"

echo
echo ">>> Step 2/2: building overlay PDFs ..."
# Delegated to the standalone draw script, which you can re-run on its own on
# this run dir (scripts/draw_escc.sh "$RUNDIR") without repeating the dump.
bash "$HERE/draw_escc.sh" "$RUNDIR" "$CONFIG"

echo
echo "Done.  Everything for this run is under:"
echo "  $RUNDIR"
echo "    root/   (histograms)"
echo "    pdf/    (overlays)"
echo "    config/ (binning_found_<UTC>.json)"
