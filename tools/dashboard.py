"""Check and deploy the Smart Control dashboard view.

  python3 tools/dashboard.py check            # offline: structure + Jinja syntax
  python3 tools/dashboard.py check --live     # also render every template on your HA and look for errors
  python3 tools/dashboard.py deploy [--dry-run]   # add/replace the view in a dashboard (backs up first)

Environment: HA_URL (default http://homeassistant.local:8123), HA_TOKEN (long-lived token),
HA_DASHBOARD (url_path, default "heat-pump"). Standard library + PyYAML + jinja2 only.
"""
from __future__ import annotations
import asyncio, json, os, pathlib, re, sys, time, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
VIEW_FILE = ROOT / "lovelace" / "smart_control_view.yaml"
BAD = ("unknown", "unavailable", "None", "nan", "Error", "TemplateError", "UndefinedError")


def load_view() -> dict:
    import yaml
    return yaml.safe_load(VIEW_FILE.read_text())


def cards(view: dict):
    for sec in view.get("sections", []):
        for c in sec.get("cards", []):
            yield c


def templates(view: dict):
    for c in cards(view):
        if c.get("type") == "markdown":
            yield c["content"]


def entities(view: dict) -> set:
    out = set()
    for c in cards(view):
        for e in c.get("entities", []) or []:
            out.add(e["entity"] if isinstance(e, dict) else e)
        if c.get("entity"):
            out.add(c["entity"])
    for t in templates(view):
        out.update(re.findall(r"'((?:sensor|select|binary_sensor|climate)\.[a-z0-9_]+)'", t))
    return out


def check_offline(view: dict) -> list:
    """Return a list of problems (empty = pass)."""
    import jinja2
    problems = []
    if view.get("type") != "sections":
        problems.append("view type must be 'sections'")
    if not view.get("path"):
        problems.append("view needs a path")
    env = jinja2.Environment()
    env.filters.update({k: (lambda *a, **k: a[0]) for k in
                        ("timestamp_custom", "as_timestamp", "round", "float", "int", "abs")})
    for i, t in enumerate(templates(view)):
        try:
            env.parse(t)
        except jinja2.TemplateSyntaxError as ex:
            problems.append(f"markdown template {i}: {ex}")
    for c in cards(view):
        if c.get("type") not in ("heading", "markdown", "history-graph", "entities", "tile", "custom:mini-graph-card"):
            problems.append(f"unexpected card type {c.get('type')}")
        if c.get("type") == "heading" and not c.get("heading"):
            problems.append("heading card without text")
    if not list(templates(view)):
        problems.append("no markdown cards")
    return problems


def _req(url, token, data=None):
    r = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                               data=None if data is None else json.dumps(data).encode())
    return urllib.request.urlopen(r, timeout=30).read().decode()


def check_live(view: dict, base: str, token: str) -> list:
    problems = []
    states = {s["entity_id"]: s for s in json.loads(_req(f"{base}/api/states", token))}
    for e in sorted(entities(view)):
        if e not in states:
            problems.append(f"entity missing: {e}")
        elif states[e]["state"] in ("unavailable", "unknown"):
            problems.append(f"entity {states[e]['state']}: {e}")
    for i, t in enumerate(templates(view)):
        try:
            out = _req(f"{base}/api/template", token, {"template": t})
        except Exception as ex:  # noqa: BLE001
            problems.append(f"template {i} failed to render: {ex}")
            continue
        for bad in BAD:
            if re.search(rf"\b{bad}\b", out):
                problems.append(f"template {i} output contains '{bad}': {out[:120]!r}")
        if not out.strip():
            problems.append(f"template {i} rendered empty")
    return problems


async def _ws(base, token, msgs):
    import websockets
    url = base.replace("http", "ws", 1) + "/api/websocket"
    res = []
    async with websockets.connect(url, max_size=None) as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "auth", "access_token": token}))
        await ws.recv()
        for i, m in enumerate(msgs, 1):
            await ws.send(json.dumps({"id": i, **m}))
            res.append(json.loads(await ws.recv()))
    return res


def deploy(view: dict, base: str, token: str, path: str, dry: bool) -> None:
    cur = asyncio.run(_ws(base, token, [{"type": "lovelace/config", "url_path": path}]))[0]
    if not cur.get("success"):
        sys.exit(f"cannot read dashboard {path}: {cur}")
    cfg = cur["result"]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    bk = ROOT / f"dashboard-backup-{path}-{stamp}.json"
    bk.write_text(json.dumps(cfg, indent=1))
    views = cfg["views"]
    idx = next((i for i, v in enumerate(views) if v.get("path") == view["path"]), None)
    if idx is None:
        views.insert(min(len(views), 4), view)
    else:
        views[idx] = view
    print(f"backup {bk.name}; {'replace' if idx is not None else 'insert'} view '{view['path']}'")
    if dry:
        print("dry run: nothing saved")
        return
    r = asyncio.run(_ws(base, token, [{"type": "lovelace/config/save", "url_path": path, "config": cfg}]))[0]
    print("saved" if r.get("success") else f"save failed: {r}")
    if not r.get("success"):
        sys.exit(1)


def main(argv):
    if not argv or argv[0] not in ("check", "deploy"):
        sys.exit(__doc__)
    view = load_view()
    base = os.environ.get("HA_URL", "http://homeassistant.local:8123").rstrip("/")
    token = os.environ.get("HA_TOKEN", "")
    if argv[0] == "check":
        problems = check_offline(view)
        if "--live" in argv:
            problems += check_live(view, base, token)
        for p in problems:
            print("FAIL", p)
        print("PASS" if not problems else f"{len(problems)} problem(s)")
        sys.exit(1 if problems else 0)
    deploy(view, base, token, os.environ.get("HA_DASHBOARD", "heat-pump"), "--dry-run" in argv)


if __name__ == "__main__":
    main(sys.argv[1:])
