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
seen = set()  # how the addresses failed: "refused" means something at home is on and says no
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
            # Cloudflare stands in front of most addresses and answers by itself with 520 to 530 when nothing at home does.
            answered = answered or not 520 <= e.code <= 530
            seen.add("refused" if e.code == 521 else "dark" if e.code >= 522 else "home")
            why = "Can't be reached" if 520 <= e.code <= 530 else {502: "The app isn't answering", 503: "The app isn't answering", 504: "The app is too slow to answer"}.get(e.code, f"Error {e.code}")
        except (urllib.error.URLError, TimeoutError, ConnectionError, ssl.SSLError, OSError) as e:
            reason = str(getattr(e, "reason", e)).lower()
            seen.add("refused" if "refused" in reason or "reset" in reason else "dark")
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


def cause(last):
    """Why nothing at home answers, from what the house said last and from how it's silent now. (word, sentence)"""
    old = not last or now - datetime.fromisoformat(last["at"]) > timedelta(hours=3)
    if not old and last.get("restarting"):
        return "Restarting", "The web server is restarting. It takes about 10 minutes."
    if "refused" in seen:
        return "The web server isn't answering", "The power and internet at home are on, but the web server isn't answering."
    if not old and last.get("power") == "battery":
        return "Power outage", "The power went out at home, and the batteries have run out or the internet went with it."
    if not old and last.get("power") == "on":
        return "Internet outage", "It looks like the internet is out at home. The power was on at the last check, and everything there has a battery."
    return "Power or internet outage", "The power or the internet is out at home."


def at_home(data, web):
    """Keeps what the house says about its power while it can, and works out what happened when it can't."""
    if not web:
        # Once a reason is found it stays for the whole outage, because what the house said last only gets older.
        out = data.get("out") or {"start": data["checked"]}
        if not out.get("word"):
            out["word"], out["note"] = cause(data.get("home"))
        data["out"], data["note"] = out, out["note"]
        return out["word"]
    data.pop("note", None)
    said = {}
    try:
        ok, *_, body = ask("https://theserver.spydie.net/health/all", tries=2, wait=5)
        said = json.loads(body) if ok else {}
    except ValueError:
        pass
    out, was = data.pop("out", None), (data.get("home") or {}).get("power")
    if out and said.get("booted") and data["services"].get("web", {}).get("incidents"):
        # Back again. A web server that kept running the whole time never lost its power, so it was the internet.
        kept = said["booted"] < datetime.fromisoformat(out["start"]).timestamp() - 900
        word = out["word"]
        if kept and word not in ("Restarting", "The web server isn't answering"):
            word = "Internet outage"
        elif not kept and word != "Power outage":
            word = "The web server restarted"
        data["services"]["web"]["incidents"][0]["why"] = word
        for n in news:
            if n["id"] == "web" and n["state"] == "up":
                n["why"] = word
    if said:
        data["home"] = {k: said[k] for k in ("power", "left", "restarting") if said.get(k)} | {"at": data["checked"]}
    power = (data.get("home") or {}).get("power")
    if said and power == "battery":
        data["note"] = "The power is out at home. Everything is running on batteries" + (f", with about {said['left']} minutes left." if said.get("left") else ".")
        if was != "battery":
            news.append({"id": "power", "state": "down", "why": data["note"]})
    elif said and power == "on" and was == "battery" and not out:
        news.append({"id": "power", "state": "up", "why": "The power is back on at home."})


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
    word = at_home(data, web) if not web else None
    record(data, "web", "up" if web else "down", None, "" if web else word)
    if web:
        at_home(data, web)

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
    json.dump([dict(n, name=names.get(n["id"], "Web server")) | ({"note": data.get("note")} if n["id"] == "web" and n["state"] == "down" else {}) for n in news], open("news.json", "w"))
    print({k: (v["state"], v["ms"], v["why"]) for k, v in data["services"].items()})


main(sys.argv[1])
