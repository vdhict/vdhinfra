#!/usr/bin/env python3
"""dispatcharr-refresh (tsk-2026-10-25-008): the nightly, guarded refresh of the channel list.

The provider sometimes answers with a partial list and Dispatcharr then deletes
the other channels (seen 2026-12-22; no guard in 0.35.0). Dispatcharr's own
refresh timer is therefore off and this job refreshes:

  1. nobody watching (Dispatcharr stats and the provider's active connections)
  2. count at the provider (lists only, never a stream); at most MAX_DROP
     fewer than the last good state
  3. a second count a few minutes later shows the same picture
  4. pin the number of every channel (ChannelOverride), back up, apply the
     group rules, refresh
  5. read back; on loss refresh once more, else restore the backup made in 4

A skipped night exits 0; the third skip in a row and any loss exit 1, which the
existing KubeJobFailed rule turns into a silent card and a line in the morning
summary.

Films and series (VOD_CATEGORIES, main account only): 0.35.0 queues a VOD
import after every live refresh and deletes whatever a partial answer leaves
out. So VOD is switched off during the live refresh and, when both counts of
films and series are good, imported after it with its own backup, read-back and
restore. VOD is left off after the import, so no other refresh (manual, or the
bootstrap's) imports it unchecked; what was imported stays visible. A night with a bad VOD count leaves the films as they are and counts
toward its own three.

Per subscription (M3U account): every active Xtream account is counted, judged,
skipped and refreshed on its own, with its own last good state, so a partial
list of one does not touch another. The account's address and login come from
Dispatcharr itself (admins get them back), so this job holds no provider secret.

LOGGING RULE: as bootstrap.py, step names, status codes, counts and booleans only.
"""

import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

import bootstrap as boot

STATE_KEY = "pka_refresh_state"
MAX_DROP = 0.10      # share fewer than the last good state that stops the run
AGREE = 0.01         # largest difference between the two counts
SKIP_ALERT = 3       # consecutive skipped nights that need attention
KEEP_BACKUPS = 4
PAGE = 500
USER_AGENT = "TiviMate/5.16 (Android 12)"


class Skip(Exception):
    """This night is skipped; nothing was refreshed. The message is a reason code."""


# The steps that tell how the night went; they end up in the pod's termination message.
SUMMARY_STEPS = ("count.second", "vod.count", "skipped", "retry", "step-error", "refresh.done",
                 "readback", "vod.readback", "vod.skipped", "loss", "done", "FAILED")
_summary = []


def screened(value):
    """The rule of boot.log, for the summary. Not in bootstrap.py: a change there re-runs the bootstrap Job."""
    if isinstance(value, (bool, int)) or value is None:
        return value
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,40}", value):
        return value
    return "<redacted>"


def log(step, **fields):
    if step in SUMMARY_STEPS:
        _summary.append(dict({key: screened(value) for key, value in fields.items()}, step=step))
    boot.log(step, **fields)


def write_summary():
    """The run in numbers, readable from the pod's status where the job log is not.
    Same rule as the log: step names, status codes, counts and booleans only."""
    rows = list(_summary)
    while rows and len(json.dumps(rows, separators=(",", ":"))) > 4000:  # Kubernetes keeps 4096 bytes
        rows.pop(0)
    try:
        with open(os.environ.get("TERMINATION_LOG") or "/dev/termination-log", "w") as out:
            json.dump(rows, out, separators=(",", ":"))
    except OSError:
        pass  # the summary never changes the outcome of a run


def seconds(name, default):
    return float(os.environ.get(name, "") or default)


# ---------- provider (lists only) ----------

def provider_get(acc, action):
    query = {"username": acc.get("username") or "", "password": acc.get("password") or ""}
    if action:
        query["action"] = action
    url = str(acc.get("server_url") or "").strip().rstrip("/") + "/player_api.php?" + urllib.parse.urlencode(query)
    if not url.startswith(("http://", "https://")):
        raise Skip("provider-url")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            return json.loads(response.read())
    except Exception as err:  # noqa: BLE001 - class name only (messages can hold the URL)
        log("count.provider-error", error=type(err).__name__)
        raise Skip("provider-unreachable") from None


def vod_pattern(acc):
    spec = os.environ.get("VOD_CATEGORIES", "").strip()
    return re.compile(spec) if spec and acc.get("name") == boot.ACCOUNT_NAME else None


def vod_count(acc, pattern):
    """Films and series in the chosen categories; None when a list could not be read."""
    out = {}
    try:
        for key, categories, items in (("movies", "get_vod_categories", "get_vod_streams"),
                                       ("series", "get_series_categories", "get_series")):
            names = provider_get(acc, categories)
            rows = provider_get(acc, items)
            if not isinstance(names, list) or not isinstance(rows, list):
                return None
            chosen = {str(c.get("category_id")) for c in names if pattern.search(str(c.get("category_name", "")))}
            out[key] = sum(1 for r in rows if str(r.get("category_id")) in chosen)
    except Skip:
        return None
    return out


def vod_good(first, second, state):
    """Both counts read, alike, something to import, and no large drop since the last good night."""
    if not first or not second:
        return False
    for key in ("movies", "series"):
        base = state.get(key) or 0
        if not second[key] or second[key] < (1 - MAX_DROP) * base:
            return False
        if abs(second[key] - first[key]) > AGREE * max(first[key], 1):
            return False
    return True


def set_vod(token, acc_id, on):
    body = {"enable_vod": on}
    if on:
        body.update(auto_enable_new_groups_vod=False, auto_enable_new_groups_series=False)
    status, _ = boot.api("PATCH", f"/api/m3u/accounts/{acc_id}/", body, token=token, timeout=120)
    log("vod.switch", status=status, on=on)
    if status != 200:
        raise boot.StepError("vod.switch")


def vod_totals(token):
    return {key: int(get(token, f"/api/vod/{key}/?page=1&page_size=1", "vod.totals")["count"])
            for key in ("movies", "series")}


def vod_wait():
    """Dispatcharr reports no end of a VOD import: wait until both totals stand still."""
    time.sleep(seconds("VOD_SETTLE", 300))
    deadline = time.time() + seconds("VOD_TIMEOUT", 900)
    last, same = None, 0
    while time.time() < deadline:
        now = vod_totals(login())
        same = same + 1 if now == last else 0
        if same >= 6:
            return now
        last = now
        time.sleep(seconds("POLL_SECONDS", 10))
    raise boot.StepError("vod.wait")


def vod_select(token, acc_id, pattern):
    """Enable exactly the chosen categories. True when something changed."""
    changes, total = [], 0
    for category in boot.as_list(get(token, "/api/vod/categories/?page_size=5000", "vod.categories")):
        for rel in category.get("m3u_accounts") or []:
            if rel.get("m3u_account") != acc_id:
                continue
            on = bool(pattern.search(category.get("name", "")))
            total += on
            if bool(rel.get("enabled")) != on:
                changes.append({"id": category["id"], "enabled": on,
                                "custom_properties": rel.get("custom_properties") or {}})
    log("vod.categories", chosen=total, changes=len(changes))
    if changes:
        status, _ = boot.api("PATCH", f"/api/m3u/accounts/{acc_id}/group-settings/",
                             {"category_settings": changes}, token=token, timeout=180)
        if status != 200:
            raise boot.StepError("vod.categories")
    return bool(changes)


def vod_import(acc_id, pattern):
    """Switching VOD on starts an import. A new category appears first and is chosen for a second one."""
    set_vod(login(), acc_id, False)
    set_vod(login(), acc_id, True)
    totals = vod_wait()
    if vod_select(login(), acc_id, pattern):
        status, _ = boot.api("POST", f"/api/m3u/accounts/{acc_id}/refresh-vod/", {}, token=login())
        log("vod.refresh", status=status)
        if status != 202:
            raise boot.StepError("vod.refresh")
        totals = vod_wait()
    return totals


def vod_run(acc, pattern, count):
    """Films and series, after a good live refresh. Returns 1 after a loss, else 0."""
    acc_id = acc["id"]
    name = backup(login())
    before = vod_totals(login())
    nobody_watching(login(), {"active": active_connections(provider_get(acc, None))})
    try:
        after = vod_import(acc_id, pattern)
        # nothing at all after counting films at the provider is a failed import, also on the first night
        bad = any(not after[k] or after[k] < (1 - MAX_DROP) * before[k] for k in before)
        log("vod.readback", movies=after["movies"], series=after["series"],
            movies_before=before["movies"], series_before=before["series"], loss=bad)
    except Exception as err:  # noqa: BLE001 - an import that did not finish is judged as a loss
        log("vod.failed", error=type(err).__name__)
        bad = True
    if not bad:
        set_vod(login(), acc_id, False)
        return 0
    whole = False
    try:
        restore(login(), name)
        whole = vod_totals(login()) == before
        set_vod(login(), acc_id, False)
    except Exception as err:  # noqa: BLE001
        log("restore.failed", error=type(err).__name__)
    log("vod.loss", restored=whole, expected=count["movies"])
    return 1


def active_connections(info):
    """Streams the subscription has open at the provider now, by any route. Unreadable counts as watching."""
    user = info.get("user_info") if isinstance(info, dict) else None
    if not isinstance(user, dict) or str(user.get("auth")) != "1":
        raise Skip("provider-login")
    try:
        return int(user.get("active_cons") or 0)
    except (TypeError, ValueError):
        return 1


def provider_count(acc, rules):
    info = provider_get(acc, None)
    active_connections(info)  # also the login check
    categories = provider_get(acc, "get_live_categories")
    streams = provider_get(acc, "get_live_streams")
    if not isinstance(categories, list) or not isinstance(streams, list):
        raise Skip("provider-answer")
    chosen = {str(c.get("category_id")) for c in categories
              if not rules or any(r[1].search(str(c.get("category_name", ""))) for r in rules)}
    wanted = sum(1 for s in streams if str(s.get("category_id")) in chosen)
    return {"total": len(streams), "wanted": wanted, "active": active_connections(info)}


# ---------- Dispatcharr ----------

def get(token, path, step, timeout=180):
    status, data = boot.api("GET", path, token=token, timeout=timeout)
    if status != 200 or data is None:
        log(step, status=status)
        raise boot.StepError(step)
    return data


def viewers(token):
    stats = get(token, "/proxy/stats/", "stats")
    return (int(stats["live"]["count"]) + int(stats["vod"]["total_connections"])
            + int(stats["catchup"]["total_connections"]))


def nobody_watching(token, count=None):
    local = viewers(token)
    remote = count["active"] if count else 0
    log("viewers", dispatcharr=local, provider=remote)
    if local or remote:
        raise Skip("watching")


def account(token, acc_id):
    return get(token, f"/api/m3u/accounts/{acc_id}/", "account")


def subscriptions(token):
    ids = sorted(a["id"] for a in boot.as_list(get(token, "/api/m3u/accounts/", "account"))
                 if a.get("account_type") == "XC" and a.get("is_active"))
    if not ids:
        raise boot.StepError("account")
    return [account(token, i) for i in ids]


def channels(token, acc_id=None):
    """id -> (effective number, group id, pinned, auto created); of one account, or all."""
    out = {}
    for c in boot.as_list(get(token, "/api/channels/channels/", "channels", timeout=300)):
        if acc_id is not None and c.get("auto_created_by") != acc_id:
            continue
        override = c.get("override") or {}
        pin = override.get("channel_number")
        out[c["id"]] = (c.get("channel_number") if pin is None else pin, c.get("channel_group_id"),
                        pin is not None, bool(c.get("auto_created")))
    return out


def groups_of(rows):
    return len({row[1] for row in rows.values()})


def pin_numbers(token, rows):
    """A channel keeps its number for good: auto sync renumbers only unpinned values."""
    todo = [{"id": i, "override": {"channel_number": row[0]}}
            for i, row in rows.items() if row[3] and not row[2] and row[0] is not None]
    for at in range(0, len(todo), PAGE):
        status, _ = boot.api("PATCH", "/api/channels/channels/edit/bulk/", todo[at:at + PAGE],
                             token=token, timeout=300)
        if status != 200:
            log("pin", status=status, done=at)
            raise boot.StepError("pin")
    log("pin", pinned=len(todo), channels=len(rows))


def state_read(token):
    """{account id: {total, wanted, skips}}"""
    row = boot.setting_row(token, STATE_KEY)
    value = dict(row["value"]) if row and isinstance(row.get("value"), dict) else {}
    return value


def state_write(token, value):
    row = boot.setting_row(token, STATE_KEY)
    if row:
        status, _ = boot.api("PATCH", f"/api/core/settings/{row['id']}/", {"value": value}, token=token)
    else:
        status, _ = boot.api("POST", "/api/core/settings/",
                             {"key": STATE_KEY, "name": "Nightly refresh state", "value": value}, token=token)
    log("state", status=status, accounts=len(value))
    if status not in (200, 201):
        raise boot.StepError("state")


def task_wait(token, path, step):
    deadline = time.time() + seconds("TASK_TIMEOUT", 900)
    while time.time() < deadline:
        try:
            status, data = boot.api("GET", path, token=token, timeout=60)
        except boot.StepError:
            status, data = 0, None
        state = data.get("state") if isinstance(data, dict) else None
        if state == "completed":
            return data.get("result") or {}
        if state == "failed":
            break
        time.sleep(seconds("POLL_SECONDS", 10))
    log(step, ok=False)
    raise boot.StepError(step)


def backup(token):
    status, data = boot.api("POST", "/api/backups/create/", {}, token=token)
    if status != 202 or not isinstance(data, dict):
        raise boot.StepError("backup")
    name = task_wait(token, f"/api/backups/status/{data['task_id']}/", "backup").get("filename")
    if not name:
        raise boot.StepError("backup")
    listed = [b.get("name") for b in boot.as_list(get(token, "/api/backups/", "backup-list"))]
    if name not in listed:
        raise boot.StepError("backup-list")
    old = [n for n in sorted(listed, reverse=True) if n != name][KEEP_BACKUPS - 1:]
    for item in old:
        boot.api("DELETE", f"/api/backups/{urllib.parse.quote(item)}/delete/", token=token)
    log("backup", ok=True, removed=len(old))
    return name


def restore(token, name):
    status, data = boot.api("POST", f"/api/backups/{urllib.parse.quote(name)}/restore/", {}, token=token)
    log("restore.start", status=status)
    if status != 202 or not isinstance(data, dict):
        raise boot.StepError("restore")
    query = urllib.parse.urlencode({"token": data["task_token"]})
    task_wait(token, f"/api/backups/status/{data['task_id']}/?{query}", "restore")


def apply_groups(token, spec):
    """bootstrap step 7 without its own refresh: the caller refreshes, once."""
    real = boot.api

    def no_refresh(method, path, *args, **kwargs):
        if path.startswith("/api/m3u/refresh/"):
            return 202, None
        return real(method, path, *args, **kwargs)

    boot.api = no_refresh
    try:
        boot.step_groups(token, spec)
    finally:
        boot.api = real


def refresh(token, acc_id):
    """Start one refresh and wait for its end. True: success; False: it failed or never started;
    None: still running or unknown when the time was up. A read that fails while waiting is retried."""
    before = account(token, acc_id)
    status, _ = boot.api("POST", f"/api/m3u/refresh/{before['id']}/", {}, token=token)
    log("refresh.start", status=status)
    if status not in (200, 202):
        return False
    deadline = time.time() + seconds("REFRESH_TIMEOUT", 3600)
    busy = False
    while time.time() < deadline:
        time.sleep(seconds("POLL_SECONDS", 10))
        try:
            now = account(login(), acc_id)
        except Exception as err:  # noqa: BLE001 - the refresh runs on; ask again
            log("refresh.poll", error=type(err).__name__)
            continue
        state = now.get("status")
        if state in ("fetching", "parsing"):
            busy = True
            continue
        changed = (now.get("updated_at") != before.get("updated_at")
                   or now.get("last_message") != before.get("last_message"))
        if state == "success" and changed:
            log("refresh.done", ok=True)
            return True
        if state == "error" and (busy or changed):
            log("refresh.done", ok=False)
            return False
    log("refresh.done", ok=False, timeout=True)
    return None


def lost(token, before, wanted, acc_id):
    after = channels(token, acc_id)
    kept = [i for i in before if i in after]
    moved = sum(1 for i in kept if after[i][0] != before[i][0])
    floor = (1 - MAX_DROP) * min(len(before), wanted)
    bad = (len(after) < floor or len(kept) < floor
           or groups_of(after) < (1 - MAX_DROP) * groups_of(before))
    log("readback", channels=len(after), before=len(before), kept=len(kept), moved=moved,
        groups=groups_of(after), groups_before=groups_of(before), loss=bad)
    return bad, after


# ---------- the run ----------

def read_back(before, wanted, acc_id):
    """lost(), patient with a Dispatcharr that answers badly for a moment."""
    for attempt in range(5):
        try:
            return lost(login(), before, wanted, acc_id)
        except Exception as err:  # noqa: BLE001
            log("readback.error", error=type(err).__name__, attempt=attempt + 1)
            if attempt == 4:
                raise
            time.sleep(seconds("POLL_SECONDS", 10) * 3)


def good(count, base_wanted, base_total):
    floor = 1 - MAX_DROP
    return count["wanted"] >= floor * base_wanted and count["total"] >= floor * base_total


def checked_count(token, acc, rules, state, have, which):
    count = provider_count(acc, rules)
    base_wanted = state.get("wanted") or have
    base_total = state.get("total") or have
    log(f"count.{which}", total=count["total"], wanted=count["wanted"],
        base_total=base_total, base_wanted=base_wanted)
    if not good(count, base_wanted, base_total):
        raise Skip("fewer-at-provider")
    nobody_watching(token, count)
    return count


def run(token, acc, spec, state):
    """One subscription. Returns (exit code, counts). Raises Skip while nothing has been refreshed."""
    rules = boot.group_rules(spec)
    acc_id = acc["id"]
    if account(token, acc_id).get("status") in ("fetching", "parsing"):
        raise Skip("busy")
    nobody_watching(token)
    have = len(channels(token, acc_id))
    if not have:
        raise Skip("no-channels")
    first = checked_count(token, acc, rules, state, have, "first")
    pattern = vod_pattern(acc)
    vod_first = vod_count(acc, pattern) if pattern else None
    time.sleep(seconds("SECOND_COUNT_WAIT", 300))
    token = login()
    second = checked_count(token, acc, rules, state, have, "second")
    for key in ("total", "wanted"):
        if abs(second[key] - first[key]) > AGREE * max(first[key], 1):
            raise Skip("counts-differ")
    vod_second = vod_count(acc, pattern) if pattern else None
    vod_ok = bool(pattern) and vod_good(vod_first, vod_second, state)
    if pattern:
        counted = vod_second or {}
        log("vod.count", movies=counted.get("movies"), series=counted.get("series"),
            base_movies=state.get("movies"), base_series=state.get("series"), ok=vod_ok)

    before = channels(token, acc_id)
    pin_numbers(token, before)
    name = backup(token)
    # ask the provider again: a television that plays straight from the provider never shows up in Dispatcharr
    nobody_watching(token, {"active": active_connections(provider_get(acc, None))})
    if acc.get("name") == boot.ACCOUNT_NAME:  # the group choice belongs to the bootstrap's account
        apply_groups(token, spec)

    if pattern:
        set_vod(login(), acc_id, False)  # a live refresh would import VOD unchecked
    # From here on nothing is a "skipped night": whatever cannot be verified counts as a loss.
    try:
        ok = refresh(login(), acc_id)
        bad, after = read_back(before, second["wanted"], acc_id)
    except Exception as err:  # noqa: BLE001
        log("refresh.unverified", error=type(err).__name__)
        ok, bad, after = False, True, None
    if not bad:
        if ok is False:
            raise Skip("refresh-failed")  # Dispatcharr kept the lineup
        try:
            pin_numbers(login(), after)
        except Exception as err:  # noqa: BLE001 - the list is whole, the new numbers are not pinned yet
            log("pin.failed", error=type(err).__name__)
            return 1, second
        if ok is None:
            return 1, None  # it may still delete: somebody has to look
        if not pattern:
            return 0, second
        if not vod_ok:
            state["vod_skips"] = int(state.get("vod_skips", 0)) + 1
            log("vod.skipped", skips=state["vod_skips"])
            return (1 if state["vod_skips"] >= SKIP_ALERT else 0), second
        try:
            code = vod_run(acc, pattern, vod_second)
        except Exception as err:  # noqa: BLE001 - nothing was imported yet (backup, totals or viewer check)
            state["vod_skips"] = int(state.get("vod_skips", 0)) + 1
            log("vod.skipped", error=type(err).__name__, skips=state["vod_skips"])
            return (1 if state["vod_skips"] >= SKIP_ALERT else 0), second
        state["vod_skips"] = 0
        return code, second if code else dict(second, **vod_second)

    return repair(acc, rules, state, before, name), None


def restored(acc_id, before, name):
    """Put the copy of before the refresh back. True when the lineup is whole again."""
    try:
        restore(login(), name)
        return not read_back(before, len(before), acc_id)[0]
    except Exception as err:  # noqa: BLE001 - whatever fails here, the fallback is a refresh
        log("restore.failed", error=type(err).__name__)
        return False


def repair(acc, rules, state, before, name):
    """After a loss. The copy first: a refresh alone recreates the deleted channels under new ids, which
    drops them from the favourites on the television. Then refresh once more, and if that loses again, the
    copy again. Returns the exit code, always 1: a loss is reported."""
    acc_id = acc["id"]
    log("loss", attempt=1)
    whole = restored(acc_id, before, name)
    try:
        again = checked_count(login(), acc, rules, state, len(before), "retry")
        if vod_pattern(acc):
            set_vod(login(), acc_id, False)  # the copy may have switched it on again
        refresh(login(), acc_id)
        bad, after = read_back(before, again["wanted"], acc_id)
        if not bad:
            pin_numbers(login(), after)
    except Skip as why:  # no retry: the copy stays
        log("retry", skipped=True, reason=str(why))
        log("loss", repaired="copy" if whole else "no", ok=whole)
        return 1
    except Exception as why:  # noqa: BLE001 - a retry that cannot be verified is undone below
        log("retry", failed=True, error=type(why).__name__)
        bad = True
    if not bad:
        log("loss", repaired="refresh", ok=True)
        return 1
    whole = restored(acc_id, before, name)
    log("loss", repaired="copy" if whole else "no", ok=whole)
    return 1


_token = {"value": None, "at": 0.0}


def login():
    """An access token younger than 4 minutes. It lives 30, one refresh takes up to 25, and Dispatcharr
    allows only 3 logins a minute."""
    if _token["value"] and time.time() - _token["at"] < 240:
        return _token["value"]
    for attempt in range(3):
        try:
            value = boot.step_login(boot.env("DISPATCHARR_ADMIN_USER"), boot.env("DISPATCHARR_ADMIN_PASS"))
        except boot.StepError:
            if attempt == 2:
                raise
            time.sleep(seconds("LOGIN_RETRY_SECONDS", 65))
            continue
        _token.update(value=value, at=time.time())
        return value


def main():
    spec = os.environ.get("CHANNEL_GROUPS", "").strip()
    accounts = subscriptions(login())
    code = 0
    for number, acc in enumerate(accounts, 1):
        token = login()
        entry = dict(state_read(token).get(str(acc["id"])) or {})
        log("account", number=number, of=len(accounts))
        try:
            result, count = run(token, acc, spec, entry)
        except (Skip, boot.StepError) as why:
            if isinstance(why, boot.StepError):
                log("step-error", failed_step=str(why)[:40])
            entry["skips"] = int(entry.get("skips", 0)) + 1
            log("skipped", reason=str(why)[:40], skips=entry["skips"])
            result = 1 if entry["skips"] >= SKIP_ALERT else 0
        else:
            entry["skips"] = 0
            if count:
                entry.update({k: v for k, v in count.items() if k != "active"})
        token = login()
        state = state_read(token)  # read again: a restore puts the stored state back
        state[str(acc["id"])] = entry
        state_write(token, state)
        code = max(code, result)
    log("done", ok=code == 0)
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except boot.StepError as err:
        log("FAILED", failed_step=str(err)[:40])
        sys.exit(1)
    except Exception as err:  # noqa: BLE001 - class name only, no message, no traceback
        log("FAILED", error=type(err).__name__)
        sys.exit(1)
    finally:
        write_summary()
