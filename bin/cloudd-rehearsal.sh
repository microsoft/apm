#!/bin/bash
# full portable rehearsal with disk sampler + hard stop at 4G free
# VER harness-validity rule: background jobs of a non-interactive shell inherit SIGINT as IGNORED.
# Enable job control so the backgrounded driver keeps SIG_DFL, then verify from a ver child (bit 2 = SIGINT).
set -m
SIGF=$(mktemp); chmod 666 $SIGF; asver "grep SigIgn /proc/self/status > $SIGF" & wait $!; chk=$(cat $SIGF); rm -f $SIGF
ign=$(echo "$chk" | awk '{print $2}'); if [ $(( 0x$ign & 0x2 )) -ne 0 ]; then echo "ABORT: SIGINT ignored in driver child ($chk)"; exit 3; fi
I=/tmp/cloudD-b2h-install.7eYVv7; LOG=$I/${RTAG:-rehearsal}; mkdir -p $LOG; chown ver:ver $LOG
export CLOUDD_LEDGER=$LOG/ledger.tsv; : > $CLOUDD_LEDGER; chown ver:ver $CLOUDD_LEDGER
date -u +%s > $LOG/start; echo "preflight $chk" > $LOG/sigign
avail0=$(df --output=avail -B1 / | tail -1); echo $avail0 > $LOG/avail0
MAIN_SHA=${MAINS:-da8fda53863f062f9a3025afd1f473f79e8c7131} TAG=${RTAG:-rehearsal} cloudd-run-b2.sh ${CAND:-5f6058c40a3fec249171f6e6be935e16f921c588} ${CELLS:-} > $LOG/driver.out 2>&1 &
RUN=$!; echo $RUN > $LOG/pid
min=$avail0
desc(){ for c in $(ps -o pid= --ppid $1); do desc $c; echo $c; done; }
while kill -0 $RUN 2>/dev/null; do
  a=$(df --output=avail -B1 / | tail -1); [ $a -lt $min ] && min=$a && echo $min > $LOG/minavail
  if [ $a -lt 4294967296 ]; then echo "HARD STOP: avail $a < 4G at $(date -u +%T)" >> $LOG/driver.out; for p in $(desc $RUN); do kill $p 2>/dev/null; done; kill $RUN; fi
  sleep 15
done
wait $RUN; echo "rc=$?" >> $LOG/driver.out; date -u +%s > $LOG/end; echo $min > $LOG/minavail
