#!/usr/bin/env python3
"""Set LINE webhook endpoint via Messaging API and test it.
Usage: python3 set_webhook.py https://your-app.example.com
"""
import json, sys, urllib.request
from pathlib import Path
env = {}
for line in (Path(__file__).parent / ".env").read_text().splitlines():
    if "=" in line:
        k, v = line.split("=", 1); env[k.strip()] = v.strip()
base = sys.argv[1].rstrip("/")
endpoint = base + "/webhook"
def call(method, path, body=None):
    req = urllib.request.Request("https://api.line.me" + path, method=method,
        data=json.dumps(body).encode() if body else None,
        headers={"Authorization": "Bearer " + env["LINE_CHANNEL_ACCESS_TOKEN"],
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, r.read().decode()
print(call("PUT", "/v2/bot/channel/webhook/endpoint", {"endpoint": endpoint}))
print(call("POST", "/v2/bot/channel/webhook/test", {"endpoint": endpoint}))
print("webhook set:", endpoint)
