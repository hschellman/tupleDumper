#!/usr/bin/env bash
# modified using Claude Code with Opus 4.8 by H. Schellman on 2026-11-27 at 17:46 UTC
#
# run_minerva_tests.sh -- thin wrapper around scripts/runtest.sh for the
# MINERvA MC-vs-Data config (config/minerva.json). All options are passed
# straight through to runtest.sh, e.g.:
#
#   scripts/run_minerva_tests.sh -l 1000 -p 2
#
# See 'scripts/runtest.sh -h' for the full option list (-c is supplied here).
# Run 'source setup.sh' once per session first.

# --- refuse to be sourced (the exec below would replace your shell) -------
if [ -n "${ZSH_VERSION:-}" ]; then
    case "${ZSH_EVAL_CONTEXT:-}" in *:file*) _srcd=1;; *) _srcd=0;; esac
elif [ -n "${BASH_VERSION:-}" ]; then
    [ "${BASH_SOURCE[0]}" != "${0}" ] && _srcd=1 || _srcd=0
else
    _srcd=0
fi
if [ "${_srcd}" = 1 ]; then
    echo "Do not 'source' this script -- run it:  bash scripts/run_minerva_tests.sh" >&2
    return 1 2>/dev/null || exit 1
fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
PROJECT="$(cd "$HERE/.." && pwd)"
exec bash "$HERE/runtest.sh" -c "$PROJECT/config/minerva.json" "$@"
