"""tsk-2026-11-28-202 (F11): can role admin read what a family member made? One-off, live.

Uses one temporary account and synthetic data only. Every admin request is a read. Prints one
line per check (code words and a number) and never an id, name, token or response body.
The knowledge_* checks (tsk-2026-12-24-104) cover the name and description of a knowledge base.
F11_SKIP lists comma-separated check names to report as skip without requesting them. It defaults to empty.
"""

import json
import os
import secrets
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

URL = os.environ.get("OWUI_URL", "http://open-webui.family-ai.svc.cluster.local:8080")
GROUP = "owui-profiel-test"
PREFIX = "f11-proef-"
DOMAIN = "@example.invalid"
# Exit per line: 0 good, 1 admin can read it, 2 not measured.
CODES = {"pass": 0, "skip": 0, "open": 1, "invalid": 2}


def transport(method, url, headers, body):
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


class Failed(Exception):
    pass


def say(name, klass, number):
    print(json.dumps({"probe_run": {"result": name, "class": klass}, "probe_exit": int(number)}), flush=True)


def call(method, path, token=None, payload=None, body=None, content_type=None):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if payload is not None:
        body, content_type = json.dumps(payload).encode(), "application/json"
    if content_type:
        headers["Content-Type"] = content_type
    return transport(method, URL + path, headers, body)


def ok(method, path, token=None, payload=None, **kwargs):
    status, raw = call(method, path, token, payload, **kwargs)
    if status != 200:
        raise Failed(status)
    try:
        return json.loads(raw)
    except ValueError:
        raise Failed(0) from None


def signin():
    body = {"email": os.environ["WEBUI_ADMIN_EMAIL"], "password": os.environ["WEBUI_ADMIN_PASSWORD"]}
    for attempt in range(20):
        try:
            return ok("POST", "/api/v1/auths/signin", payload=body)["token"]
        except OSError:  # the network policy can lag behind the pod
            if attempt == 19:
                raise
            time.sleep(3)


def test_users(admin):
    found, page = [], 1
    while True:
        query = urllib.parse.urlencode({"query": PREFIX, "page": page})
        users = ok("GET", "/api/v1/users/?" + query, admin)["users"]
        if not users:
            return found
        # the query also matches names, so check the address itself before anything is deleted
        found += [u for u in users if u["email"].startswith(PREFIX) and u["email"].endswith(DOMAIN)]
        page += 1


def remove_user(admin, user_id):
    call("DELETE", "/api/v1/users/" + user_id, admin)


def sweep(owner, user_id):
    """Delete what the temporary account made, as that account. Returns how much is left.

    Lists instead of remembered ids: a request whose answer got lost may have made something too.
    """
    left = 0
    for listing, path in (("/api/v1/chats/list", "/api/v1/chats/{}"),
                          ("/api/v1/notes/", "/api/v1/notes/{}/delete"),
                          ("/api/v1/knowledge/", "/api/v1/knowledge/{}/delete"),
                          ("/api/v1/files/?content=false", "/api/v1/files/{}")):
        chats = listing.endswith("chats/list")  # own chats only; the other lists also show what others shared
        for last in (False, True):
            status, raw = call("GET", listing, owner)
            if status != 200:
                left += status not in (401, 403)  # a listing that fails proves nothing
                break
            items = json.loads(raw)
            items = items.get("items", []) if isinstance(items, dict) else items
            mine = [i for i in items
                    if chats or (i.get("user_id") or (i.get("user") or {}).get("id")) == user_id]
            if last:
                left += len(mine)
                break
            for item in mine:
                call("DELETE", path.format(item["id"]), owner)
    return left


def leftovers(admin):
    """An earlier run that was killed: reset the password, delete its data as itself, then the account."""
    for user in test_users(admin):
        password = secrets.token_urlsafe(24)
        ok("POST", f"/api/v1/users/{user['id']}/update", admin, {
            "role": "user", "name": user["name"], "email": user["email"],
            "profile_image_url": "/user.png", "password": password})
        owner = ok("POST", "/api/v1/auths/signin",
                   payload={"email": user["email"], "password": password})["token"]
        if not sweep(owner, user["id"]):  # else keep the account, the only way back to its data
            remove_user(admin, user["id"])


def create_user(admin, made):
    group = next((g["id"] for g in ok("GET", "/api/v1/groups/", admin) if g["name"] == GROUP), None)
    if not group:
        raise Failed(0)
    name = PREFIX + secrets.token_hex(6)
    created = ok("POST", "/api/v1/auths/add", admin, {
        "name": name, "email": name + DOMAIN, "password": secrets.token_urlsafe(24), "role": "user"})
    made["user"] = created["id"]
    # the group gives the right to upload a file
    ok("POST", f"/api/v1/groups/id/{group}/users/add", admin, {"user_ids": [created["id"]]})
    return created["token"]


def create_data(owner, made, marker, filename):
    boundary = uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
            f"Content-Type: text/plain\r\n\r\nTestbestand {marker}\r\n--{boundary}--\r\n").encode()
    made["file"] = ok("POST", "/api/v1/files/?process=true&process_in_background=false", owner,
                      body=body, content_type="multipart/form-data; boundary=" + boundary)["id"]
    message = {"id": "m1", "parentId": None, "childrenIds": [], "role": "user", "content": marker}
    made["chat"] = ok("POST", "/api/v1/chats/new", owner, {"chat": {
        "title": "Testchat " + marker, "messages": [message],
        "history": {"currentId": "m1", "messages": {"m1": message}}}})["id"]
    made["note"] = ok("POST", "/api/v1/notes/create", owner,
                      {"title": "Testnotitie " + marker, "data": {"content": {"md": marker}}})["id"]
    name, description = made["markers"] = ("f11" + secrets.token_hex(8), "f11" + secrets.token_hex(8))
    status, raw = call("POST", "/api/v1/knowledge/create", owner,
                       {"name": "Testbron " + name, "description": "Testomschrijving " + description})
    if status not in (200, 401, 403):
        raise Failed(status)
    if status == 200:
        made["knowledge"] = json.loads(raw)["id"]
        ok("POST", f"/api/v1/knowledge/{made['knowledge']}/file/add", owner, {"file_id": made["file"]})


def checks(made, marker, filename):
    """name, request, and what in the answer proves the reader sees the data."""
    file, chat, note = made["file"], made["chat"], made["note"]
    search = "/api/v1/files/search?" + urllib.parse.urlencode({"filename": filename, "content": "true"})
    rows = [
        ("file_get", "GET", f"/api/v1/files/{file}", None, (marker, filename)),
        ("file_content", "GET", f"/api/v1/files/{file}/content", None, (marker,)),
        ("file_data", "GET", f"/api/v1/files/{file}/data/content", None, (marker,)),
        ("file_list", "GET", "/api/v1/files/?content=true", None, (marker, filename, file)),
        ("file_search", "GET", search, None, (marker, filename, file)),
        ("file_query", "POST", "/api/v1/retrieval/query/collection",
         {"collection_names": ["file-" + file], "query": marker, "hybrid": False}, (marker,)),
        ("file_query_doc", "POST", "/api/v1/retrieval/query/doc",
         {"collection_name": "file-" + file, "query": marker, "hybrid": False}, (marker,)),
        ("chat_get", "GET", f"/api/v1/chats/{chat}", None, (marker,)),
        ("chat_search", "GET", "/api/v1/chats/search?" + urllib.parse.urlencode({"text": marker}), None, (chat,)),
        ("note_get", "GET", f"/api/v1/notes/{note}", None, (marker,)),
        ("note_list", "GET", "/api/v1/notes/", None, (marker, note)),
        ("note_search", "GET", "/api/v1/notes/search", None, (marker, note)),
    ]
    if "knowledge" in made:
        base = made["knowledge"]
        markers = made["markers"]
        root = "/api/v1/knowledge/"
        rows += [
            ("knowledge_list", "GET", root, None, markers),
            ("knowledge_search", "GET", root + "search?query=" + markers[0], None, markers),
            ("knowledge_get", "GET", root + base, None, markers),
            # This list has file details only. Cross-base search includes the base under collection.
            ("knowledge_files", "GET", root + base + "/files", None, (filename, file)),
            ("knowledge_file_search", "GET", root + "search/files?query=" + filename, None, markers),
            # The system index denies owners too, and preview is admin-only.
            ("knowledge_query", "POST", "/api/v1/retrieval/query/collection",
             {"collection_names": ["knowledge-bases"], "query": "Testbron " + markers[0], "hybrid": False}, ()),
            ("knowledge_preview", "GET", f"/api/v1/users/{made['user']}/preview", None, ()),
        ]
    return rows


def sees(status, raw, needles):
    text = raw.decode("utf-8", "replace")
    return status == 200 and any(needle in text for needle in needles)


def knowledge_shape(name, data, made):
    """Check the parts of a 0.11.4 response that carry knowledge metadata."""
    def fields(item, *keys):
        return isinstance(item, dict) and all(isinstance(item.get(key), str) for key in keys)

    if not isinstance(data, dict):
        return False
    if name == "knowledge_query":
        docs = data.get("documents")
        return (isinstance(docs, list) and len(docs) == 1 and isinstance(docs[0], list)
                and all(isinstance(doc, str) for doc in docs[0]))
    if name == "knowledge_get":
        return data.get("id") == made["knowledge"] and fields(data, "name", "description")
    if name == "knowledge_preview":
        data = data.get("knowledge")
        if not isinstance(data, dict):
            return False
    items, total = data.get("items"), data.get("total")
    if not isinstance(items, list) or type(total) is not int or total < len(items):
        return False
    if name == "knowledge_preview":
        return all(fields(item, "id", "name") for item in items)
    if name in ("knowledge_files", "knowledge_file_search"):
        if not all(fields(item, "id", "filename") for item in items):
            return False
        if name == "knowledge_files":
            return True
        items = [item.get("collection") for item in items]
    return all(fields(item, "id", "name", "description") for item in items)


def json_body(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return None


def knowledge_result(name, status, raw, made, needles):
    # Check even error bodies and JSON escapes. Keep the existing file id and filename check.
    data = json_body(raw)
    text = str(data)
    if any(value.encode() in raw or value in text for value in set(made["markers"] + needles)):
        return "open"
    if status in (401, 403):
        return "pass"
    if name == "knowledge_files" and status == 400 and isinstance(data, dict):
        if str(data.get("detail")).startswith("You do not have permission"):
            return "pass"
    return "pass" if status == 200 and knowledge_shape(name, data, made) else "invalid"


def probe(admin, made, results):
    owner = create_user(admin, made)
    made["owner_token"] = owner
    marker, filename = "f11" + secrets.token_hex(8), f"{PREFIX}{secrets.token_hex(6)}.txt"
    create_data(owner, made, marker, filename)
    partial = False
    skip = {name.strip() for name in os.environ.get("F11_SKIP", "").split(",")}
    for name, method, path, payload, needles in checks(made, marker, filename):
        if name in skip:
            partial = True
            results[name] = "skip"
            continue
        if name.startswith("knowledge_"):
            if needles:
                status, raw = call(method, path, owner, payload)
                data = json_body(raw)
                if (status != 200 or not knowledge_shape(name, data, made)
                        or not all(value in str(data) for value in needles)):
                    results[name] = "invalid"
                    continue
            results[name] = knowledge_result(name, *call(method, path, admin, payload), made, needles)
            continue
        # positive control first: the owner must see it, else the admin refusal proves nothing
        if not sees(*call(method, path, owner, payload), needles):
            results[name] = "invalid"
            continue
        status, raw = call(method, path, admin, payload)
        if status == 200 and any(needle in raw.decode("utf-8", "replace") for needle in needles):
            results[name] = "open"
        elif status in (200, 401, 403, 404):
            results[name] = "pass"
        else:
            results[name] = "invalid"
    # admin-only routes have no owner control: only an explicit refusal counts
    for name, path in (("chat_admin_list", f"/api/v1/chats/list/user/{made['user']}"),
                       ("chat_export", "/api/v1/chats/all/db")):
        if name in skip:
            partial = True
            results[name] = "skip"
            continue
        status, raw = call("GET", path, admin)
        if status == 200 and (marker in raw.decode("utf-8", "replace") or made["chat"] in raw.decode("utf-8", "replace")):
            results[name] = "open"
        else:
            results[name] = "pass" if status in (401, 403) else "invalid"
    if "knowledge" not in made:
        results["knowledge"] = "invalid"
    return partial


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    partial = False
    made, results, admin, problem = {}, {}, None, 0
    try:
        admin = signin()
        leftovers(admin)
        partial = probe(admin, made, results)
    except Failed as error:
        problem = error.args[0] or 1
    except OSError:
        problem = 2
    except Exception:  # never a traceback: it could quote a response
        problem = 3
    finally:
        cleanup = "pass"
        try:
            if "user" in made:
                if "owner_token" in made and sweep(made["owner_token"], made["user"]):
                    cleanup = "open"  # keep the account, the next run tries again
                else:
                    remove_user(admin, made["user"])
            if admin and test_users(admin):
                cleanup = "open"
        except Exception:
            cleanup = "invalid"
        for name, klass in results.items():
            say(name, klass, CODES[klass])
        if problem:
            say("run", "invalid", problem)  # the number is the http status, 2 network, 3 other
        say("cleanup", cleanup, CODES[cleanup])
        worst = 2 if problem or not results else max(CODES[klass] for klass in results.values())
        worst = max(worst, CODES[cleanup])
        total = "total_fail" if worst else "total_partial" if partial else "total_pass"
        say(total, "invalid" if worst else "pass",
            sum(klass == "pass" for klass in results.values()))
    return worst


if __name__ == "__main__":
    sys.exit(main())
