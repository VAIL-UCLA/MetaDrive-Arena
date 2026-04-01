![](assets/MetaDrive_Arena_logo.png)
# MetaDrive Arena &nbsp;[![Website](https://img.shields.io/badge/Project-Website-blue)](https://vail-ucla.github.io/MetaDrive-Arena/)

A FastAPI-based evaluation server for multi-agent racing competitions built on top of the [MetaDrive simulator](https://github.com/metadriverse/metadrive). Students upload trained agents which are matched against each other in 1v1 races, with results tracked on a live leaderboard.

A [student starter codebase](student_starter/) is provided, which includes a simple baseline agent and training script. Students can modify and train their own agents, then submit them to the server for evaluation.

<video src="https://github.com/user-attachments/assets/87834604-811b-412c-b926-980d6ff8e9ce" width="1162" height="926" controls></video>

## Past Competitions

| Round | Leaderboard |
|---------|-------------|
| Winter 2026 | [Public Round](https://vail-ucla.github.io/MetaDrive-Arena/26winter/leaderboard_26w_public.html) / [Final Round](https://vail-ucla.github.io/MetaDrive-Arena/26winter/leaderboard_26w_final.html) |

## Quick Start

### 0. Set Up the Environment

```bash
conda env create -f environment.yml
conda activate metadrive_arena
```

### 1. Launch the Server

```bash
python run_server.py
```

Options:

```bash
python run_server.py --host 0.0.0.0 --port 8000
python run_server.py --reload  # auto-reload on code changes (dev mode)
```

The web UI is served at `http://<host>:<port>/`.

### 2. Create an Admin User

```bash
python -m backend.manage_users create-admin admin@example.com Admin User
```

This prints a token to the console. Use it to log in via the web UI.

### 3. Import Students

```bash
python -m backend.manage_users import-roster roster.csv
```

The CSV must have columns: `Email`, `First Name`, `Last Name`, `SID`. Each student gets a unique auth token generated automatically.

### 4. Export Tokens

```bash
python -m backend.manage_users export-tokens tokens.csv
```

Distribute the resulting CSV to students so they can log in.

## User Management

All commands are run from the project root directory.

```bash
# Import students from a roster CSV
python -m backend.manage_users import-roster roster.csv

# Create an admin user
python -m backend.manage_users create-admin admin@example.com Admin User

# Add a single student
python -m backend.manage_users add-user student@example.com First Last --uid 123456789

# Add a user as admin
python -m backend.manage_users add-user ta@example.com TA Name --role admin

# Export all user tokens to CSV
python -m backend.manage_users export-tokens tokens.csv

# Import users from a previously exported tokens CSV (restores after DB reinit)
python -m backend.manage_users import-tokens tokens.csv

# Reset a user's token
python -m backend.manage_users reset-token student@example.com

# List all users
python -m backend.manage_users list-users
```

## Configuration

All server settings are in [`backend/config.py`](backend/config.py):

| Setting | Default | Description |
|---------|---------|-------------|
| `EVAL_TIMEOUT_SECONDS` | 1800 | Overall match timeout (30 min) |
| `EPISODE_TIMEOUT_SECONDS` | 60 | Per-episode wall-clock timeout |
| `USE_GPU` | True | Enable GPU for student policy inference |
| `NUM_GPUS` | 8 | Number of available GPUs |
| `MAX_WORKERS` | 48 | Max concurrent race worker processes |
| `WORKER_POLL_INTERVAL` | 2.0 | Seconds between job queue polls |
| `AUTO_RACE_MAPS` | ["circuit", "oval", "serpentine", "hairpin"] | Maps for auto-races on upload |
| `AUTO_EPISODES_PER_MAP` | 2 | Episodes per map for auto-races on upload |
| `AUTO_RACE_SEED` | 0 | Default seed for auto-races |
| `MAX_UPLOAD_SIZE_MB` | 50 | Max agent zip file size |
| `STUDENT_MAX_EPISODES` | 3 | Max episodes students can request |
| `VIDEO_CAPTURE_EVERY_N` | 3 | Capture BEV frame every N steps |
| `VIDEO_FPS` | 30 | Video playback FPS |
| `VIDEO_CAM_SIZE` | (800, 600) | 3D camera resolution |

Directories (`UPLOAD_DIR`, `VIDEO_DIR`, `DB_PATH`, `FRONTEND_DIR`) are auto-derived from the project root and created on startup.

## Project Structure

```
evaluation_server_clean/
├── run_server.py              # Entry point
├── backend/
│   ├── app.py                 # FastAPI routes and API endpoints
│   ├── auth.py                # Token-based authentication
│   ├── config.py              # All server configuration
│   ├── database.py            # SQLite database layer
│   ├── evaluator.py           # Race evaluation engine
│   ├── gpu_mapping.py         # Dynamic EGL/GPU index detection
│   ├── manage_users.py        # CLI for user management
│   ├── racing_maps.py         # Custom track geometries
│   ├── video_recorder.py      # BEV and 3D camera video recording
│   └── worker.py              # Background job queue and process management
├── frontend/
│   ├── index.html             # Single-page web UI
│   └── static/
│       ├── app.js             # Frontend logic
│       └── style.css          # Styles
├── student_starter/            # Starter code for students
├── uploads/                   # Agent submissions (auto-created)
└── videos/                    # Match recordings (auto-created)
```

## Available Maps

Races can be run on different track geometries:

- **circuit** - Default MetaDrive racing map
- **oval** - Two long straights connected by wide curve
- **serpentine** - Alternating S-curves (tests steering consistency)
- **hairpin** - Tight U-turns with recovery straights (tests handling)

## Utilities

Scripts in [`utils/`](utils/) for administrative tasks.

- **`send_tokens.py`** - Email each student their unique auth token. Reads from an exported tokens CSV and sends via SMTP. Supports `--dry-run` to preview without sending.


## Acknowledgments

Designed and developed by [Matthew Leng](https://github.com/matthew-leng) and [Haoyuan Cai](https://github.com/victorique-de-blois). Built on top of the [MetaDrive simulator](https://github.com/metadriverse/metadrive).
