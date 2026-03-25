"""Configuration for the evaluation server."""

import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
VIDEO_DIR = os.path.join(BASE_DIR, "videos")
DB_PATH = os.path.join(BASE_DIR, "racing.db")
FRONTEND_DIR = os.path.join(BASE_DIR, "frontend")

# Evaluation settings
EVAL_TIMEOUT_SECONDS = 1800  # 30 min safety net (should never trigger with per-episode timeouts)
EPISODE_TIMEOUT_SECONDS = 60  # Per-episode wall-clock timeout; episode is skipped if exceeded

# GPU settings
USE_GPU = True                    # Enable GPU for student policy inference
NUM_GPUS = 8                      # Number of GPUs available (0-indexed: GPU 0..7)

# Job queue / worker settings
MAX_WORKERS = 48                 # Max concurrent race processes
WORKER_POLL_INTERVAL = 2.0       # Seconds between queue polls
AUTO_RACE_EPISODES = 3           # Episodes for auto-races on upload
AUTO_RACE_SEED = 0               # Default seed for auto-races
DB_BUSY_TIMEOUT_MS = 5000        # SQLite busy_timeout for concurrent writes

# Auto race settings
AUTO_RACE_MAPS = ["circuit", "oval", "serpentine", "hairpin"]
AUTO_EPISODES_PER_MAP = 2

# Upload limits
MAX_UPLOAD_SIZE_MB = 50

# Student race limits
STUDENT_MAX_EPISODES = 3

# Video recording settings
VIDEO_CAPTURE_EVERY_N = 3  # Capture frame every N env steps
VIDEO_FPS = 30
# BEV size is computed dynamically from map bounding box (scaling=1)
VIDEO_CAM_SIZE = (800, 600)

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(VIDEO_DIR, exist_ok=True)
