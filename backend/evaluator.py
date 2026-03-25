"""
Race evaluator - runs multi-agent races between submitted agents.

Loads agent policies, runs them in MultiAgentRacingEnv, and returns results.
Optionally records BEV and 3D camera videos.
"""

import importlib.util
import logging
import os
import sys
import time
import traceback
from typing import Dict, List, Optional
from metadrive.component.sensors.lidar import Lidar
from metadrive.component.sensors.rgb_camera import RGBCamera
from metadrive.obs.state_obs import LidarStateObservation

import numpy as np

logger = logging.getLogger(__name__)

# Fixed BEV colors per agent slot (RGB 0-1, matching MetaDrive's palette).
# These override the random colors so agents have consistent colors across episodes.
AGENT_SLOT_COLORS = [
    (0.00392, 0.45098, 0.69804),   # blue
    (0.92549, 0.88235, 0.20000),   # yellow
    (0.87059, 0.56078, 0.01961),   # orange
    (0.00784, 0.61961, 0.45098),   # teal
    (0.83529, 0.36863, 0.00000),   # red-orange
    (0.80000, 0.47059, 0.73725),   # pink
    (0.79216, 0.56863, 0.38039),   # brown
    (0.98431, 0.68627, 0.89412),   # light pink
    (0.58039, 0.58039, 0.58039),   # gray
    (0.33725, 0.70588, 0.91373),   # sky blue
]


def _rgb_to_css(rgb_01):
    """Convert (r, g, b) floats in [0,1] to CSS rgb string."""
    return "rgb({},{},{})".format(
        int(round(rgb_01[0] * 255)),
        int(round(rgb_01[1] * 255)),
        int(round(rgb_01[2] * 255)),
    )


def load_policy_from_dir(agent_dir: str):
    """Dynamically load a Policy class from an agent directory."""
    agent_py = os.path.join(agent_dir, "agent.py")
    if not os.path.exists(agent_py):
        raise FileNotFoundError(f"No agent.py found in {agent_dir}")

    module_name = f"agent_{os.path.basename(agent_dir)}_{id(agent_dir)}"
    spec = importlib.util.spec_from_file_location(module_name, agent_py)
    module = importlib.util.module_from_spec(spec)

    old_path = sys.path.copy()
    sys.path.insert(0, os.path.abspath(agent_dir))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path = old_path

    if not hasattr(module, "Policy"):
        raise AttributeError(f"No Policy class found in {agent_py}")

    policy = module.Policy()
    _maybe_move_policy_to_gpu(policy)
    return policy


def _maybe_move_policy_to_gpu(policy):
    """Move any nn.Module attributes in the policy to GPU if available.

    Wraps each module's forward() so that CPU input tensors (including nested
    tuples like LSTM hidden states) are automatically moved to GPU.  Outputs
    stay on GPU so that hidden states passed back in on the next call remain
    on the correct device.

    The policy's __call__ is also wrapped to ensure the final action returned
    to the evaluator is always a CPU numpy array (so student .numpy() works).
    """
    from .config import USE_GPU
    if not USE_GPU:
        return

    try:
        import torch
        import torch.nn as nn
    except ImportError:
        return

    if not torch.cuda.is_available():
        return

    device = torch.device("cuda")

    moved_any = False
    for attr_name in list(vars(policy)):
        attr = getattr(policy, attr_name)
        if isinstance(attr, nn.Module):
            try:
                attr.to(device)
                _wrap_forward_for_auto_device(attr, device)
                logger.info("Moved policy.%s to %s", attr_name, device)
                moved_any = True
            except Exception as e:
                logger.warning(
                    "[GPU] Failed to move policy.%s to %s: %s  "
                    "-- falling back to CPU for this attribute.",
                    attr_name, device, e,
                )

    if moved_any:
        _wrap_policy_call_for_cpu_output(policy)


def _move_to_device(obj, device):
    """Recursively move tensors (and tuples/lists of tensors) to device."""
    import torch
    if isinstance(obj, torch.Tensor):
        return obj.to(device) if obj.device != device else obj
    if isinstance(obj, tuple):
        return tuple(_move_to_device(x, device) for x in obj)
    if isinstance(obj, list):
        return [_move_to_device(x, device) for x in obj]
    return obj


def _wrap_forward_for_auto_device(module, device):
    """Wrap a module's forward() to auto-move all inputs (including nested
    tuples like LSTM hidden states) to the target device, and move all outputs
    back to CPU so that student code calling .numpy() works.

    Hidden states returned to CPU are fine because the next call's input
    wrapper will move them back to GPU via _move_to_device."""
    import torch
    cpu = torch.device("cpu")
    original_forward = module.forward

    def _wrapped_forward(*args, **kwargs):
        args = tuple(_move_to_device(a, device) for a in args)
        kwargs = {k: _move_to_device(v, device) for k, v in kwargs.items()}
        result = original_forward(*args, **kwargs)
        return _move_to_device(result, cpu)

    module.forward = _wrapped_forward


def _wrap_policy_call_for_cpu_output(policy):
    """Wrap the policy's __call__ so the action returned to the evaluator is
    always a CPU numpy array, even if the model produced a CUDA tensor."""
    import torch

    original_call = policy.__call__

    def _wrapped_call(obs):
        result = original_call(obs)
        # If the student's code already returned numpy/list, pass through.
        if isinstance(result, torch.Tensor):
            return result.detach().cpu().numpy()
        return result

    policy.__call__ = _wrapped_call

def _capture_metadrive_frame(env):
    """Capture the MetaDrive 3D rendered frame from the main camera."""
    try:
        img = env.main_camera.perceive(to_float=False)
        return img
    except Exception:
        return None

def run_race(
    agent_dirs: Dict[str, str],
    num_episodes: int = 5,
    horizon: int = 3000,
    seed: int = 0,
    video_dir: Optional[str] = None,
    enable_3d_camera: bool = False,
    map_name: str = "circuit",
    map_schedule: Optional[List[str]] = None,
) -> Dict[str, dict]:
    """
    Run a multi-agent race.

    Args:
        agent_dirs: Mapping of agent_slot (e.g. "agent0") to directory path.
        num_episodes: Number of race episodes to run (ignored if map_schedule set).
        horizon: Max steps per episode.
        seed: Random seed.
        video_dir: If set, record BEV (and optionally 3D camera) videos here.
        enable_3d_camera: If True and video_dir is set, also record 3D camera.
            Requires a display (opens a window).
        map_name: Track variant ("circuit", "oval", "speedway", "serpentine", "hairpin").
            Used for all episodes unless map_schedule is provided.
        map_schedule: Optional list of map names, one per episode. Overrides
            map_name and num_episodes. E.g. ["circuit","circuit","speedway","speedway"]
            runs 4 episodes, 2 on circuit then 2 on speedway.

    Returns:
        Dict mapping agent_slot to results dict containing:
            - rewards: list of episode rewards (from env's episode_reward)
            - route_completions: list of route completion ratios (from navigation)
            - speeds: list of average speeds per episode (km/h)
            - win_count: number of episodes won (highest episode reward)
            - arrive_count: number of episodes where agent arrived at destination
            - videos: dict of video file paths (if video_dir is set)
        Plus special keys:
            - _videos: video manifest (if video_dir is set)
            - _map_schedule: the actual map schedule used
    """
    from .config import (
        EPISODE_TIMEOUT_SECONDS, VIDEO_CAM_SIZE, VIDEO_CAPTURE_EVERY_N, VIDEO_FPS,
    )
    from .racing_maps import RACING_MAPS
    import metadrive.envs.marl_envs.marl_racing_env as _racing_mod

    num_agents = len(agent_dirs)
    agent_slots = sorted(agent_dirs.keys())

    # Load all policies
    policies = {}
    for slot in agent_slots:
        try:
            policies[slot] = load_policy_from_dir(agent_dirs[slot])
        except Exception as e:
            raise RuntimeError(f"Failed to load agent at {agent_dirs[slot]}: {e}")

    # Build the per-episode map schedule
    if map_schedule:
        num_episodes = len(map_schedule)
    else:
        map_schedule = [map_name] * num_episodes

    # Validate all maps in the schedule
    for m in set(map_schedule):
        if m not in RACING_MAPS:
            raise ValueError(f"Unknown map '{m}'. Must be one of: {list(RACING_MAPS.keys())}")

    # Base env config (map variant is handled by monkey-patching, not config)
    env_config = {
        "num_agents": num_agents,
        # "use_render": bool(video_dir and enable_3d_camera),
        "use_render": False,
        "image_observation": bool(enable_3d_camera),
        "agent_observation": LidarStateObservation,
        "crash_done": False,
        "crash_vehicle_done": False,
        "out_of_road_done": True,
        "allow_respawn": False,
        "horizon": horizon,
        "start_seed": seed,
        # set prefer_track_agent
        "prefer_track_agent": "agent0",
        "sensors": dict(
            lidar=(Lidar, ),
            # rgb_camera= (RGBCamera, 1920, 1080),
            main_camera= ()
        ),
    }
    if video_dir and enable_3d_camera:
        env_config["window_size"] = VIDEO_CAM_SIZE

    # Assign fixed colors per slot
    slot_colors = {}
    for i, slot in enumerate(agent_slots):
        slot_colors[slot] = AGENT_SLOT_COLORS[i % len(AGENT_SLOT_COLORS)]

    # Run episodes
    results = {
        slot: {
            "rewards": [],
            "route_completions": [],
            "speeds": [],
            "win_count": 0,
            "lose_count": 0,
            "arrive_count": 0,
            "color": _rgb_to_css(slot_colors[slot]),
        }
        for slot in agent_slots
    }

    _original_racing_map = _racing_mod.RacingMap
    env = None
    current_env_map = None
    recorder = None
    per_map_film_size = {}      # map_name -> (film_px, film_px)
    completed_episodes = 0
    timed_out_episodes = []

    try:
        for ep in range(num_episodes):
            ep_map = map_schedule[ep]

            # (Re)create env when the map changes
            if ep_map != current_env_map:
                if env is not None:
                    env.close()
                _racing_mod.RacingMap = RACING_MAPS[ep_map]
                env = _racing_mod.MultiAgentRacingEnv(env_config)
                current_env_map = ep_map

            obs_dict, info_dict = env.reset()

            # Override vehicle colors so they are consistent per slot across episodes
            for slot in agent_slots:
                if slot in env.agents:
                    env.agents[slot]._panda_color = slot_colors[slot]

            # Compute BEV film_size for this map (once per unique map)
            if video_dir and ep_map not in per_map_film_size:
                bbox = env.current_map.road_network.get_bounding_box()
                x_extent = bbox[1] - bbox[0]
                y_extent = bbox[3] - bbox[2]
                max_extent = max(x_extent, y_extent)
                film_px = int(np.ceil(1.15 * max_extent)) + 10
                per_map_film_size[ep_map] = (film_px, film_px)

            # Create recorder once (after first map provides a size)
            if video_dir and recorder is None and ep_map in per_map_film_size:
                from .video_recorder import RaceVideoRecorder
                recorder = RaceVideoRecorder(
                    video_dir=video_dir,
                    fps=VIDEO_FPS,
                    capture_every_n=VIDEO_CAPTURE_EVERY_N,
                    bev_size=per_map_film_size[ep_map],
                    cam_size=VIDEO_CAM_SIZE if enable_3d_camera else None,
                )

            # Update recorder's bev_size to match this episode's map
            # (each episode creates its own video writer in begin_episode)
            if recorder:
                recorder.bev_size = per_map_film_size.get(ep_map, recorder.bev_size)

            # Reset all policies
            for policy in policies.values():
                if hasattr(policy, "reset"):
                    policy.reset()

            if recorder:
                recorder.begin_episode(ep)

            # Per-episode accumulators
            ep_speeds = {slot: [] for slot in agent_slots}
            ep_route_completions = {slot: 0.0 for slot in agent_slots}
            ep_episode_rewards = {slot: 0.0 for slot in agent_slots}
            ep_arrive = {slot: False for slot in agent_slots}
            ep_arrive_step = {slot: None for slot in agent_slots}
            step_count = 0
            done_all = False
            done_agents = set()
            ep_start_time = time.monotonic()
            ep_timed_out = False

            # Track per-slot error counts to avoid flooding the log
            _policy_errors = {slot: 0 for slot in agent_slots}

            while not done_all:
                actions = {}
                for slot in list(env.agents.keys()):
                    if slot in policies and slot in obs_dict:
                        try:
                            actions[slot] = policies[slot](obs_dict[slot])
                        except Exception as exc:
                            actions[slot] = np.array([0.0, 0.0], dtype=np.float32)
                            _policy_errors[slot] += 1
                            # Log first error in full, then summary every 100 steps
                            if _policy_errors[slot] == 1:
                                logger.warning(
                                    "[%s] Policy __call__ raised an exception "
                                    "(defaulting to [0,0]). This may indicate a "
                                    "CUDA / device mismatch. Full traceback:\n%s",
                                    slot, traceback.format_exc(),
                                )
                            elif _policy_errors[slot] % 100 == 0:
                                logger.warning(
                                    "[%s] Policy __call__ has failed %d times "
                                    "(latest: %s). Agent is stuck idle.",
                                    slot, _policy_errors[slot], exc,
                                )
                    else:
                        actions[slot] = np.array([0.0, 0.0], dtype=np.float32)

                obs_dict, rewards, terms, truncs, infos = env.step(actions)
                step_count += 1

                # Collect per-step metrics from info
                for slot in agent_slots:
                    if slot in infos:
                        info = infos[slot]
                        ep_speeds[slot].append(info.get("speed_km_h", 0.0))
                        ep_episode_rewards[slot] = info.get(
                            "episode_reward", ep_episode_rewards[slot]
                        )
                        if info.get("arrive_dest", False) and not ep_arrive[slot]:
                            ep_arrive[slot] = True
                            ep_arrive_step[slot] = step_count

                # Read route completion from live vehicles
                for slot in agent_slots:
                    if slot in env.agents:
                        try:
                            rc = env.agents[slot].navigation.route_completion
                            ep_route_completions[slot] = rc
                        except Exception:
                            pass

                # Track individually terminated agents
                for slot in agent_slots:
                    if terms.get(slot, False) or truncs.get(slot, False):
                        done_agents.add(slot)

                # Record video frames
                if recorder:
                    ep_bev = per_map_film_size.get(ep_map, recorder.bev_size)
                    try:
                        bev_frame = env.render(
                            mode="topdown",
                            film_size=ep_bev,
                            screen_size=ep_bev,
                            scaling=1,
                            target_agent_heading_up=False,
                            window=False,
                        )
                        recorder.add_bev_frame(bev_frame)
                    except Exception:
                        pass  # BEV rendering failure is non-fatal

                    if enable_3d_camera:
                        try:
                            cam = env.main_camera
                            if cam is not None:
                                cam_frame = cam.perceive(to_float=False)
                                cam_frame = cam_frame[..., ::-1].copy()
                                recorder.add_cam_frame(cam_frame)
                        except Exception:
                            pass

                done_all = (
                    terms.get("__all__", False)
                    or truncs.get("__all__", False)
                    or done_agents >= set(agent_slots)
                )

                # Per-episode wall-clock timeout
                if not done_all and (time.monotonic() - ep_start_time) > EPISODE_TIMEOUT_SECONDS:
                    ep_timed_out = True
                    print(f"[TIMEOUT] Episode {ep} timed out after {EPISODE_TIMEOUT_SECONDS}s "
                          f"(step {step_count}). Skipping this episode.")
                    break

            if recorder:
                recorder.end_episode()

            # Skip timed-out episodes — don't count them in results
            if ep_timed_out:
                timed_out_episodes.append(ep)
                continue

            completed_episodes += 1

            # Record episode results
            for slot in agent_slots:
                avg_speed = float(np.mean(ep_speeds[slot])) if ep_speeds[slot] else 0.0
                results[slot]["rewards"].append(ep_episode_rewards[slot])
                results[slot]["route_completions"].append(ep_route_completions[slot])
                results[slot]["speeds"].append(avg_speed)
                if ep_arrive[slot]:
                    results[slot]["arrive_count"] += 1

            # Determine episode winner by who arrives at destination first.
            # If both arrive on the same step, both win.
            # If neither arrives, no winner (both lose).
            arrived_slots = [s for s in agent_slots if ep_arrive[s]]
            if arrived_slots:
                min_step = min(ep_arrive_step[s] for s in arrived_slots)
                winners = [s for s in arrived_slots if ep_arrive_step[s] == min_step]
                losers = [s for s in agent_slots if s not in winners]
                for s in winners:
                    results[s]["win_count"] += 1
                for s in losers:
                    results[s]["lose_count"] += 1
            else:
                # No one arrived - all lose
                for s in agent_slots:
                    results[s]["lose_count"] += 1

    finally:
        _racing_mod.RacingMap = _original_racing_map
        if env is not None:
            env.close()

    # Attach video manifest and map schedule
    if recorder:
        results["_videos"] = recorder.get_manifest()
    results["_map_schedule"] = map_schedule
    results["_completed_episodes"] = completed_episodes
    results["_timed_out_episodes"] = timed_out_episodes

    return results


def _extract_race_metadata(race_results, default_episodes):
    """Pop special metadata keys from race_results dict.

    Returns (videos, schedule, completed_episodes, timed_out_episodes).
    Raises RuntimeError if all episodes timed out.
    """
    videos = race_results.pop("_videos", None)
    schedule = race_results.pop("_map_schedule", None)
    completed = race_results.pop("_completed_episodes", default_episodes)
    timed_out = race_results.pop("_timed_out_episodes", [])

    if completed == 0:
        from .config import EPISODE_TIMEOUT_SECONDS
        raise RuntimeError(
            f"All {len(timed_out)} episodes timed out "
            f"(limit: per-episode {EPISODE_TIMEOUT_SECONDS}s). No results to record."
        )
    return videos, schedule, completed, timed_out


def _rank_and_format(race_results, slot_to_sub, extra_details=None):
    """Rank agents by win count (then avg reward) and format results.

    Args:
        race_results: dict mapping slot -> per-agent result dict.
        slot_to_sub: dict mapping slot -> submission_id.
        extra_details: optional dict of extra fields to merge into each result's details.

    Returns list of result dicts ready for save_match_results().
    """
    ranked = sorted(
        race_results.keys(),
        key=lambda s: (race_results[s]["win_count"], np.mean(race_results[s]["rewards"])),
        reverse=True,
    )
    formatted = []
    for rank_idx, slot in enumerate(ranked):
        r = race_results[slot]
        details = {
            "rewards": [float(x) for x in r["rewards"]],
            "route_completions": [float(x) for x in r["route_completions"]],
            "speeds": [float(x) for x in r["speeds"]],
            "arrive_count": r["arrive_count"],
        }
        if extra_details:
            details.update(extra_details)
        formatted.append({
            "submission_id": slot_to_sub[slot],
            "agent_slot": slot,
            "color": r["color"],
            "avg_reward": float(np.mean(r["rewards"])),
            "avg_route_completion": float(np.mean(r["route_completions"])),
            "avg_speed": float(np.mean(r["speeds"])),
            "win_count": r["win_count"],
            "lose_count": r["lose_count"],
            "rank": rank_idx + 1,
            "details": details,
        })
    return formatted


def evaluate_submission_pair(
    agent_dir_a: str,
    agent_dir_b: str,
    submission_id_a: int,
    submission_id_b: int,
    num_episodes: int = 5,
    seed: int = 0,
    video_dir: Optional[str] = None,
    enable_3d_camera: bool = False,
    map_name: str = "circuit",
    map_schedule: Optional[List[str]] = None,
) -> List[dict]:
    """
    Run a 1v1 race between two agents and return formatted results.

    Returns list of result dicts ready for save_match_results().
    """
    agent_dirs = {"agent0": agent_dir_a, "agent1": agent_dir_b}
    race_results = run_race(
        agent_dirs,
        num_episodes=num_episodes,
        seed=seed,
        video_dir=video_dir,
        enable_3d_camera=enable_3d_camera,
        map_name=map_name,
        map_schedule=map_schedule,
    )

    videos, actual_schedule, completed_episodes, timed_out_episodes = \
        _extract_race_metadata(race_results, num_episodes)

    slot_to_sub = {"agent0": submission_id_a, "agent1": submission_id_b}
    formatted = _rank_and_format(race_results, slot_to_sub, extra_details={
        "map_schedule": actual_schedule,
        "completed_episodes": completed_episodes,
        "timed_out_episodes": timed_out_episodes,
    })

    if videos:
        formatted.append({"_videos": videos})

    return formatted


def evaluate_multi_agent(
    agent_info: List[dict],
    num_episodes: int = 5,
    seed: int = 0,
    map_name: str = "circuit",
) -> List[dict]:
    """
    Run a multi-agent race.

    Args:
        agent_info: List of dicts with 'submission_id' and 'agent_dir'.
        num_episodes: Number of episodes.
        seed: Random seed.
        map_name: Track variant.

    Returns list of result dicts ready for save_match_results().
    """
    agent_dirs = {}
    slot_to_sub = {}
    for i, info in enumerate(agent_info):
        slot = f"agent{i}"
        agent_dirs[slot] = info["agent_dir"]
        slot_to_sub[slot] = info["submission_id"]

    race_results = run_race(agent_dirs, num_episodes=num_episodes, seed=seed, map_name=map_name)
    _extract_race_metadata(race_results, num_episodes)

    return _rank_and_format(race_results, slot_to_sub)
