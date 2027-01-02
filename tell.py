"""Posts to Discord when something goes down or comes back. One message for everything that changed in this check."""
import json
import os
import urllib.request
from datetime import datetime, timezone

RED, GREEN = 0xE5484D, 0x3DDC97


def long(start):
    minutes = max(1, round((datetime.now(timezone.utc) - datetime.fromisoformat(start)).total_seconds() / 60))
    if minutes < 60:
        return f"{minutes} minute" + "s" * (minutes != 1)
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} hour" + "s" * (hours != 1) + (f" {minutes} min" if minutes else "")
    return f"{hours // 24} days"


def message(news):
    cards = [{"title": "The power is out" if n["state"] == "down" else "The power is back", "description": n["why"], "color": RED if n["state"] == "down" else GREEN} for n in news if n["id"] == "power"]
    news = [n for n in news if n["id"] != "power"]
    down, up = [n for n in news if n["state"] == "down"], [n for n in news if n["state"] == "up"]
    for group, color, title in ((down, RED, "is down"), (up, GREEN, "is back up")):
        if not group:
            continue
        web = [n for n in group if n["id"] == "web"]
        if web:  # everything else sits behind the web server, so one line says it all
            text = (web[0].get("note") or "Everything else is down with it.") if group is down else f"It was down for {long(web[0]['since'])}" + (f": {web[0]['why'][0].lower() + web[0]['why'][1:]}." if web[0].get("why") else ".")
            cards.append({"title": f"Web server {title}", "description": text, "color": color})
            group = [n for n in group if n["id"] != "web"] if group is up else []
        if len(group) == 1:
            n = group[0]
            cards.append({"title": f"{n['name']} {title}", "description": n.get("why") or "" if group[0]["state"] == "down" else f"It was down for {long(n['since'])}.", "color": color})
        elif group:
            lines = [f"**{n['name']}**" + (f": {n['why']}" if n.get("why") else f", down for {long(n['since'])}" if n.get("since") else "") for n in group]
            cards.append({"title": f"{len(group)} things " + ("are down" if color == RED else "are back up"), "description": "\n".join(lines), "color": color})
    for c in cards:
        c["url"] = "https://status.spydie.net"
    return {"username": "The Server", "avatar_url": "https://raw.githubusercontent.com/Spydie88/status/main/icon.png", "embeds": cards, "allowed_mentions": {"parse": []}}


if __name__ == "__main__":
    hook = os.environ.get("DISCORD_WEBHOOK", "").strip()
    news = json.load(open("news.json"))
    if hook.startswith("https://discord.com/api/webhooks/") and news:
        req = urllib.request.Request(hook, json.dumps(message(news)).encode(), {"Content-Type": "application/json", "User-Agent": "the-server-status"})
        urllib.request.urlopen(req, timeout=20).close()
        print("told Discord about", len(news))
