"""
FastAPI evaluation server for multi-agent racing competition.

Provides REST API for:
- Agent upload and management (with auto-racing on upload)
- Enqueueing 1v1, multi-agent, and round-robin races
- Leaderboard retrieval
- Match history and details (with video recordings)
- Job queue status
- Token-based authentication with role-based access control

All race endpoints are non-blocking: they create queued match records and
return immediately. The WorkerManager background thread picks up queued
matches and runs them in a ProcessPoolExecutor.
"""

import csv
import io
import json
import logging
import os
import re
import shutil
import tempfile
import traceback
import zipfile
from typing import Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from datasette.app import Datasette

from . import database as db
from .auth import get_current_user, optional_user, require_admin
from .config import (
    AUTO_RACE_EPISODES,
    AUTO_RACE_SEED,
    DB_PATH,
    FRONTEND_DIR,
    MAX_UPLOAD_SIZE_MB,
    MAX_WORKERS,
    STUDENT_MAX_EPISODES,
    UPLOAD_DIR,
    VIDEO_DIR,
    AUTO_RACE_MAPS,
    AUTO_EPISODES_PER_MAP,
)
from .worker import worker_manager

app = FastAPI(title="Racing Competition Server")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def startup():
    db.init_db()
    worker_manager.start()


@app.on_event("shutdown")
def shutdown():
    worker_manager.shutdown()


# ---- Datasette DB viewer (admin only) ----

_datasette = Datasette(
    files=[DB_PATH],
    settings={"base_url": "/datasette/"},
    metadata={
        "title": "Racing DB",
        "databases": {"racing": {"tables": {"users": {"hidden": False}}}},
    },
)
_datasette_app = _datasette.app()


def _extract_admin_token(headers):
    """Extract admin token from server-set ds_admin cookie or Authorization header."""
    # Try ds_admin cookie (set by /api/admin/datasette-auth endpoint)
    cookie_header = headers.get(b"cookie", b"").decode("utf-8", errors="ignore")
    for part in cookie_header.split(";"):
        part = part.strip()
        if part.startswith("ds_admin="):
            return part[len("ds_admin="):]
    # Fallback to Authorization header
    auth_header = headers.get(b"authorization", b"").decode("utf-8", errors="ignore")
    if auth_header.startswith("Bearer "):
        return auth_header[len("Bearer "):]
    return None


async def _admin_datasette(scope, receive, send):
    """ASGI wrapper that gates Datasette behind admin auth."""
    if scope["type"] == "http":
        headers = dict(scope.get("headers", []))
        token = _extract_admin_token(headers)
        if not token:
            await _send_error(send, 401, "Authentication required")
            return
        user = db.get_user_by_token(token)
        if not user or user["role"] != "admin":
            await _send_error(send, 403, "Admin access required")
            return
    await _datasette_app(scope, receive, send)


async def _send_error(send, status, message):
    """Send a simple HTTP error response via raw ASGI."""
    body = message.encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": [
            [b"content-type", b"text/plain"],
            [b"content-length", str(len(body)).encode()],
        ],
    })
    await send({
        "type": "http.response.body",
        "body": body,
    })


app.mount("/datasette", _admin_datasette)


@app.post("/api/admin/datasette-auth")
async def datasette_auth(request: Request, user: dict = Depends(require_admin)):
    """Set a server-side HttpOnly cookie for Datasette browser access.

    The frontend calls this before opening /datasette/ in a new tab.
    This avoids the unreliable JS-set cookie approach (SameSite issues).
    """
    token = request.headers.get("authorization", "").replace("Bearer ", "")
    response = JSONResponse({"status": "ok"})
    response.set_cookie(
        key="ds_admin",
        value=token,
        path="/datasette",
        httponly=True,
        samesite="lax",
    )
    return response


# Serve frontend
app.mount("/static", StaticFiles(directory=os.path.join(FRONTEND_DIR, "static")), name="static")
app.mount("/assets", StaticFiles(directory=os.path.join(FRONTEND_DIR, "assets")), name="assets")

# Videos are served through an authenticated endpoint below, not as public static files.


@app.get("/", response_class=HTMLResponse)
async def index():
    index_path = os.path.join(FRONTEND_DIR, "index.html")
    with open(index_path) as f:
        return f.read()


# ---- Helper: build match config dict for the worker ----

def _make_match_config(submission_ids, agent_dirs, uids, names, seed,
                       map_name="circuit", map_schedule=None):
    """Build the config dict stored in config_json for the worker to read."""
    config = {
        "submission_ids": submission_ids,
        "agent_dirs": agent_dirs,
        "uids": uids,
        "names": names,
        "seed": seed,
        "map_name": map_name,
    }
    if map_schedule:
        config["map_schedule"] = map_schedule
    return config


# ---- Auth endpoint ----

@app.get("/api/auth/me")
async def auth_me(user: dict = Depends(get_current_user)):
    """Return current user info for the frontend to verify token and get role."""
    return {
        "uid": user["uid"],
        "email": user["email"],
        "first_name": user["first_name"],
        "last_name": user["last_name"],
        "role": user["role"],
    }


# ---- API Endpoints ----

@app.post("/api/upload")
async def upload_agent(
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user),
):
    """Upload a zipped agent directory.

    The agent's name and UID are read from the Policy class attributes
    CREATOR_NAME and CREATOR_UID in agent.py.  The archive is stored
    under uploads/<uid>/, overwriting any previous upload for that UID.

    Students can only upload agents whose CREATOR_UID matches their own UID.
    Admins can upload for any UID.

    On upload, auto-races (ranked 1v1) are enqueued against all other
    active agents. On re-upload, stale queued matches are cancelled,
    ELO is reset, and fresh auto-races are enqueued.
    """
    if not file.filename.endswith(".zip"):
        raise HTTPException(400, "File must be a .zip archive")

    # Read and validate size
    content = await file.read()
    if len(content) > MAX_UPLOAD_SIZE_MB * 1024 * 1024:
        raise HTTPException(400, f"File too large (max {MAX_UPLOAD_SIZE_MB}MB)")

    # Extract to a temporary directory first so we can inspect agent.py
    tmp_dir = tempfile.mkdtemp(prefix="agent_upload_")
    zip_path = os.path.join(tmp_dir, "upload.zip")
    with open(zip_path, "wb") as f:
        f.write(content)

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(tmp_dir)
    except zipfile.BadZipFile:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise HTTPException(400, "Invalid zip file")
    finally:
        os.remove(zip_path)

    # Find agent.py
    agent_py_path = _find_agent_py(tmp_dir)
    if agent_py_path is None:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise HTTPException(400, "No agent.py found in the uploaded archive")

    # Read CREATOR_NAME and CREATOR_UID from the file
    name, uid = _read_creator_info(agent_py_path)
    if not uid:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise HTTPException(
            400,
            "agent.py must define Policy.CREATOR_UID "
            "(e.g. CREATOR_UID = \"123456789\")",
        )
    if not name:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise HTTPException(
            400,
            "agent.py must define Policy.CREATOR_NAME "
            "(e.g. CREATOR_NAME = \"Your Name\")",
        )

    # Check for unique agent name: no other active submission should have the same name
    existing = db.get_submission_by_name(name)
    if existing and existing["uid"] != uid:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise HTTPException(
            400,
            f"Agent name '{name}' is already taken by another submission. "
            "Please change your CREATOR_NAME in agent.py to a unique name.",
        )

    # Auth check: students can only upload for their own UID
    if user["role"] != "admin":
        if user["uid"] is None:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise HTTPException(
                403,
                "Your account has no UID set. Contact admin to set your UID.",
            )
        if user["uid"] != uid:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise HTTPException(
                403,
                f"UID mismatch: your account UID is '{user['uid']}' but "
                f"agent.py has CREATOR_UID = '{uid}'",
            )
        raise HTTPException(
            403,
            "Students are not allowed to upload agents. The leaderboard is view-only. Contact admin for assistance.",
        )

    # Determine the directory that contains agent.py (may be a subdirectory)
    agent_src_dir = os.path.dirname(agent_py_path)

    # Move files to uploads/<uid>/, replacing any previous upload
    agent_dest_dir = os.path.join(UPLOAD_DIR, uid)
    if os.path.exists(agent_dest_dir):
        shutil.rmtree(agent_dest_dir)
    shutil.copytree(agent_src_dir, agent_dest_dir)
    shutil.rmtree(tmp_dir, ignore_errors=True)

    # Register in database (returns tuple now)
    sub_id, is_reupload = db.add_submission(name, uid, agent_dest_dir)

    # On re-upload, cancel stale queued matches for this submission
    if is_reupload:
        db.cancel_queued_matches_for_submission(sub_id)

    # Auto-race: enqueue ONE ranked match per opponent that covers all 4 maps.
    # Each match runs 2 episodes per map = 8 episodes total, testing
    # generalization across track geometries in a single match record.
    
    auto_map_schedule = []
    for m in AUTO_RACE_MAPS:
        auto_map_schedule.extend([m] * AUTO_EPISODES_PER_MAP)

    other_subs = [
        s for s in db.get_all_active_submissions()
        if s["uid"] != uid
    ]
    auto_match_ids = []
    for other in other_subs:
        config = _make_match_config(
            submission_ids=[sub_id, other["id"]],
            agent_dirs=[agent_dest_dir, other["agent_dir"]],
            uids=[uid, other["uid"]],
            names=[name, other["name"]],
            seed=AUTO_RACE_SEED,
            map_schedule=auto_map_schedule,
        )
        match_id = db.create_match(
            match_type="auto",
            num_episodes=len(auto_map_schedule),
            submission_ids=[sub_id, other["id"]],
            config=config,
            status="queued",
            ranked=True,
        )
        auto_match_ids.append(match_id)

    msg = f"Agent '{name}' (UID: {uid}) uploaded successfully"
    if is_reupload:
        msg += " (re-upload: leaderboard stats reset)"
    if auto_match_ids:
        msg += (f". {len(auto_match_ids)} auto-race(s) queued "
                f"({len(other_subs)} opponent(s), "
                f"{len(auto_map_schedule)} episodes each across "
                f"{len(AUTO_RACE_MAPS)} maps).")

    return {
        "status": "success",
        "message": msg,
        "submission_id": sub_id,
        "uid": uid,
        "name": name,
        "is_reupload": is_reupload,
        "auto_races_queued": len(auto_match_ids),
    }


def _find_agent_py(base_dir):
    """Find agent.py in the directory tree."""
    for root, dirs, files in os.walk(base_dir):
        if "agent.py" in files:
            return os.path.join(root, "agent.py")
    return None


def _read_creator_info(agent_py_path):
    """Read CREATOR_NAME and CREATOR_UID from agent.py using regex.

    Returns (name, uid) as strings, or (None, None) if not found.
    Does NOT execute the file.
    """
    with open(agent_py_path, "r") as f:
        source = f.read()

    name = None
    uid = None

    # Match patterns like:  CREATOR_NAME = "Some Name"  or  CREATOR_NAME = 'Some Name'
    m = re.search(r'CREATOR_NAME\s*=\s*["\'](.+?)["\']', source)
    if m:
        name = m.group(1).strip()

    m = re.search(r'CREATOR_UID\s*=\s*["\'](.+?)["\']', source)
    if m:
        uid = m.group(1).strip()

    return name, uid


@app.get("/api/submissions")
async def list_submissions(user: dict = Depends(get_current_user)):
    """List active submissions. Students see only their own; admins see all."""
    all_subs = db.get_all_active_submissions()
    if user["role"] == "admin":
        return all_subs
    # Students see only their own submission
    return [s for s in all_subs if s["uid"] == user.get("uid")]


@app.get("/api/agents")
async def list_agents(user: dict = Depends(get_current_user)):
    """List all active agent names for race dropdowns. Authenticated.
    Also returns 'my_agent' so the frontend can pre-select the user's own agent."""
    all_subs = db.get_all_active_submissions()
    my_sub = db.get_submission(user["uid"])
    return {
        "agents": [{"name": s["name"]} for s in all_subs],
        "my_agent": my_sub["name"] if my_sub else None,
    }


def _strip_uids_from_match(match_dict):
    """Remove UIDs from a match dict before sending to frontend."""
    if "participants" in match_dict:
        # participants is built from UIDs; rebuild from names via submission_ids_json
        match_dict["participants"] = _get_match_participants_by_name(match_dict)
    return match_dict


def _get_match_participants_by_name(match_dict):
    """Build a 'name vs name' participants string instead of 'uid vs uid'."""
    try:
        sub_ids = json.loads(match_dict.get("submission_ids_json") or "[]")
    except (json.JSONDecodeError, TypeError):
        return match_dict.get("participants", "")
    if not sub_ids:
        return match_dict.get("participants", "")
    conn = db.get_db()
    names = []
    for sid in sub_ids:
        row = conn.execute("SELECT name FROM submissions WHERE id=?", (sid,)).fetchone()
        if row:
            names.append(row["name"])
    conn.close()
    return " vs ".join(names) if names else match_dict.get("participants", "")


def _check_user_is_participant(match, user):
    """Check if a non-admin user participated in a match. Raises 403 if not."""
    if user["role"] == "admin" or not user.get("uid"):
        return
    participants = match.get("participants", "")
    if user["uid"] in participants:
        return
    try:
        sub_ids = json.loads(match.get("submission_ids_json") or "[]")
        sub = db.get_submission(user["uid"])
        if sub and sub["id"] in sub_ids:
            return
    except (json.JSONDecodeError, TypeError):
        pass
    raise HTTPException(403, "You can only view matches you participated in")


def _redact_uids(text):
    """Replace all known submission UIDs with agent names in a string."""
    if not text:
        return text
    conn = db.get_db()
    all_subs = conn.execute("SELECT uid, name FROM submissions").fetchall()
    conn.close()
    for sub in all_subs:
        text = text.replace(sub["uid"], sub["name"])
    return text


@app.post("/api/race/1v1")
async def race_1v1(
    agent_a: str = Form(...),
    agent_b: str = Form(...),
    num_episodes: int = Form(5),
    seed: int = Form(0),
    map_name: str = Form("circuit"),
    user: dict = Depends(get_current_user),
):
    """Enqueue a friendly (unranked) 1v1 race between two agents."""
    VALID_MAPS = {"circuit", "oval", "speedway", "serpentine", "hairpin"}
    if map_name not in VALID_MAPS:
        raise HTTPException(400, f"Invalid map_name. Must be one of: {', '.join(sorted(VALID_MAPS))}")

    sub_a = db.get_submission_by_name(agent_a)
    sub_b = db.get_submission_by_name(agent_b)

    if not sub_a:
        raise HTTPException(404, f"Agent '{agent_a}' not found")
    if not sub_b:
        raise HTTPException(404, f"Agent '{agent_b}' not found")

    # Student restrictions
    if user["role"] != "admin":
        # Must include own agent
        if user["uid"] not in (sub_a["uid"], sub_b["uid"]):
            raise HTTPException(
                403, "Students must include their own agent in 1v1 races"
            )
        # Cap episodes
        if num_episodes > STUDENT_MAX_EPISODES:
            num_episodes = STUDENT_MAX_EPISODES

    config = _make_match_config(
        submission_ids=[sub_a["id"], sub_b["id"]],
        agent_dirs=[sub_a["agent_dir"], sub_b["agent_dir"]],
        uids=[sub_a["uid"], sub_b["uid"]],
        names=[sub_a["name"], sub_b["name"]],
        seed=seed,
        map_name=map_name,
    )
    match_id = db.create_match(
        match_type="1v1",
        num_episodes=num_episodes,
        submission_ids=[sub_a["id"], sub_b["id"]],
        config=config,
        status="queued",
        ranked=False,
    )

    map_label = f" on {map_name}" if map_name != "circuit" else ""
    return {
        "status": "queued",
        "match_id": match_id,
        "message": f"1v1 race queued{map_label} (Match #{match_id})",
    }


@app.post("/api/race/multi")
async def race_multi(
    uids: str = Form(...),  # Comma-separated UIDs
    num_episodes: int = Form(5),
    seed: int = Form(0),
    user: dict = Depends(require_admin),
):
    """Enqueue a friendly (unranked) multi-agent race. Admin only."""
    uid_list = [u.strip() for u in uids.split(",") if u.strip()]
    if len(uid_list) < 2:
        raise HTTPException(400, "Need at least 2 agents for a race")
    if len(uid_list) > 12:
        raise HTTPException(400, "Maximum 12 agents per race")

    submission_ids = []
    agent_dirs = []
    uid_vals = []
    name_vals = []
    for uid in uid_list:
        sub = db.get_submission(uid)
        if not sub:
            raise HTTPException(404, f"Agent with UID '{uid}' not found")
        submission_ids.append(sub["id"])
        agent_dirs.append(sub["agent_dir"])
        uid_vals.append(sub["uid"])
        name_vals.append(sub["name"])

    config = _make_match_config(
        submission_ids=submission_ids,
        agent_dirs=agent_dirs,
        uids=uid_vals,
        names=name_vals,
        seed=seed,
    )
    match_id = db.create_match(
        match_type="multi",
        num_episodes=num_episodes,
        submission_ids=submission_ids,
        config=config,
        status="queued",
        ranked=False,
    )

    return {
        "status": "queued",
        "match_id": match_id,
        "message": f"Multi-agent race queued (Match #{match_id})",
    }


@app.post("/api/race/round-robin")
async def race_round_robin(
    request: Request,
    user: dict = Depends(require_admin),
):
    """Enqueue ranked round-robin races between all active submissions. Admin only.

    Scans the uploads/ folder for valid agents: a UID subfolder must exist under
    uploads/ AND the UID must have an active submission in the database.

    Supports multiple maps with per-map episode counts via JSON body:
      maps: [{"map_name": "circuit", "episodes": 3}, ...]
    Or legacy form fields: num_episodes, seed, map_name (single map).
    """
    VALID_MAPS = {"circuit", "oval", "speedway", "serpentine", "hairpin"}

    # Parse request - support both JSON and form data
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        body = await request.json()
        seed = int(body.get("seed", 0))
        maps_config = body.get("maps", [])
    else:
        form = await request.form()
        seed = int(form.get("seed", 0))
        maps_config = []
        map_name = form.get("map_name", "circuit")
        num_episodes = int(form.get("num_episodes", 3))
        maps_config = [{"map_name": map_name, "episodes": num_episodes}]

    if not maps_config:
        raise HTTPException(400, "At least one map must be selected")

    # Validate all maps
    for mc in maps_config:
        if mc["map_name"] not in VALID_MAPS:
            raise HTTPException(400, f"Invalid map: {mc['map_name']}. Must be one of: {', '.join(sorted(VALID_MAPS))}")
        if int(mc.get("episodes", 1)) < 1:
            raise HTTPException(400, f"Episodes must be >= 1 for map {mc['map_name']}")

    # Build map_schedule from the maps config
    map_schedule = []
    for mc in maps_config:
        ep = int(mc.get("episodes", 1))
        map_schedule.extend([mc["map_name"]] * ep)

    total_episodes = len(map_schedule)
    if total_episodes < 1:
        raise HTTPException(400, "Total episodes must be >= 1")

    # Scan uploads/ folder for valid agents
    # Auto-register agents found in uploads/ that aren't yet in the DB
    upload_dir = UPLOAD_DIR
    valid_submissions = []
    skipped = []
    if os.path.isdir(upload_dir):
        for uid_folder in sorted(os.listdir(upload_dir)):
            uid_path = os.path.join(upload_dir, uid_folder)
            if not os.path.isdir(uid_path):
                continue

            # Check if already in DB
            sub = db.get_submission(uid_folder)
            if sub and sub["status"] == "active":
                valid_submissions.append(sub)
                continue

            # Not in DB yet — try to auto-register from agent.py
            agent_py = _find_agent_py(uid_path)
            if not agent_py:
                skipped.append(uid_folder)
                continue

            creator_name, creator_uid = _read_creator_info(agent_py)
            # Use folder name as UID; creator_name as name (fallback to uid)
            agent_name = creator_name or uid_folder
            agent_dir = os.path.dirname(agent_py)
            try:
                sub_id, _ = db.add_submission(agent_name, uid_folder, agent_dir)
                sub = db.get_submission(uid_folder)
                if sub:
                    valid_submissions.append(sub)
            except Exception:
                skipped.append(uid_folder)

    if len(valid_submissions) < 2:
        raise HTTPException(400, f"Need at least 2 valid agents (found {len(valid_submissions)}). Skipped folders (no agent.py): {skipped[:10]}")

    # Reset all leaderboard stats since round-robin is a full refresh
    db.reset_all_leaderboard_stats()

    match_ids = []
    for i in range(len(valid_submissions)):
        for j in range(i + 1, len(valid_submissions)):
            sub_a = valid_submissions[i]
            sub_b = valid_submissions[j]
            config_dict = _make_match_config(
                submission_ids=[sub_a["id"], sub_b["id"]],
                agent_dirs=[sub_a["agent_dir"], sub_b["agent_dir"]],
                uids=[sub_a["uid"], sub_b["uid"]],
                names=[sub_a["name"], sub_b["name"]],
                seed=seed,
                map_name=map_schedule[0],
                map_schedule=map_schedule,
            )
            match_id = db.create_match(
                match_type="auto",
                num_episodes=total_episodes,
                submission_ids=[sub_a["id"], sub_b["id"]],
                config=config_dict,
                status="queued",
                ranked=True,
            )
            match_ids.append(match_id)

    map_names_used = sorted(set(mc["map_name"] for mc in maps_config))
    map_label = ", ".join(map_names_used)
    return {
        "status": "queued",
        "match_ids": match_ids,
        "agents_found": len(valid_submissions),
        "total_episodes_per_match": total_episodes,
        "message": f"{len(match_ids)} round-robin match(es) queued across {len(valid_submissions)} agents on maps: {map_label} ({total_episodes} episodes each)",
    }


@app.get("/api/leaderboard")
async def get_leaderboard():
    """Get the current leaderboard. Public endpoint."""
    rows = db.get_leaderboard()
    # Strip UIDs from public response
    for row in rows:
        row.pop("uid", None)
    return rows


@app.get("/api/admin/leaderboard")
async def admin_leaderboard(user: dict = Depends(require_admin)):
    """Get leaderboard with UID, student name, and scores. Admin only."""
    conn = db.get_db()
    rows = conn.execute(
        "SELECT l.*, u.first_name, u.last_name "
        "FROM leaderboard l "
        "LEFT JOIN users u ON l.uid = u.uid "
        "ORDER BY l.win_rate DESC, l.elo_rating DESC"
    ).fetchall()
    conn.close()
    data = [dict(r) for r in rows]
    scores = _compute_scores(data)
    for row in data:
        row["student_name"] = f"{row.pop('first_name', '') or ''} {row.pop('last_name', '') or ''}".strip()
        s = scores.get(row["name"], {})
        row["baseline_score"] = s.get("baseline")
        row["performance_score"] = s.get("performance")
        row["bonus_score"] = s.get("bonus")
        row["total_score"] = s.get("total")
        row["rank"] = s.get("rank")
    return data


@app.get("/api/matches")
async def get_matches(
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    match_type: Optional[str] = Query(None),
    uid: Optional[str] = Query(None),
    user: dict = Depends(get_current_user),
):
    """Get matches with pagination and optional filtering.
    Students only see their own matches. Admins see all."""
    # Force student filter to own UID
    if user["role"] != "admin":
        uid = user.get("uid")

    matches, total = db.get_matches_paginated(
        page=page, per_page=per_page,
        match_type=match_type, uid_filter=uid,
    )
    # Replace UID-based participants with name-based
    for m in matches:
        _strip_uids_from_match(m)
    total_pages = max(1, (total + per_page - 1) // per_page)
    return {
        "matches": matches,
        "total": total,
        "page": page,
        "per_page": per_page,
        "total_pages": total_pages,
    }


@app.get("/api/matches/{match_id}")
async def get_match(match_id: int, user: dict = Depends(get_current_user)):
    """Get details of a specific match, including video URLs.
    Students can only view matches they participated in."""
    try:
        match, results = db.get_match_details(match_id)
    except Exception as e:
        logging.error("Error loading match %d: %s", match_id, traceback.format_exc())
        raise HTTPException(500, f"Error loading match details: {e}")

    if not match:
        raise HTTPException(404, "Match not found")

    _check_user_is_participant(match, user)

    # Parse video URLs from the match record
    videos = None
    if match.get("videos_json"):
        try:
            videos = json.loads(match["videos_json"])
        except (json.JSONDecodeError, TypeError):
            pass

    # Parse per-result details
    for r in results:
        if r.get("details_json"):
            try:
                r["details"] = json.loads(r["details_json"])
            except (json.JSONDecodeError, TypeError):
                r["details"] = {}

    # Add queue position for queued matches
    queue_position = None
    if match.get("status") == "queued":
        queue_position = db.get_queue_position(match_id)

    # Strip UIDs from response
    _strip_uids_from_match(match)
    for r in results:
        r.pop("uid", None)
        
    if match.get('error_message'):
        match['error_message'] = _redact_uids(match['error_message'])

    return {
        "match": match,
        "results": results,
        "videos": videos,
        "queue_position": queue_position,
    }


@app.get("/videos/{match_id}/{filename}")
async def serve_video(
    match_id: int,
    filename: str,
    token: str = Query(..., description="Auth token"),
):
    """Serve a video file only to authenticated participants (or admins).

    Auth is via query parameter (?token=...) so that <video src> tags work
    without needing fetch + blob URLs.
    """
    # Authenticate via query param token
    user = db.get_user_by_token(token)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid token")

    # Validate filename to prevent path traversal
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(400, "Invalid filename")

    # Check participation (same logic as get_match)
    try:
        match, _ = db.get_match_details(match_id)
    except Exception:
        raise HTTPException(404, "Match not found")

    if not match:
        raise HTTPException(404, "Match not found")

    _check_user_is_participant(match, user)

    file_path = os.path.join(VIDEO_DIR, str(match_id), filename)
    if not os.path.isfile(file_path):
        raise HTTPException(404, "Video not found")

    return FileResponse(file_path, media_type="video/mp4")


# ── Highlight endpoints (public, no auth) ─────────────────────────────

@app.get("/api/highlights")
async def get_highlights():
    """Return all student highlight episodes, sorted by speed descending."""
    highlight_base = os.path.join(VIDEO_DIR, "highlight")
    if not os.path.isdir(highlight_base):
        return []

    highlights = []
    for entry in os.scandir(highlight_base):
        if not entry.is_dir():
            continue
        meta_path = os.path.join(entry.path, "meta.json")
        if not os.path.exists(meta_path):
            continue
        try:
            with open(meta_path, "r") as f:
                meta = json.load(f)
            dir_key = entry.name  # opaque directory key (uid internally)
            item = {
                "agent_name": meta.get("agent_name", "Unknown"),
                "avg_speed": meta.get("avg_speed", 0),
                "map_name": meta.get("map_name", ""),
                "opponent_name": meta.get("opponent_name", ""),
                "match_id": meta.get("match_id"),
                "episode_idx": meta.get("episode_idx"),
            }
            if meta.get("bev_filename"):
                item["bev_url"] = f"/highlights/{dir_key}/{meta['bev_filename']}"
            if meta.get("cam_filename"):
                item["cam_url"] = f"/highlights/{dir_key}/{meta['cam_filename']}"
            highlights.append(item)
        except (json.JSONDecodeError, OSError):
            continue

    highlights.sort(key=lambda h: h.get("avg_speed", 0), reverse=True)
    return highlights


@app.get("/highlights/{dir_key}/{filename}")
async def serve_highlight_video(dir_key: str, filename: str):
    """Serve highlight videos publicly (no auth required)."""
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(400, "Invalid filename")
    if ".." in dir_key or "/" in dir_key or "\\" in dir_key:
        raise HTTPException(400, "Invalid path")

    file_path = os.path.join(VIDEO_DIR, "highlight", dir_key, filename)
    if not os.path.isfile(file_path):
        raise HTTPException(404, "Video not found")

    return FileResponse(file_path, media_type="video/mp4")


@app.get("/api/matches/{match_id}/log")
async def get_match_log(match_id: int, user: dict = Depends(get_current_user)):  # noqa: ARG001
    """Get the evaluator log output for a match."""
    return {"log": "Please contact TA for the log content due to potential sensitive information."}


@app.get("/api/queue/status")
async def get_queue_status(user: dict = Depends(get_current_user)):
    """Get current queue status. Any authenticated user."""
    stats = db.get_queue_stats()
    stats["max_workers"] = MAX_WORKERS
    return stats


@app.get("/api/stats")
async def get_site_stats():
    """Public stats: total agents, total matches, avg runtime & wait time of last 100 completed."""
    import glob as _glob
    from datetime import datetime

    info = db.get_site_stats()
    # Compute avg runtime and wait time from video directories
    durations = []
    wait_times = []
    for mid, match_time in info["completed"]:
        if len(durations) >= 200:
            break
        match_dir = os.path.join(VIDEO_DIR, str(mid))
        if not os.path.isdir(match_dir):
            continue
        bev_files = _glob.glob(os.path.join(match_dir, "bev_*.mp4"))
        if len(bev_files) < 8:
            continue
        # Get earliest and latest file mtime in directory
        all_files = _glob.glob(os.path.join(match_dir, "*"))
        if not all_files:
            continue
        times = [os.path.getmtime(f) for f in all_files]
        duration = max(times) - min(times)
        if duration > 0:
            durations.append(duration)
        # Wait time: match_time (queued) to earliest file timestamp (started)
        try:
            queued_ts = datetime.fromisoformat(match_time).timestamp()
            # wait = min(times) - queued_ts
            wait = max(times) - queued_ts
            if wait > 0:
                wait_times.append(wait)
        except (ValueError, TypeError):
            pass

    avg_runtime = round(sum(durations) / len(durations), 1) if durations else None
    avg_wait = round(sum(wait_times) / len(wait_times), 1) if wait_times else None
    return {
        "total_agents": info["total_agents"],
        "total_matches": info["total_matches"],
        "queued_matches": info["queued_matches"],
        "avg_runtime": avg_runtime,
        "avg_wait": avg_wait,
        "runtime_sample_size": len(durations),
    }


@app.delete("/api/submissions/{uid}")
async def delete_submission(uid: str, user: dict = Depends(require_admin)):
    """Remove a submission. Admin only."""
    sub = db.get_submission(uid)
    if not sub:
        raise HTTPException(404, f"Agent with UID '{uid}' not found")

    # Cancel any queued matches for this submission
    db.cancel_queued_matches_for_submission(sub["id"])

    conn = db.get_db()
    conn.execute("UPDATE submissions SET status='removed' WHERE uid=?", (uid,))
    conn.execute("DELETE FROM leaderboard WHERE uid=?", (uid,))
    conn.commit()
    conn.close()

    # Clean up files
    agent_dir = os.path.join(UPLOAD_DIR, uid)
    if os.path.exists(agent_dir):
        shutil.rmtree(agent_dir)

    return {"status": "success", "message": f"Submission '{uid}' removed"}


# ---- Admin endpoints ----

@app.delete("/api/admin/matches/{match_id}")
async def admin_delete_match(match_id: int, user: dict = Depends(require_admin)):
    """Delete a match and its results. Cancels if queued/running. Admin only."""
    conn = db.get_db()
    match = conn.execute("SELECT * FROM matches WHERE id=?", (match_id,)).fetchone()
    if not match:
        conn.close()
        raise HTTPException(404, "Match not found")

    # Delete match results and the match itself
    conn.execute("DELETE FROM match_results WHERE match_id=?", (match_id,))
    conn.execute("DELETE FROM matches WHERE id=?", (match_id,))
    conn.commit()
    conn.close()

    return {"status": "success", "message": f"Match #{match_id} deleted"}


@app.post("/api/admin/matches/{match_id}/rerun")
async def admin_rerun_match(match_id: int, user: dict = Depends(require_admin)):
    """Rerun a match by resetting it to queued. Admin only."""
    result = db.rerun_match(match_id)
    if result is None:
        match, _ = db.get_match_details(match_id)
        if not match:
            raise HTTPException(404, "Match not found")
        raise HTTPException(400, "Match has no config and cannot be rerun")

    return {
        "status": "success",
        "match_id": match_id,
        "message": f"Match #{match_id} requeued for rerun",
    }


@app.get("/api/admin/export")
async def admin_export(
    table: str = Query(...),
    format: str = Query("csv"),
    user: dict = Depends(require_admin),
):
    """Export a database table as CSV or JSON. Admin only."""
    valid_tables = {"submissions", "matches", "match_results", "leaderboard", "users"}
    if table not in valid_tables:
        raise HTTPException(400, f"Invalid table. Must be one of: {', '.join(sorted(valid_tables))}")
    if format not in ("csv", "json"):
        raise HTTPException(400, "Format must be 'csv' or 'json'")

    conn = db.get_db()
    rows = conn.execute(f"SELECT * FROM {table}").fetchall()
    conn.close()

    data = [dict(r) for r in rows]

    if format == "json":
        content = json.dumps(data, indent=2, default=str)
        return StreamingResponse(
            io.BytesIO(content.encode()),
            media_type="application/json",
            headers={"Content-Disposition": f"attachment; filename={table}.json"},
        )

    # CSV
    if not data:
        content = ""
    else:
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=data[0].keys())
        writer.writeheader()
        writer.writerows(data)
        content = output.getvalue()

    return StreamingResponse(
        io.BytesIO(content.encode()),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={table}.csv"},
    )


def _compute_scores(leaderboard_rows):
    """Compute estimated scores for all agents, matching frontend logic.

    Args:
        leaderboard_rows: list of dicts with at least 'name', 'total_wins',
                          'total_episodes' keys.
    Returns:
        dict mapping agent name -> {baseline, performance, bonus, total, rank}.
    """
    REF_NAMES = {
        "easy": ["_Baseline_Agent_", "_Easy_Agent_"],
        "medium": ["_Medium_Agent_"],
        "hard": ["_Hard_Agent_"],
    }
    ALL_REFS = {n for names in REF_NAMES.values() for n in names}

    def wr(row):
        return row["total_wins"] / row["total_episodes"] if row["total_episodes"] else 0

    def find_ref_wr(tier):
        for n in REF_NAMES[tier]:
            r = next((x for x in leaderboard_rows if x["name"] == n and x["total_episodes"]), None)
            if r:
                return wr(r)
        return None

    b1 = find_ref_wr("easy")
    b2 = find_ref_wr("medium")
    b3 = find_ref_wr("hard")

    non_ref = [r for r in leaderboard_rows if r["name"] not in ALL_REFS and r["total_episodes"]]
    non_ref.sort(key=lambda r: wr(r), reverse=True)

    all_wrs = [wr(r) for r in leaderboard_rows if r["total_episodes"]]
    r_max = max(all_wrs) if all_wrs else 0

    scores = {}
    for row in leaderboard_rows:
        name = row["name"]
        if name in ALL_REFS or not row["total_episodes"]:
            scores[name] = {"baseline": None, "performance": None, "bonus": None, "total": None, "rank": None}
            continue

        w = wr(row)

        # Baseline (40 pts)
        baseline = 0
        if b1 is not None:
            baseline = 40 if w > b1 else 20

        # Performance (up to 40 pts)
        perf = 0
        if b1 is not None and b2 is not None and b3 is not None:
            if w <= 0:
                perf = 0
            elif w <= b1:
                perf = 10 * (w / b1) if b1 else 0
            elif w <= b2:
                perf = 10 + 10 * ((w - b1) / (b2 - b1)) if b2 != b1 else 10
            elif w <= b3:
                perf = 20 + 10 * ((w - b2) / (b3 - b2)) if b3 != b2 else 20
            elif r_max > b3:
                perf = 30 + 10 * ((w - b3) / (r_max - b3))
            else:
                perf = 40
            perf = min(40, max(0, perf))

        # Bonus (up to 20 pts)
        bonus = 0
        rank = next((i + 1 for i, r in enumerate(non_ref) if r["name"] == name), 0)
        if rank <= 5:
            bonus = 20
        elif rank <= 10:
            bonus = 10
        elif rank <= 20:
            bonus = 5

        total = round(baseline + perf + bonus, 1)
        scores[name] = {"baseline": baseline, "performance": round(perf, 1), "bonus": bonus, "total": total, "rank": rank}

    return scores


@app.get("/api/admin/export-leaderboard")
async def admin_export_leaderboard(
    format: str = Query("csv"),
    user: dict = Depends(require_admin),
):
    """Export leaderboard joined with users table on UID. Admin only.

    Returns leaderboard stats plus user email, first_name, last_name, and computed scores.
    """
    if format not in ("csv", "json"):
        raise HTTPException(400, "Format must be 'csv' or 'json'")

    conn = db.get_db()
    rows = conn.execute(
        "SELECT l.submission_id, l.name, l.uid, "
        "u.email, u.first_name, u.last_name, "
        "l.elo_rating, l.total_matches, l.total_wins, l.total_losses, "
        "l.total_episodes, l.win_rate, l.avg_route_completion, l.avg_reward, "
        "l.last_match_time "
        "FROM leaderboard l "
        "LEFT JOIN users u ON l.uid = u.uid "
        "ORDER BY l.win_rate DESC, l.elo_rating DESC"
    ).fetchall()
    conn.close()

    data = [dict(r) for r in rows]

    # Compute scores and attach to each row
    scores = _compute_scores(data)
    for row in data:
        s = scores.get(row["name"], {})
        row["baseline_score"] = s.get("baseline")
        row["performance_score"] = s.get("performance")
        row["bonus_score"] = s.get("bonus")
        row["total_score"] = s.get("total")
        row["score_rank"] = s.get("rank")

    # Define column order: identity first, then scores, then stats
    fieldnames = [
        "uid", "first_name", "last_name", "email", "name",
        "score_rank", "total_score", "baseline_score", "performance_score", "bonus_score",
        "win_rate", "elo_rating", "total_matches", "total_episodes",
        "total_wins", "total_losses", "avg_route_completion", "avg_reward",
        "submission_id", "last_match_time",
    ]

    if format == "json":
        # Reorder keys in each dict
        ordered = [{k: row.get(k) for k in fieldnames} for row in data]
        content = json.dumps(ordered, indent=2, default=str)
        return StreamingResponse(
            io.BytesIO(content.encode()),
            media_type="application/json",
            headers={"Content-Disposition": "attachment; filename=leaderboard_users.json"},
        )

    # CSV — wrap UID so Excel preserves leading zeros
    if not data:
        content = ""
    else:
        for row in data:
            if row.get("uid"):
                row["uid"] = f'="{row["uid"]}"'
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(data)
        content = output.getvalue()

    return StreamingResponse(
        io.BytesIO(content.encode()),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=leaderboard_users.csv"},
    )
