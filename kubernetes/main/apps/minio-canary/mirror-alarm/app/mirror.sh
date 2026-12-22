# The standby worker of the runbook, one `mc mirror --watch` per bucket, Silo to old MinIO. The driver writes the wanted
# state to $CTL/<bucket>.want; this loop makes it so and writes $CTL/<bucket>.is.
#   run    the mirror runs (from stall: kill and start again, the remedy in the runbook)
#   down   SIGKILL, not started again
#   stall  SIGSTOP: the process stays alive and copies nothing. A check on the process would call this healthy.
set -u
export MC_CONFIG_DIR=/tmp/mc MC_NO_COLOR=1
export MC_HOST_src="http://$MINIO_ROOT_USER:$MINIO_ROOT_PASSWORD@${SOURCE#http://}"
export MC_HOST_dst="http://$MINIO_ROOT_USER:$MINIO_ROOT_PASSWORD@${DESTINATION#http://}"
declare -a pid state
buckets=($BUCKETS)
trap 'for p in ${pid[@]:-}; do kill -9 "$p"; done; exit 0' TERM INT
stop() { [ -z "${pid[$1]:-}" ] || { kill -9 "${pid[$1]}"; wait "${pid[$1]}"; } 2>/dev/null; pid[$1]=; }
while :; do
  for i in "${!buckets[@]}"; do
    b=${buckets[$i]} is=${state[$i]:-down} want=
    [ ! -e "$CTL/$b.want" ] || want=$(cat "$CTL/$b.want")
    if [ "$is" != down ] && [ "$is" != died ] && ! kill -0 "${pid[$i]}" 2>/dev/null; then is=died; fi
    if [ -n "$want" ] && [ "$want" != "$is" ] && [ "$is" != died ]; then
      case $want in
        run) stop "$i"; mc mirror --quiet --watch --preserve --overwrite "src/$b" "dst/$b" >/dev/null & pid[$i]=$! ;;
        down) stop "$i" ;;
        stall) kill -STOP "${pid[$i]}" ;;
      esac
      is=$want
      echo "$(date +%s) $b $is"
    fi
    state[$i]=$is
    echo "$is" > "$CTL/$b.is.new" && mv "$CTL/$b.is.new" "$CTL/$b.is"
  done
  sleep 1
done
