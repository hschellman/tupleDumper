# modified using Claude Code with Opus 4.8 by H. Schellman on 2026-11-26 at 18:17 UTC
#
# setup.sh -- point tuple_dumper.py at the ES and CC tpstream files.
#
# Edit THENEWESDIR / THENEWCCDIR below to wherever the samples live on your
# machine, then:   source setup.sh
#
# It activates the cltest conda environment (PyROOT) and exports
# THENEWESFILE / THENEWCCFILE, which tuple_dumper.py reads when run with no
# file arguments.

# --- conda environment with PyROOT -----------------------------------------
conda activate cltest 2>/dev/null || source activate cltest 2>/dev/null

# --- directories holding the samples (EDIT THESE) ---------------------------
# export THENEWESDIR=${THENEWESDIR:-/path/to/es/sample/dir}
# export THENEWCCDIR=${THENEWCCDIR:-/path/to/cc/sample/dir}

export THENEWESDIR=/Users/claudette/mysnb/data/es/
export THEOLDESDIR=/Users/claudette/oldsnb/data/es/

export THENEWCCDIR=/Users/claudette/mysnb/data/cc/
export THEOLDCCDIR=/Users/claudette/oldsnb/data/cc/

export THENEWCENTRALDIR=/Users/claudette/mysnb/data/central/
export THEOLDCENTRALDIR=/Users/claudette/oldsnb/data/central/


# --- the two input files ----------------------------------------------------
export THENEWESFILE=${THENEWESDIR}/tpstreams/prodmarley_nue_flat_es_dune10kt_1x2x2__trg_mc_2025a_tpg__tpg_dune10kt_1x2x2__triggerAna__v10_12_01d01__triggerana_dune10kt_1x2x2__v10_12_01d01_merged_FLAT-ES_prod_v2-pass2_20251124T190722_f0_tpstream.root

export THENEWCCFILE=${THENEWCCDIR}/tpstreams/prodmarley_nue_flat_cc_dune10kt_1x2x2__trg_mc_2025a_tpg__tpg_dune10kt_1x2x2__triggerAna__v10_12_01d01__triggerana_dune10kt_1x2x2__v10_12_01d01__ntuple__FLAT-CC_prod-pass2_v2_20251201T185316_f0_tpstream.root

export THENEWCENTRALFILE=${THENEWCENTRALDIR}/tpstreams/prodbackground_radiological_decay0_dune10kt_1x2x6_centralAPA__trg_mc_2025a_tpg__tpg_dune10kt_1x2x6__reco__v10_12_01d01__triggerana_dune10kt_1x2x6__v10_12_01d01__ntuple__CENTRAL_prod_l005000_20251126T010938_c0_tpstream.root
echo "THENEWESFILE=$THENEWESFILE"
echo "THENEWCCFILE=$THENEWCCFILE"
echo
echo "Now run one of the test scripts (do NOT 'source' them):"
echo "  scripts/run_escc_test.sh    # DUNE ES vs CC  -> test/escc/root, test/escc/pdf"
echo "  scripts/run_minerva_tests.sh  # MINERvA MC vs Data -> test/minerva/root, test/minerva/pdf"
