# $1 = step, then its command. Waits for the step before; a failed step is written down and the rest is skipped,
# so the last step (check) always runs and empties the share.
step=$1; after=$2; shift 2
[ "$after" = - ] || until [ -e "/work/done-$after" ]; do sleep 5; done
rc=0
if [ "$step" = check ] || [ ! -e /work/failed ]; then
  t0=$SECONDS; "$@" || rc=$?
  echo "step $step rc=$rc seconds=$((SECONDS - t0))" | tee -a /work/result
  [ $rc = 0 ] || [ "$step" = check ] || echo "$step" > /work/failed
fi
[ "$step" != check ] || tail -c 3800 /work/result > /dev/termination-log
: > "/work/done-$step"
exit $rc
