# tsk-2026-11-13-108: one synthetic turn on profile 4 after Hermes 0.23.6. Fixed neutral question, one POST, no retry.
# Output is booleans, counts, seconds and fixed words only, in the probe_run shape the family log filter lets
# through. Never the answer, the question, the key, a URL or an exception message.
import json, os, socket, sys, time, urllib.error, urllib.parse, urllib.request

QUESTION = "Hoeveel is zeven keer acht? Antwoord alleen met het getal in cijfers."
MARKER = "56"


def say(name, klass, number=0):
    print(json.dumps({"probe_run": {"result": name, "class": klass}, "probe_exit": int(number)}), flush=True)


def yes(name, value):
    say(name, "yes" if value else "no")


def reachable(url, wait):
    """TCP only, so a network rule that is not active yet does not cost the single turn."""
    target = urllib.parse.urlsplit(url)
    end = time.monotonic() + wait
    while True:
        try:
            socket.create_connection((target.hostname, target.port), timeout=5).close()
            return True
        except OSError:
            if time.monotonic() >= end:
                return False
            time.sleep(2)


def turn(url, model, key, timeout):
    body = json.dumps({"model": model, "stream": False,
                       "messages": [{"role": "user", "content": QUESTION}]}).encode()
    request = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + key})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    status, answer = 0, ""
    try:
        with opener.open(request, timeout=timeout) as response:
            status = response.status
            answer = json.load(response)["choices"][0]["message"]["content"] or ""
        error = "none" if isinstance(answer, str) else "bad_response"
    except urllib.error.HTTPError as exc:
        status, error = exc.code, "http_error"
    except TimeoutError:
        error = "timeout"
    except OSError:  # includes URLError
        error = "connection"
    except Exception:  # anything about the body; a message could quote the answer
        error = "bad_response"
    return status, answer if isinstance(answer, str) else "", error


def main(url, model, key, timeout=300, wait=60):
    started = time.monotonic()
    status, answer, error = 0, "", "none"
    up = bool(key) and reachable(url, wait)
    if not key:
        error = "no_key"
    elif not up:
        error = "unreachable"
    else:
        status, answer, error = turn(url, model, key, timeout)
    green = error == "none" and status == 200 and MARKER in answer
    yes("gateway_reachable", up)
    say("http_status", "count", status)
    yes("status_is_200", status == 200)
    yes("answer_nonempty", answer.strip())
    yes("marker_found", MARKER in answer)
    say("answer_chars", "count", len(answer))
    say("seconds", "count", time.monotonic() - started)
    say("error_kind", error)
    say("test_turn", "green" if green else "red", 0 if green else 1)
    return 0 if green else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2], os.environ.get("API_SERVER_KEY", "")))
