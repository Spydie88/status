"""Checks the services from GitHub and updates data.json. Uses only Python's own library.

A service counts as down only after three failed tries in a row, so one hiccup is not an outage.
"""
import concurrent.futures as cf
import json
import ssl
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

KEEP_DAYS = 90
now = datetime.now(timezone.utc)
news = []  # what went down or came back this time, for Discord (tell.py)


def ask(url, tries=3, wait=12):
    """Returns (works, answered at all, milliseconds, why not, body)."""
    why, answered = "", False
    for n in range(tries):
        if n:
            time.sleep(wait)
        start = time.monotonic()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "the-server-status", "Cache-Control": "no-cache"})
            with urllib.request.urlopen(req, timeout=20) as r:
                body = r.read(200_000)
                return True, True, round((time.monotonic() - start) * 1000), "", body
        except urllib.error.HTTPError as e:
            answered = True
            why = {502: "The app isn't answering", 503: "The app isn't answering", 504: "The app is too slow to answer"}.get(e.code, f"Error {e.code}")
        except (urllib.error.URLError, TimeoutError, ConnectionError, ssl.SSLError, OSError) as e:
            reason = str(getattr(e, "reason", e)).lower()
            why = "Too slow to answer" if "timed out" in reason else "Security certificate problem" if "certificate" in reason else "Can't be reached"
    return False, answered, None, why, b""


def record(data, sid, state, ms=None, why=""):
    """state: up, down or unknown. Unknown is shown, but never counted against the uptime."""
    s = data["services"].setdefault(sid, {"days": {}, "incidents": []})
    was = s.get("state")
    s["state"], s["ms"], s["why"] = state, ms, why
    if state != was:
        s["since"] = data["checked"]
    if state != "unknown":
        day = s["days"].setdefault(now.strftime("%Y-%m-%d"), [0, 0])
        day[0] += state == "up"
        day[1] += 1
        last = s["incidents"][0] if s["incidents"] else None
        if state == "down" and not (last and not last.get("end")):
            s["incidents"].insert(0, {"start": data["checked"], "why": why})
            if was:
                news.append({"id": sid, "state": "down", "why": why})
        elif state == "up" and last and not last.get("end"):
            last["end"] = data["checked"]
            news.append({"id": sid, "state": "up", "since": last["start"]})
    oldest = (now - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    s["days"] = {d: v for d, v in s["days"].items() if d > oldest}
    s["incidents"] = [i for i in s["incidents"] if not i.get("end") or i["end"][:10] > oldest][:50]


def main(path):
    config = json.load(open("services.json"))
    try:
        data = json.load(open(path))
    except (OSError, ValueError):
        data = {"services": {}, "started": now.isoformat(timespec="seconds")}
    data["checked"] = now.isoformat(timespec="seconds")

    with cf.ThreadPoolExecutor(12) as pool:
        results = list(pool.map(lambda s: ask(s["url"]), config["services"]))
    for service, (works, _, ms, why, _) in zip(config["services"], results):
        record(data, service["id"], "up" if works else "down", ms, why)

    # The web server is up when any website behind it answers, even with an error page.
    web = any(answered for _, answered, *_ in results)
    record(data, "web", "up" if web else "down", None, "" if web else "Can't be reached")

    # The machines at home are not checked from here. The web server says how they are doing.
    home = {}
    if web:
        ok, _, _, _, body = ask(config["home_file"], tries=2, wait=5)
        try:
            home = json.loads(body) if ok else {}
            if now - datetime.fromisoformat(home["at"]) > timedelta(minutes=20):
                home = {}
        except (ValueError, KeyError, TypeError):
            home = {}
    for machine in config["home_servers"]:
        state = home.get(machine["id"])
        if state in ("up", "down"):
            record(data, machine["id"], state, None, "Not answering" if state == "down" else "")
        elif machine["id"] in data["services"]:
            record(data, machine["id"], "unknown", None, "Can't check right now")

    json.dump(data, open(path, "w"), separators=(",", ":"))
    names = {s["id"]: s["name"] for s in config["services"] + config["home_servers"]}
    json.dump([dict(n, name=names.get(n["id"], "Web server")) for n in news], open("news.json", "w"))
    print({k: (v["state"], v["ms"], v["why"]) for k, v in data["services"].items()})


main(sys.argv[1])
