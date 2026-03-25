"""Background worker system for processing race matches from the job queue.

Architecture:
    WorkerManager (daemon thread in FastAPI process)
    ├── Poll loop: every WORKER_POLL_INTERVAL seconds, claim queued matches
    └── Per-match multiprocessing.Process (spawn context)
        └── Each match gets a fresh process that exits when done,
            ensuring clean GPU memory release and correct CUDA_VISIBLE_DEVICES.
"""

import glob
import hashlib
import json
import logging
import multiprocessing
import os
import shutil
import sys
import threading
import time
import traceback

from . import database as db
from .config import (
    EVAL_TIMEOUT_SECONDS, MAX_WORKERS, NUM_GPUS, USE_GPU, VIDEO_DIR,
    WORKER_POLL_INTERVAL,
)

logger = logging.getLogger(__name__)
logging.getLogger("metadrive").setLevel(logging.WARNING)

def _build_video_urls(match_id, videos_manifest):
    """Convert absolute file paths to URL paths for the frontend."""
    if not videos_manifest:
        return None
    urls = {}
    for ep_idx, paths in videos_manifest.items():
        ep_key = f"episode_{ep_idx}"
        urls[ep_key] = {}
        for view_type, abs_path in paths.items():
            filename = os.path.basename(abs_path)
            urls[ep_key][view_type] = f"/videos/{match_id}/{filename}"
    return urls


def _enrich_results(results, submission_ids, uids, names):
    """Add uid and name fields to each result dict based on submission_id."""
    sub_map = {sid: {"uid": uids[i], "name": names[i]} for i, sid in enumerate(submission_ids)}
    for r in results:
        info = sub_map.get(r["submission_id"], {})
        r["uid"] = info.get("uid", "")
        r["name"] = info.get("name", "")


def _redirect_log_handlers(stream):
    """Point all logging StreamHandlers to the given stream."""
    for name in list(logging.Logger.manager.loggerDict) + [None]:
        log = logging.getLogger(name)
        for handler in getattr(log, 'handlers', []):
            if isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler):
                handler.stream = stream



def _setup_gpu_environment(gpu_id):
    """Pin this process to a specific GPU and configure EGL for Panda3D.

    Must be called before any CUDA or Panda3D imports.
    """
    if gpu_id is None:
        return
    os.environ["CUDA_VISIBLE_DEVICES"] = str(gpu_id)
    try:
        from .gpu_mapping import get_egl_index_for_gpu
        egl_gpu_id = get_egl_index_for_gpu(gpu_id)
        if egl_gpu_id is None:
            egl_gpu_id = gpu_id
        from panda3d.core import loadPrcFileData
        loadPrcFileData('', f'egl-device-index {egl_gpu_id}')
    except Exception:
        pass


def _run_match_in_process(match_config, result_queue):
    """Run a match in a dedicated worker process and put the result on a queue.

    Each invocation runs in a fresh process (not pooled), so
    CUDA_VISIBLE_DEVICES is correctly applied and GPU memory is fully
    released when the process exits.
    """
    try:
        result = _run_match_inner_with_logging(match_config)
        result_queue.put(("success", result))
    except Exception as e:
        result_queue.put(("error", f"{e}\n{traceback.format_exc()}"))


def _run_match_inner_with_logging(match_config):
    """Set up GPU, redirect logs, then run the match."""
    gpu_id = match_config.get("gpu_id")
    _setup_gpu_environment(gpu_id)

    match_id = match_config["match_id"]
    match_type = match_config["match_type"]
    submission_ids = match_config["submission_ids"]
    agent_dirs = match_config["agent_dirs"]
    uids = match_config["uids"]
    names = match_config["names"]
    num_episodes = match_config["num_episodes"]
    seed = match_config["seed"]
    video_dir = match_config.get("video_dir")
    map_name = match_config.get("map_name", "circuit")
    map_schedule = match_config.get("map_schedule")

    # Capture stdout/stderr to a log file for debugging
    log_file = None
    old_stdout, old_stderr = sys.stdout, sys.stderr
    if video_dir:
        os.makedirs(video_dir, exist_ok=True)
        log_path = os.path.join(video_dir, "eval.log")
        log_file = open(log_path, "w")
        sys.stdout = log_file
        sys.stderr = log_file
        _redirect_log_handlers(log_file)
        map_info = f"schedule={map_schedule}" if map_schedule else f"map={map_name}"
        gpu_info = f"gpu={gpu_id}" if gpu_id is not None else "gpu=none"
        print(f"=== Match {match_id} | type={match_type} | {map_info} "
              f"| episodes={num_episodes} | seed={seed} | {gpu_info} ===")
        print(f"Agents: {list(zip(uids, names))}")
        print()

    try:
        result = _run_match_inner(
            match_type, match_id, submission_ids, agent_dirs, uids, names,
            num_episodes, seed, video_dir, map_name, map_schedule,
        )
    finally:
        if log_file:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            _redirect_log_handlers(old_stderr)
            log_file.close()

    return result


def _run_match_inner(match_type, match_id, submission_ids, agent_dirs, uids, names,
                     num_episodes, seed, video_dir, map_name, map_schedule=None):
    """Inner match logic, separated so stdout/stderr can be redirected."""
    from .evaluator import evaluate_multi_agent, evaluate_submission_pair

    if match_type in ("1v1", "auto"):
        results = evaluate_submission_pair(
            agent_dirs[0], agent_dirs[1],
            submission_ids[0], submission_ids[1],
            num_episodes=num_episodes,
            seed=seed,
            video_dir=video_dir,
            map_name=map_name,
            map_schedule=map_schedule,
            enable_3d_camera=False,
        )

        # Separate video manifest from agent results
        videos_entry = None
        agent_results = []
        for r in results:
            if "_videos" in r:
                videos_entry = r["_videos"]
            else:
                agent_results.append(r)

        _enrich_results(agent_results, submission_ids, uids, names)
        video_urls = _build_video_urls(match_id, videos_entry)

        return {
            "match_id": match_id,
            "results": agent_results,
            "video_urls": video_urls,
        }
    else:
        # Multi-agent race
        agent_info = []
        for i, sid in enumerate(submission_ids):
            agent_info.append({
                "submission_id": sid,
                "agent_dir": agent_dirs[i],
            })
        results = evaluate_multi_agent(
            agent_info, num_episodes=num_episodes, seed=seed, map_name=map_name
        )
        _enrich_results(results, submission_ids, uids, names)

        return {
            "match_id": match_id,
            "results": results,
            "video_urls": None,
        }


def _update_highlights(match_id, data):
    """Check if any episode in this match is a new speed highlight for each agent.

    For each agent, find their fastest episode in this match. If it beats
    their current highlight, write preliminary metadata and queue a
    re-render (1 episode with BEV + 3D camera) on that map.

    Directories are keyed by sha256(uid)[:12] so UIDs are never exposed.
    """
    results = data.get("results", [])
    if not results:
        return

    # Check if match is ranked and get config for agent_dirs/seed
    try:
        conn = db.get_db()
        match_row = conn.execute(
            "SELECT ranked, config_json FROM matches WHERE id=?", (match_id,)
        ).fetchone()
        conn.close()
        if not match_row or not match_row["ranked"]:
            return
    except Exception:
        logger.debug("Highlight: could not check ranked status for match %d", match_id)
        return

    try:
        match_config = json.loads(match_row["config_json"]) if match_row["config_json"] else {}
    except (json.JSONDecodeError, TypeError):
        match_config = {}

    config_sub_ids = match_config.get("submission_ids", [])
    config_agent_dirs = match_config.get("agent_dirs", [])
    seed = match_config.get("seed", 0)

    for r in results:
        details = r.get("details", {})
        speeds = details.get("speeds", [])
        map_schedule = details.get("map_schedule", [])
        if not speeds:
            continue

        best_ep_idx = max(range(len(speeds)), key=lambda i: speeds[i])
        best_speed = speeds[best_ep_idx]
        if best_speed <= 0:
            continue

        uid = r.get("uid", "")
        if not uid:
            continue
        submission_id = r.get("submission_id")
        agent_name = r.get("name", "Unknown")

        # Determine opponent info
        opponent_name = "Unknown"
        opponent_submission_id = None
        for other in results:
            if other.get("submission_id") != submission_id:
                opponent_name = other.get("name", "Unknown")
                opponent_submission_id = other.get("submission_id")
                break

        map_name = map_schedule[best_ep_idx] if best_ep_idx < len(map_schedule) else "unknown"

        dir_key = hashlib.sha256(str(uid).encode()).hexdigest()[:12]
        highlight_dir = os.path.join(VIDEO_DIR, "highlight", dir_key)
        meta_path = os.path.join(highlight_dir, "meta.json")
        current_best = 0.0
        if os.path.exists(meta_path):
            try:
                with open(meta_path, "r") as f:
                    current_meta = json.load(f)
                current_best = current_meta.get("avg_speed", 0.0)
            except (json.JSONDecodeError, OSError):
                pass

        if best_speed <= current_best:
            continue

        # Resolve agent_dirs for both agents from match config
        agent_dir_self = None
        agent_dir_opponent = None
        for i, sid in enumerate(config_sub_ids):
            if i < len(config_agent_dirs):
                if sid == submission_id:
                    agent_dir_self = config_agent_dirs[i]
                elif sid == opponent_submission_id:
                    agent_dir_opponent = config_agent_dirs[i]

        if not agent_dir_self or not agent_dir_opponent:
            logger.warning("Highlight: could not resolve agent dirs for sub %d", submission_id)
            continue

        # Write preliminary metadata (no videos yet — render pending)
        try:
            os.makedirs(highlight_dir, exist_ok=True)
            # Remove old video files
            for old_file in glob.glob(os.path.join(highlight_dir, "*.mp4")):
                os.remove(old_file)
            meta = {
                "agent_name": agent_name,
                "submission_id": submission_id,
                "match_id": match_id,
                "episode_idx": best_ep_idx,
                "avg_speed": best_speed,
                "map_name": map_name,
                "opponent_name": opponent_name,
                "bev_filename": None,
                "cam_filename": None,
                "render_pending": True,
            }
            with open(meta_path, "w") as f:
                json.dump(meta, f, indent=2)
        except Exception:
            logger.exception("Failed to write highlight meta for sub %d", submission_id)
            continue

        # Queue re-render with BEV + 3D camera
        render_request = {
            "dir_key": dir_key,
            "highlight_dir": highlight_dir,
            "agent_dir_a": agent_dir_self,
            "agent_dir_b": agent_dir_opponent,
            "submission_id_a": submission_id,
            "submission_id_b": opponent_submission_id,
            "map_name": map_name,
            "seed": seed,
            "match_id": match_id,
            "best_speed": best_speed,
            "agent_name": agent_name,
        }
        with _highlight_render_lock:
            _highlight_render_queue.append(render_request)
        logger.info(
            "Highlight queued render: %s (sub %d) — match %d, speed %.1f km/h, map=%s",
            agent_name, submission_id, match_id, best_speed, map_name,
        )


# ── Highlight render infrastructure ───────────────────────────────────

# Module-level queue for pending highlight re-renders
_highlight_render_queue = []
_highlight_render_lock = threading.Lock()

# Counter for assigning unique IDs to highlight render jobs
_highlight_render_counter = 0


def _run_highlight_render_in_process(render_config, result_queue):
    """Run a 1-episode race with BEV + 3D camera for highlight video.

    Runs in a dedicated spawned process for clean GPU/OpenGL state.
    """
    try:
        _setup_gpu_environment(render_config.get("gpu_id"))

        video_dir = render_config["video_dir"]
        os.makedirs(video_dir, exist_ok=True)

        # Suppress stdout/stderr from student code
        old_stdout, old_stderr = sys.stdout, sys.stderr
        devnull = open(os.devnull, "w")
        sys.stdout = devnull
        sys.stderr = devnull

        try:
            from .evaluator import evaluate_submission_pair

            evaluate_submission_pair(
                render_config["agent_dir_a"],
                render_config["agent_dir_b"],
                render_config["submission_id_a"],
                render_config["submission_id_b"],
                num_episodes=1,
                seed=render_config["seed"],
                video_dir=video_dir,
                map_name=render_config["map_name"],
                enable_3d_camera=True,
            )
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            devnull.close()

        result_queue.put(("success", render_config))
    except Exception as e:
        result_queue.put(("error", f"{e}\n{traceback.format_exc()}"))


def _finalize_highlight_render(render_config):
    """Copy rendered BEV + cam videos from temp dir to highlight dir, update meta."""
    highlight_dir = render_config["highlight_dir"]
    video_dir = render_config["video_dir"]
    match_id = render_config["match_id"]
    best_speed = render_config["best_speed"]

    meta_path = os.path.join(highlight_dir, "meta.json")

    # Guard: if meta was updated with a higher speed while we were rendering, skip
    if os.path.exists(meta_path):
        try:
            with open(meta_path, "r") as f:
                current_meta = json.load(f)
            if current_meta.get("avg_speed", 0.0) > best_speed:
                logger.info(
                    "Highlight finalize skipped: rendered speed %.1f < current %.1f",
                    best_speed, current_meta["avg_speed"],
                )
                shutil.rmtree(video_dir, ignore_errors=True)
                return
        except (json.JSONDecodeError, OSError):
            pass

    bev_src = os.path.join(video_dir, "bev_ep0.mp4")
    cam_src = os.path.join(video_dir, "cam_ep0.mp4")

    bev_filename = f"bev_match{match_id}_speed{best_speed:.1f}.mp4" if os.path.exists(bev_src) else None
    cam_filename = f"cam_match{match_id}_speed{best_speed:.1f}.mp4" if os.path.exists(cam_src) else None

    # Copy videos to highlight dir
    if bev_filename:
        shutil.copy2(bev_src, os.path.join(highlight_dir, bev_filename))
    if cam_filename:
        shutil.copy2(cam_src, os.path.join(highlight_dir, cam_filename))

    # Update metadata with video filenames
    if os.path.exists(meta_path):
        try:
            with open(meta_path, "r") as f:
                meta = json.load(f)
        except (json.JSONDecodeError, OSError):
            meta = {}
    else:
        meta = {}

    meta["bev_filename"] = bev_filename
    meta["cam_filename"] = cam_filename
    meta.pop("render_pending", None)
    with open(meta_path, "w") as f:
        json.dump(meta, f, indent=2)

    # Clean up temp render dir
    shutil.rmtree(video_dir, ignore_errors=True)

    logger.info(
        "Highlight render complete: %s — bev=%s cam=%s",
        render_config.get("agent_name", "?"), bev_filename, cam_filename,
    )


class WorkerManager:
    """Manages per-match worker processes for running race matches.

    Uses individual multiprocessing.Process per match (not a pool) so that:
    - CUDA_VISIBLE_DEVICES is correctly applied in each fresh process.
    - GPU memory is fully released when the process exits.
    """

    def __init__(self):
        self._poll_thread = None
        self._stop_event = threading.Event()
        # match_id -> (Process, result_queue, submit_time)
        self._active_processes = {}
        # render_id -> (Process, result_queue, submit_time, render_config)
        self._active_highlight_renders = {}
        self._lock = threading.Lock()
        self._mp_context = multiprocessing.get_context("spawn")

    def start(self):
        """Start the worker manager: requeue stuck matches, start polling."""
        db.requeue_running_matches()

        self._stop_event.clear()
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()
        logger.info("WorkerManager started with %d max workers", MAX_WORKERS)

    def shutdown(self):
        """Signal stop, terminate remaining processes, join poll thread."""
        self._stop_event.set()
        with self._lock:
            for mid, (proc, _q, _t) in list(self._active_processes.items()):
                if proc.is_alive():
                    proc.terminate()
                proc.join(timeout=10)
            for rid, (proc, _q, _t, _cfg) in list(self._active_highlight_renders.items()):
                if proc.is_alive():
                    proc.terminate()
                proc.join(timeout=10)
        if self._poll_thread:
            self._poll_thread.join(timeout=10)
        logger.info("WorkerManager shut down")

    def _poll_loop(self):
        """Poll for completed processes, timeouts, and new matches."""
        while not self._stop_event.is_set():
            try:
                self._collect_completed()
                self._collect_completed_highlight_renders()
                self._check_timeouts()
                self._try_claim_matches()
                self._try_claim_highlight_renders()
            except Exception:
                logger.exception("Error in poll loop")
            self._stop_event.wait(WORKER_POLL_INTERVAL)

    def _collect_completed(self):
        """Check for finished processes and handle their results."""
        with self._lock:
            done_ids = [
                mid for mid, (proc, _q, _t) in self._active_processes.items()
                if not proc.is_alive()
            ]

        for mid in done_ids:
            with self._lock:
                proc, result_queue, _submit_time = self._active_processes.pop(mid)
            proc.join()

            try:
                status, data = result_queue.get_nowait()
            except Exception:
                db.mark_match_failed(mid, "Worker process died without returning results")
                logger.error("Match %d: worker process died unexpectedly", mid)
                continue

            if status == "error":
                db.mark_match_failed(mid, data)
                logger.error("Match %d failed: %s", mid, data[:200])
            else:
                try:
                    db.save_match_results(
                        mid, data["results"], data.get("video_urls")
                    )
                    logger.info("Match %d completed successfully", mid)
                    try:
                        _update_highlights(mid, data)
                    except Exception:
                        logger.exception("Match %d: highlight update failed (non-fatal)", mid)
                except Exception as e:
                    logger.error("Match %d: failed to save results: %s", mid, e)
                    try:
                        db.mark_match_failed(mid, f"Failed to save results: {e}")
                    except Exception:
                        logger.exception("Match %d: also failed to mark as failed", mid)

    def _check_timeouts(self):
        """Terminate processes that have exceeded EVAL_TIMEOUT_SECONDS."""
        now = time.monotonic()
        with self._lock:
            for match_id, (proc, _q, submit_time) in list(self._active_processes.items()):
                elapsed = now - submit_time
                if elapsed > EVAL_TIMEOUT_SECONDS:
                    logger.warning(
                        "Match %d timed out after %.0fs, terminating process",
                        match_id, elapsed,
                    )
                    proc.terminate()
                    proc.join(timeout=5)
                    if proc.is_alive():
                        proc.kill()
                        proc.join(timeout=5)
                    db.mark_match_failed(
                        match_id,
                        f"Evaluation timed out after {EVAL_TIMEOUT_SECONDS}s",
                    )
                    del self._active_processes[match_id]

    def _try_claim_matches(self):
        """Claim queued matches up to available capacity."""
        with self._lock:
            available = MAX_WORKERS - len(self._active_processes) - len(self._active_highlight_renders)

        # Claim up to available slots
        for _ in range(available):
            match = db.claim_next_queued_match()
            if match is None:
                break

            match_id = match["id"]
            try:
                config = json.loads(match["config_json"]) if match["config_json"] else {}
            except (json.JSONDecodeError, TypeError):
                db.mark_match_failed(match_id, "Invalid match config_json")
                continue

            # Determine video dir
            video_dir = os.path.join(VIDEO_DIR, str(match_id))

            # Assign a GPU via round-robin if GPU mode is enabled
            gpu_id = None
            if USE_GPU and NUM_GPUS > 0:
                gpu_id = match_id % NUM_GPUS

            match_config = {
                "match_id": match_id,
                "match_type": match["match_type"],
                "submission_ids": config.get("submission_ids", []),
                "agent_dirs": config.get("agent_dirs", []),
                "uids": config.get("uids", []),
                "names": config.get("names", []),
                "num_episodes": match["num_episodes"],
                "seed": config.get("seed", 0),
                "video_dir": video_dir,
                "map_name": config.get("map_name", "circuit"),
                "map_schedule": config.get("map_schedule"),
                "gpu_id": gpu_id,
            }

            result_queue = self._mp_context.Queue()
            proc = self._mp_context.Process(
                target=_run_match_in_process,
                args=(match_config, result_queue),
            )
            proc.start()

            with self._lock:
                self._active_processes[match_id] = (proc, result_queue, time.monotonic())

            logger.info("Spawned process for match %d (gpu=%s, pid=%d)",
                        match_id, gpu_id, proc.pid)

    # ── Highlight render lifecycle ────────────────────────────────────

    def _collect_completed_highlight_renders(self):
        """Check for finished highlight render processes and finalize videos."""
        global _highlight_render_counter
        with self._lock:
            done_ids = [
                rid for rid, (proc, _q, _t, _cfg) in self._active_highlight_renders.items()
                if not proc.is_alive()
            ]

        for rid in done_ids:
            with self._lock:
                proc, result_queue, _submit_time, render_cfg = self._active_highlight_renders.pop(rid)
            proc.join()

            try:
                status, data = result_queue.get_nowait()
            except Exception:
                logger.error("Highlight render %s: process died unexpectedly", rid)
                continue

            if status == "error":
                logger.error("Highlight render %s failed: %s", rid, str(data)[:200])
            else:
                try:
                    _finalize_highlight_render(data)
                except Exception:
                    logger.exception("Highlight render %s: finalize failed", rid)

    def _try_claim_highlight_renders(self):
        """Spawn processes for pending highlight renders (shares capacity with matches)."""
        global _highlight_render_counter
        with self._lock:
            total_active = len(self._active_processes) + len(self._active_highlight_renders)
            available = MAX_WORKERS - total_active

        if available <= 0:
            return

        with _highlight_render_lock:
            to_claim = _highlight_render_queue[:available]
            del _highlight_render_queue[:len(to_claim)]

        for req in to_claim:
            # Skip render if a newer highlight has already been written
            meta_path = os.path.join(req["highlight_dir"], "meta.json")
            if os.path.exists(meta_path):
                try:
                    with open(meta_path, "r") as f:
                        current_meta = json.load(f)
                    if current_meta.get("avg_speed", 0.0) > req["best_speed"]:
                        logger.info(
                            "Highlight render skipped for %s: queued speed %.1f < current %.1f",
                            req.get("agent_name", "?"), req["best_speed"],
                            current_meta["avg_speed"],
                        )
                        continue
                except (json.JSONDecodeError, OSError):
                    pass

            _highlight_render_counter += 1
            render_id = f"hl_{_highlight_render_counter}"

            # Assign GPU
            gpu_id = None
            if USE_GPU and NUM_GPUS > 0:
                gpu_id = _highlight_render_counter % NUM_GPUS

            # Use a temp dir for the render output (inside highlight dir)
            # render_video_dir = os.path.join(req["highlight_dir"], "_render_tmp")
            render_video_dir = os.path.join(req["highlight_dir"], f"_render_tmp_{render_id}")
            req["video_dir"] = render_video_dir
            req["gpu_id"] = gpu_id

            result_queue = self._mp_context.Queue()
            proc = self._mp_context.Process(
                target=_run_highlight_render_in_process,
                args=(req, result_queue),
            )
            proc.start()

            with self._lock:
                self._active_highlight_renders[render_id] = (
                    proc, result_queue, time.monotonic(), req,
                )

            logger.info(
                "Spawned highlight render %s for %s (gpu=%s, pid=%d)",
                render_id, req.get("agent_name", "?"), gpu_id, proc.pid,
            )


# Module-level singleton
worker_manager = WorkerManager()
