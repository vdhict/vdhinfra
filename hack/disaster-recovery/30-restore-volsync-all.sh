#!/usr/bin/env bash
source "$(dirname "$0")/lib.sh"
if [[ ${DR_DRY_RUN:-0} != 1 ]]; then
  confirm "Begin full VolSync restore?"
fi
# No associative arrays: macOS ships bash 3.2.
blocked=" "
failed=()
for row in "${VOLSYNC_APPS[@]}"; do
  read -r _ app _ ks _ _ _ _ owner _ <<< "$row"
  if [[ $owner == cnpg || $owner == tenant ]]; then
    warn "Skipping $app, manual recovery required"
    blocked="$blocked$ks "
  elif ! DR_NO_RESUME=1 "$(dirname "$0")/30-restore-volsync-app.sh" "$app"; then
    blocked="$blocked$ks "
    failed+=("$app")
  fi
done
for ks in $(volsync_ks); do
  if [[ $blocked != *" $ks "* && ${DR_DRY_RUN:-0} != 1 ]]; then
    if ! flux resume ks "$ks"; then
      failed+=("$ks resume")
      continue
    fi
    for row in "${VOLSYNC_APPS[@]}"; do
      read -r _ app _ group _ <<< "$row"
      [[ $group == "$ks" ]] || continue
      DR_NO_RESUME=0 DR_BATCH_FINISH=1 "$(dirname "$0")/30-restore-volsync-app.sh" "$app" || failed+=("$app finish")
    done
  fi
done
if (( ${#failed[@]} )); then
  fatal "Failed: ${failed[*]}"
fi
