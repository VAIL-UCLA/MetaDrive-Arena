"""SQLite database for tracking submissions, matches, and leaderboard."""

import json
import logging
import sqlite3
from datetime import datetime

from .config import DB_BUSY_TIMEOUT_MS, DB_PATH

logger = logging.getLogger(__name__)


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(f"PRAGMA busy_timeout={DB_BUSY_TIMEOUT_MS}")
    return conn


def init_db():
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS submissions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            uid TEXT NOT NULL UNIQUE,
            upload_time TEXT NOT NULL,
            agent_dir TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            error_message TEXT
        );

        CREATE TABLE IF NOT EXISTS matches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            match_time TEXT NOT NULL,
            match_type TEXT NOT NULL,
            num_episodes INTEGER NOT NULL,
            status TEXT DEFAULT 'pending',
            config_json TEXT,
            videos_json TEXT
        );

        CREATE TABLE IF NOT EXISTS match_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            match_id INTEGER NOT NULL,
            submission_id INTEGER NOT NULL,
            agent_slot TEXT NOT NULL,
            avg_reward REAL,
            avg_route_completion REAL,
            avg_speed REAL,
            win_count INTEGER DEFAULT 0,
            rank INTEGER,
            details_json TEXT,
            FOREIGN KEY (match_id) REFERENCES matches(id),
            FOREIGN KEY (submission_id) REFERENCES submissions(id)
        );

        CREATE TABLE IF NOT EXISTS leaderboard (
            submission_id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            uid TEXT NOT NULL,
            elo_rating REAL DEFAULT 1000.0,
            total_matches INTEGER DEFAULT 0,
            total_wins INTEGER DEFAULT 0,
            avg_route_completion REAL DEFAULT 0.0,
            avg_reward REAL DEFAULT 0.0,
            last_match_time TEXT,
            FOREIGN KEY (submission_id) REFERENCES submissions(id)
        );

        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token TEXT NOT NULL UNIQUE,
            uid TEXT UNIQUE,
            email TEXT NOT NULL UNIQUE,
            first_name TEXT,
            last_name TEXT,
            role TEXT NOT NULL DEFAULT 'student',
            created_at TEXT NOT NULL,
            last_login TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_users_token ON users(token);
    """)
    conn.commit()

    # Safe schema migrations: add columns if they don't exist
    _migrate_add_column(conn, "matches", "ranked", "INTEGER DEFAULT 1")
    _migrate_add_column(conn, "matches", "submission_ids_json", "TEXT")
    _migrate_add_column(conn, "matches", "error_message", "TEXT")
    _migrate_add_column(conn, "leaderboard", "total_losses", "INTEGER DEFAULT 0")
    _migrate_add_column(conn, "leaderboard", "total_episodes", "INTEGER DEFAULT 0")
    _migrate_add_column(conn, "leaderboard", "win_rate", "REAL DEFAULT 0.0")
    _migrate_add_column(conn, "match_results", "lose_count", "INTEGER DEFAULT 0")

    # Fix old-format failed statuses: "failed: <msg>" → status='failed', error_message=<msg>
    _migrate_fix_old_failed_statuses(conn)

    # Recalculate leaderboard stats from match_results
    _migrate_recalculate_leaderboard(conn)

    conn.close()


def _migrate_add_column(conn, table, column, col_type):
    """Add a column to a table if it doesn't already exist."""
    cursor = conn.execute(f"PRAGMA table_info({table})")
    columns = [row[1] for row in cursor.fetchall()]
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}")
        conn.commit()


def _migrate_fix_old_failed_statuses(conn):
    """Fix old matches that stored errors in the status field as 'failed: <msg>'.
    Migrate to status='failed' + error_message column."""
    rows = conn.execute(
        "SELECT id, status FROM matches WHERE status LIKE 'failed:%'"
    ).fetchall()
    for row in rows:
        error_msg = row["status"][len("failed:"):].strip()
        conn.execute(
            "UPDATE matches SET status='failed', error_message=? WHERE id=?",
            (error_msg, row["id"])
        )
    if rows:
        conn.commit()
        logger.info("Migrated %d old failed match statuses", len(rows))


def _migrate_recalculate_leaderboard(conn):
    """Recalculate leaderboard episode wins/losses from match_results.

    Only counts completed ranked matches that occurred after the submission's
    current upload_time (so re-uploads invalidate old results).

    Wins/losses are episode-level (from match_results.win_count / lose_count).
    total_episodes = sum of num_episodes across qualifying matches.
    win_rate = total_wins / total_episodes (or 0 if no episodes).
    """
    rows = conn.execute("SELECT submission_id FROM leaderboard").fetchall()
    if not rows:
        return

    for row in rows:
        sid = row["submission_id"]
        # Get the submission's current upload_time
        sub = conn.execute(
            "SELECT upload_time FROM submissions WHERE id = ?", (sid,)
        ).fetchone()
        if not sub:
            continue
        upload_time = sub["upload_time"]

        # Sum episode wins and losses from qualifying match_results
        stats = conn.execute(
            "SELECT COALESCE(SUM(mr.win_count), 0) as total_wins, "
            "COALESCE(SUM(mr.lose_count), 0) as total_losses, "
            "COALESCE(SUM(m.num_episodes), 0) as total_episodes "
            "FROM match_results mr "
            "JOIN matches m ON mr.match_id = m.id "
            "WHERE mr.submission_id = ? AND m.status = 'completed' "
            "AND m.ranked = 1 AND m.match_time >= ?",
            (sid, upload_time)
        ).fetchone()

        total_wins = stats["total_wins"]
        total_losses = stats["total_losses"]
        total_episodes = stats["total_episodes"]
        win_rate = total_wins / total_episodes if total_episodes > 0 else 0.0

        # Count qualifying matches for total_matches
        total_matches = conn.execute(
            "SELECT COUNT(*) FROM match_results mr "
            "JOIN matches m ON mr.match_id = m.id "
            "WHERE mr.submission_id = ? AND m.status = 'completed' "
            "AND m.ranked = 1 AND m.match_time >= ?",
            (sid, upload_time)
        ).fetchone()[0]

        conn.execute(
            "UPDATE leaderboard SET total_matches = ?, total_wins = ?, "
            "total_losses = ?, total_episodes = ?, win_rate = ? "
            "WHERE submission_id = ?",
            (total_matches, total_wins, total_losses, total_episodes, win_rate, sid)
        )
    conn.commit()
    logger.info("Recalculated leaderboard wins/losses for %d submissions", len(rows))


def get_user_by_token(token):
    """Look up a user by their auth token. Returns dict or None."""
    conn = get_db()
    row = conn.execute("SELECT * FROM users WHERE token=?", (token,)).fetchone()
    conn.close()
    return dict(row) if row else None


def update_last_login(user_id):
    """Stamp last_login time for a user."""
    conn = get_db()
    conn.execute(
        "UPDATE users SET last_login=? WHERE id=?",
        (datetime.now().isoformat(), user_id)
    )
    conn.commit()
    conn.close()


def add_submission(name, uid, agent_dir):
    """Add or update a submission. Returns (sub_id, is_reupload)."""
    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO submissions (name, uid, upload_time, agent_dir, status) "
            "VALUES (?, ?, ?, ?, 'active')",
            (name, uid, datetime.now().isoformat(), agent_dir)
        )
        conn.commit()
        sub_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        # Initialize leaderboard entry
        conn.execute(
            "INSERT OR REPLACE INTO leaderboard (submission_id, name, uid) VALUES (?, ?, ?)",
            (sub_id, name, uid)
        )
        conn.commit()
        return sub_id, False
    except sqlite3.IntegrityError:
        # UID already exists - this is a re-upload
        conn.execute(
            "UPDATE submissions SET name=?, upload_time=?, agent_dir=?, status='active', "
            "error_message=NULL WHERE uid=?",
            (name, datetime.now().isoformat(), agent_dir, uid)
        )
        conn.commit()
        row = conn.execute("SELECT id FROM submissions WHERE uid=?", (uid,)).fetchone()
        sub_id = row["id"]

        # Reset leaderboard entry to ELO 1000, zero stats
        conn.execute(
            "INSERT OR REPLACE INTO leaderboard "
            "(submission_id, name, uid, elo_rating, total_matches, total_wins, "
            "total_losses, total_episodes, win_rate, avg_route_completion, "
            "avg_reward, last_match_time) "
            "VALUES (?, ?, ?, 1000.0, 0, 0, 0, 0, 0.0, 0.0, 0.0, NULL)",
            (sub_id, name, uid)
        )
        conn.commit()
        return sub_id, True
    finally:
        conn.close()


def get_submission(uid):
    conn = get_db()
    row = conn.execute("SELECT * FROM submissions WHERE uid=?", (uid,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_submission_by_name(name):
    """Look up an active submission by CREATOR_NAME. Returns dict or None."""
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM submissions WHERE name=? AND status='active'", (name,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_all_active_submissions():
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM submissions WHERE status='active' ORDER BY upload_time DESC"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def create_match(match_type, num_episodes, submission_ids, config=None,
                 status='queued', ranked=True):
    """Create a match record. Returns match_id."""
    conn = get_db()
    conn.execute(
        "INSERT INTO matches (match_time, match_type, num_episodes, status, "
        "config_json, ranked, submission_ids_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (datetime.now().isoformat(), match_type, num_episodes, status,
         json.dumps(config) if config else None,
         1 if ranked else 0,
         json.dumps(submission_ids))
    )
    match_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit()
    conn.close()
    return match_id


def save_match_results(match_id, results, video_urls=None):
    """
    results: list of dicts with keys:
        submission_id, agent_slot, avg_reward, avg_route_completion,
        avg_speed, win_count, rank, details_json
    video_urls: optional dict of video URL paths for the frontend

    All operations (insert results, update match status, update leaderboard)
    are done in a single transaction so a crash cannot leave partial state.
    """
    conn = get_db()

    for r in results:
        details = dict(r.get("details", {}))
        if "color" in r:
            details["color"] = r["color"]
        conn.execute(
            "INSERT INTO match_results "
            "(match_id, submission_id, agent_slot, avg_reward, avg_route_completion, "
            "avg_speed, win_count, lose_count, rank, details_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (match_id, r["submission_id"], r["agent_slot"],
             r["avg_reward"], r["avg_route_completion"], r.get("avg_speed", 0),
             r["win_count"], r.get("lose_count", 0), r["rank"], json.dumps(details))
        )

    videos_json = json.dumps(video_urls) if video_urls else None
    conn.execute(
        "UPDATE matches SET status='completed', videos_json=? WHERE id=?",
        (videos_json, match_id),
    )

    # Update leaderboard in the same transaction for ranked matches
    match_row = conn.execute("SELECT ranked FROM matches WHERE id=?", (match_id,)).fetchone()
    if match_row and match_row["ranked"]:
        _update_leaderboard(conn, results, match_id=match_id, commit=False)

    conn.commit()
    conn.close()


def _update_leaderboard(conn, results, match_id, commit=True):
    """Update leaderboard based on match results.

    Uses episode-level wins/losses and only counts matches after the
    submission's current upload_time. Recalculates from scratch each time
    to ensure correctness after re-uploads.

    Args:
        conn: SQLite connection.
        results: list of result dicts with submission_id, win_count, lose_count, rank, etc.
        match_id: ID of the match being processed (for ELO calculation).
        commit: whether to commit the transaction.
    """
    K = 32  # ELO K-factor

    for r in results:
        sid = r["submission_id"]
        row = conn.execute("SELECT * FROM leaderboard WHERE submission_id=?", (sid,)).fetchone()
        if not row:
            continue

        # Get submission upload_time to filter results
        sub = conn.execute(
            "SELECT upload_time FROM submissions WHERE id = ?", (sid,)
        ).fetchone()
        if not sub:
            continue
        upload_time = sub["upload_time"]

        # Recalculate episode-level stats from all qualifying match_results
        stats = conn.execute(
            "SELECT COALESCE(SUM(mr.win_count), 0) as total_wins, "
            "COALESCE(SUM(mr.lose_count), 0) as total_losses, "
            "COALESCE(SUM(m.num_episodes), 0) as total_episodes "
            "FROM match_results mr "
            "JOIN matches m ON mr.match_id = m.id "
            "WHERE mr.submission_id = ? AND m.status = 'completed' "
            "AND m.ranked = 1 AND m.match_time >= ?",
            (sid, upload_time)
        ).fetchone()

        total_wins = stats["total_wins"]
        total_losses = stats["total_losses"]
        total_episodes = stats["total_episodes"]
        win_rate = total_wins / total_episodes if total_episodes > 0 else 0.0

        total_matches = conn.execute(
            "SELECT COUNT(*) FROM match_results mr "
            "JOIN matches m ON mr.match_id = m.id "
            "WHERE mr.submission_id = ? AND m.status = 'completed' "
            "AND m.ranked = 1 AND m.match_time >= ?",
            (sid, upload_time)
        ).fetchone()[0]

        # ELO update based on match ranking
        current_elo = row["elo_rating"]
        num_opponents = len(results) - 1
        if num_opponents > 0:
            expected_rank = (len(results) + 1) / 2.0
            actual_rank = r["rank"]
            score = (expected_rank - actual_rank) / num_opponents
            new_elo = current_elo + K * score
        else:
            new_elo = current_elo

        # Update running averages
        old_matches = row["total_matches"]
        if old_matches > 0:
            old_avg_rc = row["avg_route_completion"]
            new_avg_rc = (old_avg_rc * old_matches + r["avg_route_completion"]) / total_matches if total_matches > 0 else 0.0
            old_avg_r = row["avg_reward"]
            new_avg_r = (old_avg_r * old_matches + r["avg_reward"]) / total_matches if total_matches > 0 else 0.0
        else:
            new_avg_rc = r["avg_route_completion"]
            new_avg_r = r["avg_reward"]

        conn.execute(
            "UPDATE leaderboard SET elo_rating=?, total_matches=?, total_wins=?, "
            "total_losses=?, total_episodes=?, win_rate=?, "
            "avg_route_completion=?, avg_reward=?, last_match_time=? "
            "WHERE submission_id=?",
            (new_elo, total_matches, total_wins, total_losses, total_episodes,
             win_rate, new_avg_rc, new_avg_r, datetime.now().isoformat(), sid)
        )

    if commit:
        conn.commit()


def mark_match_failed(match_id, error):
    """Mark a match as failed. Does NOT overwrite completed matches."""
    conn = get_db()
    conn.execute(
        "UPDATE matches SET status='failed', error_message=? "
        "WHERE id=? AND status != 'completed'",
        (str(error), match_id)
    )
    conn.commit()
    conn.close()


def rerun_match(match_id):
    """Re-queue a completed or failed match by resetting its status.

    Clears old results and error message so the worker picks it up fresh.
    Returns the same match_id on success, or None if not found / no config.
    """
    conn = get_db()
    match = conn.execute(
        "SELECT id, config_json, status FROM matches WHERE id=?", (match_id,)
    ).fetchone()
    if not match:
        conn.close()
        return None
    if not match["config_json"]:
        conn.close()
        return None

    # Clear previous results
    conn.execute("DELETE FROM match_results WHERE match_id=?", (match_id,))
    # Reset match to queued
    conn.execute(
        "UPDATE matches SET status='queued', error_message=NULL, videos_json=NULL "
        "WHERE id=?",
        (match_id,),
    )
    conn.commit()
    conn.close()
    logger.info("Match #%d requeued for rerun (was %s)", match_id, match["status"])
    return match_id


def claim_next_queued_match():
    """Atomically claim the oldest queued match. Returns match dict or None."""
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT id FROM matches WHERE status='queued' ORDER BY match_time ASC LIMIT 1"
        ).fetchone()
        if not row:
            return None
        match_id = row["id"]
        cursor = conn.execute(
            "UPDATE matches SET status='running' WHERE id=? AND status='queued'",
            (match_id,)
        )
        conn.commit()
        if cursor.rowcount == 0:
            # Another worker claimed it
            return None
        match = conn.execute("SELECT * FROM matches WHERE id=?", (match_id,)).fetchone()
        return dict(match) if match else None
    finally:
        conn.close()


def requeue_running_matches():
    """On startup, reset stuck 'running' matches back to 'queued'.
    Only requeue matches that have valid config_json (can be re-run).
    Mark others as failed."""
    conn = get_db()
    rows = conn.execute(
        "SELECT id, config_json FROM matches WHERE status='running'"
    ).fetchall()
    requeued = 0
    failed = 0
    for row in rows:
        if row["config_json"]:
            conn.execute(
                "UPDATE matches SET status='queued' WHERE id=?", (row["id"],)
            )
            requeued += 1
        else:
            conn.execute(
                "UPDATE matches SET status='failed', error_message=? WHERE id=?",
                ("Server restarted; match had no config and cannot be re-run", row["id"])
            )
            failed += 1
    conn.commit()
    conn.close()
    if requeued or failed:
        logger.info("Startup: requeued %d matches, marked %d as failed (no config)", requeued, failed)


def get_queue_position(match_id):
    """Return the number of queued matches ahead of this one (0-based)."""
    conn = get_db()
    match = conn.execute("SELECT match_time FROM matches WHERE id=?", (match_id,)).fetchone()
    if not match:
        conn.close()
        return None
    count = conn.execute(
        "SELECT COUNT(*) FROM matches WHERE status='queued' AND match_time < ?",
        (match["match_time"],)
    ).fetchone()[0]
    conn.close()
    return count


def cancel_queued_matches_for_submission(sub_id):
    """Cancel queued (not running) matches that include this submission."""
    conn = get_db()
    # Find queued matches where submission_ids_json contains this sub_id
    rows = conn.execute(
        "SELECT id, submission_ids_json FROM matches WHERE status='queued'"
    ).fetchall()
    cancelled = 0
    for row in rows:
        try:
            ids = json.loads(row["submission_ids_json"]) if row["submission_ids_json"] else []
        except (json.JSONDecodeError, TypeError):
            ids = []
        if sub_id in ids:
            conn.execute(
                "UPDATE matches SET status='cancelled' WHERE id=? AND status='queued'",
                (row["id"],)
            )
            cancelled += 1
    conn.commit()
    conn.close()
    return cancelled


def reset_all_leaderboard_stats():
    """Reset all leaderboard stats to zero (used before round-robin refresh)."""
    conn = get_db()
    conn.execute(
        "UPDATE leaderboard SET elo_rating=1000.0, total_matches=0, total_wins=0, "
        "total_losses=0, total_episodes=0, win_rate=0.0, "
        "avg_route_completion=0.0, avg_reward=0.0, last_match_time=NULL"
    )
    conn.commit()
    conn.close()
    logger.info("Reset all leaderboard stats for round-robin refresh")


def get_leaderboard():
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM leaderboard ORDER BY win_rate DESC, elo_rating DESC"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _get_match_participants(conn, match_dict):
    """Get participant UIDs for a match.
    Tries submission_ids_json first, falls back to match_results JOIN."""
    # Try submission_ids_json first (works for new matches, including queued/running)
    try:
        sub_ids = json.loads(match_dict.get("submission_ids_json") or "[]")
    except (json.JSONDecodeError, TypeError):
        sub_ids = []

    if sub_ids:
        placeholders = ",".join("?" * len(sub_ids))
        rows = conn.execute(
            f"SELECT id, uid FROM submissions WHERE id IN ({placeholders})",
            sub_ids
        ).fetchall()
        uid_by_id = {r["id"]: r["uid"] for r in rows}
        uids = [uid_by_id[sid] for sid in sub_ids if sid in uid_by_id]
        if uids:
            return " vs ".join(uids)

    # Fallback: use match_results table (works for old completed matches)
    rows = conn.execute(
        "SELECT DISTINCT s.uid FROM match_results mr "
        "JOIN submissions s ON mr.submission_id = s.id "
        "WHERE mr.match_id = ?",
        (match_dict["id"],)
    ).fetchall()
    if rows:
        return " vs ".join(r["uid"] for r in rows)

    return ""


def get_matches_paginated(page=1, per_page=20, match_type=None, uid_filter=None):
    """Get matches with pagination and optional filtering.

    Returns (matches_list, total_count).
    """
    conn = get_db()

    conditions = []
    params = []

    if match_type:
        conditions.append("m.match_type = ?")
        params.append(match_type)

    # Filter by participant UID
    filter_match_ids = None
    if uid_filter:
        sub = conn.execute(
            "SELECT id FROM submissions WHERE uid = ?", (uid_filter,)
        ).fetchone()
        if not sub:
            conn.close()
            return [], 0
        sub_id = sub["id"]

        # Collect match IDs where this submission participated
        match_ids = set()

        # From match_results (completed/failed matches)
        for row in conn.execute(
            "SELECT DISTINCT match_id FROM match_results WHERE submission_id = ?",
            (sub_id,)
        ).fetchall():
            match_ids.add(row[0])

        # From submission_ids_json (queued/running/cancelled matches)
        for row in conn.execute(
            "SELECT id, submission_ids_json FROM matches "
            "WHERE submission_ids_json IS NOT NULL"
        ).fetchall():
            try:
                ids = json.loads(row["submission_ids_json"])
                if sub_id in ids:
                    match_ids.add(row["id"])
            except (json.JSONDecodeError, TypeError):
                pass

        if not match_ids:
            conn.close()
            return [], 0

        placeholders = ",".join("?" * len(match_ids))
        conditions.append(f"m.id IN ({placeholders})")
        params.extend(sorted(match_ids))

    where = "WHERE " + " AND ".join(conditions) if conditions else ""

    # Count total
    count = conn.execute(
        f"SELECT COUNT(*) FROM matches m {where}", params
    ).fetchone()[0]

    # Get page
    offset = (page - 1) * per_page
    rows = conn.execute(
        f"SELECT m.* FROM matches m {where} ORDER BY m.match_time DESC LIMIT ? OFFSET ?",
        params + [per_page, offset]
    ).fetchall()

    result = []
    for row in rows:
        m = dict(row)
        m["participants"] = _get_match_participants(conn, m)
        result.append(m)

    conn.close()
    return result, count


def get_match_details(match_id):
    conn = get_db()
    match = conn.execute("SELECT * FROM matches WHERE id=?", (match_id,)).fetchone()
    if not match:
        conn.close()
        return None, []

    match_dict = dict(match)

    # Populate participants for the match (needed for queued/running matches)
    match_dict["participants"] = _get_match_participants(conn, match_dict)

    results = conn.execute(
        "SELECT mr.*, s.name, s.uid FROM match_results mr "
        "JOIN submissions s ON mr.submission_id = s.id "
        "WHERE mr.match_id=? ORDER BY mr.rank",
        (match_id,)
    ).fetchall()
    conn.close()
    return match_dict, [dict(r) for r in results]


def get_queue_stats():
    """Return counts of queued and running matches."""
    conn = get_db()
    queued = conn.execute(
        "SELECT COUNT(*) FROM matches WHERE status='queued'"
    ).fetchone()[0]
    running = conn.execute(
        "SELECT COUNT(*) FROM matches WHERE status='running'"
    ).fetchone()[0]
    conn.close()
    return {"queued": queued, "running": running}


def get_site_stats():
    """Return total active agents, total matches, and IDs of last N completed matches."""
    conn = get_db()
    total_agents = conn.execute(
        "SELECT COUNT(*) FROM submissions WHERE status='active'"
    ).fetchone()[0]
    total_matches = conn.execute(
        "SELECT COUNT(*) FROM matches"
    ).fetchone()[0]
    queued_matches = conn.execute(
        "SELECT COUNT(*) FROM matches WHERE status='queued'"
    ).fetchone()[0]
    # Last 200 completed matches (fetch extra so we can filter to 100 with videos)
    rows = conn.execute(
        "SELECT id, match_time FROM matches WHERE status='completed' ORDER BY id DESC LIMIT 200"
    ).fetchall()
    completed = [(r["id"], r["match_time"]) for r in rows]
    conn.close()
    return {
        "total_agents": total_agents,
        "total_matches": total_matches,
        "queued_matches": queued_matches,
        "completed": completed,
    }
