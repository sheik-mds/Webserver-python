#!/usr/bin/env python3
"""
PyDeploy — Python Project Deployment Manager
=============================================
1. Edit the two config variables below.
2. Install dependencies:  pip install flask
3. Run with pm2:          pm2 start server.py --name pydeploy --interpreter python3
"""

# ─────────────────────────────────────────────────────────────────
#  CONFIGURATION  — edit these before running
# ─────────────────────────────────────────────────────────────────
SERVER_PORT = 5000
UPLOAD_PATH = "/home/sheik/python_scripts/py-web-server/code"
# ─────────────────────────────────────────────────────────────────

import os
import re
import json
import shutil
import subprocess
from datetime import datetime
from flask import Flask, request, jsonify, send_file

SERVICES_FILE = os.path.join(UPLOAD_PATH, ".pydeploy.json")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 512 * 1024 * 1024   # 512 MB upload limit

os.makedirs(UPLOAD_PATH, exist_ok=True)


# ── Helpers ───────────────────────────────────────────────────────

def _safe(rel: str) -> str:
    """Resolve a relative path inside UPLOAD_PATH; block directory traversal."""
    base = os.path.realpath(UPLOAD_PATH)
    if not rel:
        return base
    full = os.path.realpath(os.path.join(base, rel.lstrip("/")))
    return full if full.startswith(base) else base


def _services() -> dict:
    try:
        if os.path.exists(SERVICES_FILE):
            with open(SERVICES_FILE) as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def _save_services(svcs: dict):
    with open(SERVICES_FILE, "w") as f:
        json.dump(svcs, f, indent=2)


def _pm2_list() -> dict:
    """Return a dict of pm2 process info keyed by process name."""
    try:
        r = subprocess.run(
            ["pm2", "jlist"], capture_output=True, text=True, timeout=10
        )
        if r.returncode == 0:
            return {p["name"]: p for p in json.loads(r.stdout or "[]")}
    except Exception:
        pass
    return {}


def _run(cmd, cwd=None, extra_env=None):
    """Run a subprocess; return (returncode, stdout, stderr)."""
    env = {**os.environ, **(extra_env or {})}
    r = subprocess.run(
        cmd, capture_output=True, text=True, cwd=cwd, env=env, timeout=300
    )
    return r.returncode, r.stdout, r.stderr


def _breadcrumbs(rel: str) -> list:
    parts = [p for p in rel.replace("\\", "/").split("/") if p]
    crumbs = [{"name": "Root", "path": ""}]
    cur = ""
    for p in parts:
        cur = f"{cur}/{p}".lstrip("/")
        crumbs.append({"name": p, "path": cur})
    return crumbs


# ── Static ────────────────────────────────────────────────────────

@app.route("/")
def index():
    return send_file(os.path.join(os.path.dirname(__file__), "index.html"))


# ── File manager ──────────────────────────────────────────────────

@app.route("/api/files")
def api_files():
    rel  = request.args.get("path", "")
    path = _safe(rel)

    if not os.path.isdir(path):
        return jsonify(error="Not a directory"), 404

    items = []
    for name in sorted(os.listdir(path)):
        if name.startswith(".") or name == "venv":
            continue
        full = os.path.join(path, name)
        items.append({
            "name":     name,
            "path":     os.path.relpath(full, UPLOAD_PATH),
            "is_dir":   os.path.isdir(full),
            "size":     os.path.getsize(full) if os.path.isfile(full) else None,
            "modified": datetime.fromtimestamp(
                os.path.getmtime(full)
            ).strftime("%Y-%m-%d %H:%M"),
        })

    has_app = os.path.exists(os.path.join(path, "app.py"))
    has_req = os.path.exists(os.path.join(path, "requirements.txt"))

    return jsonify(
        path=rel or "/",
        breadcrumbs=_breadcrumbs(rel),
        items=items,
        deployable=has_app and has_req,
        has_app=has_app,
        has_req=has_req,
        source_path=rel,
    )


@app.route("/api/upload", methods=["POST"])
def api_upload():
    target = _safe(request.form.get("path", ""))
    os.makedirs(target, exist_ok=True)
    saved = []

    for f in request.files.getlist("files"):
        if not f.filename:
            continue
        # Sanitise: remove traversal components
        parts = [
            p for p in f.filename.replace("\\", "/").split("/")
            if p and p not in (".", "..")
        ]
        if not parts:
            continue
        dest = os.path.join(target, *parts)
        if not os.path.realpath(dest).startswith(os.path.realpath(UPLOAD_PATH)):
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        f.save(dest)
        saved.append("/".join(parts))

    return jsonify(uploaded=saved, count=len(saved))


@app.route("/api/delete_path", methods=["POST"])
def api_delete_path():
    path = _safe((request.json or {}).get("path", ""))
    if not os.path.exists(path):
        return jsonify(error="Not found"), 404
    if os.path.isdir(path):
        shutil.rmtree(path)
    else:
        os.remove(path)
    return jsonify(success=True)


# ── Deploy ────────────────────────────────────────────────────────

@app.route("/api/deploy", methods=["POST"])
def api_deploy():
    d        = request.json or {}
    src_rel  = d.get("source_path", "").strip()
    svc_name = d.get("service_name", "").strip()
    port     = d.get("port", "")

    if not src_rel or not svc_name or not port:
        return jsonify(error="source_path, service_name and port are required"), 400

    if not re.match(r"^[a-zA-Z0-9_\-]+$", svc_name):
        return jsonify(error="Service name: letters, digits, - and _ only"), 400

    try:
        port = int(port)
        assert 1 <= port <= 65535
    except Exception:
        return jsonify(error="Port must be a valid integer (1-65535)"), 400

    src = _safe(src_rel)
    if not os.path.isdir(src):
        return jsonify(error="Source folder not found"), 404
    if not os.path.exists(os.path.join(src, "app.py")):
        return jsonify(
            error="app.py not found. Required structure: app.py + requirements.txt"
        ), 400
    if not os.path.exists(os.path.join(src, "requirements.txt")):
        return jsonify(
            error="requirements.txt not found. Required structure: app.py + requirements.txt"
        ), 400

    svcs = _services()
    if svc_name in svcs:
        return jsonify(error=f'Service "{svc_name}" already exists — choose another name'), 409

    logs  = []
    venv  = os.path.join(src, "venv")

    # Step 1: create venv
    logs.append("► Creating virtual environment...")
    rc, _, err = _run(["python3", "-m", "venv", venv])
    if rc:
        return jsonify(error=f"venv creation failed:\n{err}", logs=logs), 500
    logs.append("  ✓ Virtual environment created")

    # Step 2: upgrade pip silently
    pip = os.path.join(venv, "bin", "pip")
    _run([pip, "install", "--upgrade", "pip", "-q"], cwd=src)

    # Step 3: install requirements
    logs.append("► Installing requirements.txt...")
    rc, _, err = _run([pip, "install", "-r", "requirements.txt"], cwd=src)
    if rc:
        return jsonify(error=f"pip install failed:\n{err}", logs=logs), 500
    logs.append("  ✓ Requirements installed")

    # Step 4: start via pm2
    python = os.path.join(venv, "bin", "python")
    logs.append(f"► Starting service '{svc_name}' on port {port} via pm2...")
    rc, _, err = _run(
        ["pm2", "start", "app.py", "--name", svc_name, "--interpreter", python],
        cwd=src,
        extra_env={"PORT": str(port)},
    )
    if rc:
        return jsonify(error=f"pm2 start failed:\n{err}", logs=logs), 500
    logs.append(f"  ✓ Service '{svc_name}' is running on port {port}")

    # Persist pm2 list so it survives reboots
    _run(["pm2", "save"])

    # Save service metadata
    svcs[svc_name] = {
        "name":        svc_name,
        "source_path": src_rel,
        "abs_path":    src,
        "port":        port,
        "venv":        venv,
        "created_at":  datetime.now().isoformat(),
    }
    _save_services(svcs)

    return jsonify(success=True, logs=logs)


# ── Service management ────────────────────────────────────────────

@app.route("/api/services")
def api_services():
    svcs = _services()
    pm2  = _pm2_list()
    out  = []
    for name, s in svcs.items():
        p   = pm2.get(name, {})
        env = p.get("pm2_env", {})
        mon = p.get("monit", {})
        out.append({
            **s,
            "status":   env.get("status", "stopped"),
            "pid":      env.get("pid"),
            "restarts": env.get("restart_time", 0),
            "uptime":   env.get("pm_uptime"),
            "cpu":      mon.get("cpu", 0),
            "memory":   mon.get("memory", 0),
        })
    return jsonify(out)


@app.route("/api/service/<action>", methods=["POST"])
def api_service_action(action):
    name = (request.json or {}).get("name", "").strip()
    if not name:
        return jsonify(error="name is required"), 400

    if action == "start":
        rc, _, err = _run(["pm2", "start", name])
    elif action == "stop":
        rc, _, err = _run(["pm2", "stop", name])
    elif action == "restart":
        rc, _, err = _run(["pm2", "restart", name])
    elif action == "delete":
        _run(["pm2", "delete", name])
        _run(["pm2", "save"])
        svcs = _services()
        svcs.pop(name, None)
        _save_services(svcs)
        return jsonify(success=True)
    else:
        return jsonify(error=f"Unknown action: {action}"), 400

    if rc:
        return jsonify(error=err), 500
    return jsonify(success=True)


# ── Logs ──────────────────────────────────────────────────────────

@app.route("/api/service/logs")
def api_logs():
    name  = request.args.get("name", "").strip()
    lines = min(int(request.args.get("lines", 200)), 1000)

    # Get log paths from pm2 metadata (most reliable)
    pm2  = _pm2_list()
    penv = pm2.get(name, {}).get("pm2_env", {})
    out_f = penv.get("pm_out_log_path",
                     os.path.expanduser(f"~/.pm2/logs/{name}-out.log"))
    err_f = penv.get("pm_err_log_path",
                     os.path.expanduser(f"~/.pm2/logs/{name}-error.log"))

    def tail(filepath, n):
        if not os.path.exists(filepath):
            return f"(log file not found: {filepath})"
        with open(filepath, errors="replace") as fp:
            all_lines = fp.readlines()
        return "".join(all_lines[-n:]) or "(empty)"

    return jsonify(stdout=tail(out_f, lines), stderr=tail(err_f, lines))


# ── Entry point ───────────────────────────────────────────────────

if __name__ == "__main__":
    print(f"\n  PyDeploy  →  http://0.0.0.0:{SERVER_PORT}")
    print(f"  Upload    →  {UPLOAD_PATH}\n")
    app.run(host="0.0.0.0", port=SERVER_PORT, debug=False)
