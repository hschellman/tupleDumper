#!/usr/bin/env bash
# modified using Claude Code with Opus 4.8 by H. Schellman on 2026-11-26 at 18:45 UTC
#
# draw_minerva.sh -- (re)build the MINERvA MC vs Data overlay PDFs from the
# ALREADY-dumped histograms in test/minerva/root/, writing to test/minerva/pdf/.
# It only reads the ROOT files and never regenerates them, so you can re-run
# the drawing freely without the long dumping step.
#
# Usage (RUN it, do NOT 'source' it):
#   scripts/draw_minerva.sh [RUN] [CONFIG]
#
#   RUN     which run to draw: a test/minerva/<timestamp> subdir name or path.
#           Default: the most recent timestamped run under test/minerva/.
#   CONFIG  config file for overlay (logy/logx/grid); default config/minerva.json.
#
# Run `source setup.sh` once per session first (for the cltest environment).
# NOTE: do not run this against a run dir whose dump is still in progress.

# --- refuse to be sourced -------------------------------------------------
if [ -n "${ZSH_VERSION:-}" ]; then
    case "${ZSH_EVAL_CONTEXT:-}" in *:file*) _srcd=1;; *) _srcd=0;; esac
elif [ -n "${BASH_VERSION:-}" ]; then
    [ "${BASH_SOURCE[0]}" != "${0}" ] && _srcd=1 || _srcd=0
else
    _srcd=0
fi
if [ "${_srcd}" = 1 ]; then
    echo "Do not 'source' this script -- run it:  bash scripts/draw_minerva.sh" >&2
    return 1 2>/dev/null || exit 1
fi

set -euo pipefail

SELF="${BASH_SOURCE[0]:-$0}"
HERE="$(cd "$(dirname "$SELF")" && pwd)"
PROJECT="$(cd "$HERE/.." && pwd)"

BASE="$PROJECT/test/minerva"
RUN="${1:-}"
CONFIG="${2:-$PROJECT/config/minerva.json}"

# Resolve the run directory: explicit path, a timestamp subdir name, or the
# most recent timestamped run under test/minerva/.
if [ -z "$RUN" ]; then
    RUNDIR="$(ls -td "$BASE"/*/ 2>/dev/null | head -1)"
    RUNDIR="${RUNDIR%/}"
    [ -n "$RUNDIR" ] || { echo "ERROR: no runs found under $BASE." >&2; exit 1; }
elif [ -d "$RUN" ]; then
    RUNDIR="$RUN"
else
    RUNDIR="$BASE/$RUN"
fi
OUTROOT="$RUNDIR/root"
OUTPDF="$RUNDIR/pdf"

if ! python -c "import ROOT" >/dev/null 2>&1; then
    echo "ERROR: PyROOT is not available." >&2
    echo "       Run 'source setup.sh' once in this shell first, then re-run." >&2
    exit 1
fi
if ! ls "$OUTROOT"/mc_*.root >/dev/null 2>&1; then
    echo "ERROR: no mc_*.root files in $OUTROOT." >&2
    echo "       (run dir: $RUNDIR) -- run scripts/run_minerva_tests.sh first." >&2
    exit 1
fi

mkdir -p "$OUTPDF"

echo "Drawing MINERvA overlays: $OUTROOT -> $OUTPDF  (config: $CONFIG)"
python "$PROJECT/python/overlay.py" \
    --indir "$OUTROOT" --label1=mc --label2=data --norm \
    --config "$CONFIG" \
    --autoscaleY \
    -o "$OUTPDF"
echo "Done.  PDFs -> $OUTPDF"
