"""
Launch the evaluation server.

Usage:
    python run_server.py
    python run_server.py --port 8000 --host 0.0.0.0
"""

import argparse

import uvicorn


def main():
    parser = argparse.ArgumentParser(description="Start the racing evaluation server")
    parser.add_argument("--host", type=str, default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true", help="Auto-reload on code changes")
    args = parser.parse_args()

    print(f"Starting Racing Evaluation Server at http://{args.host}:{args.port}")
    uvicorn.run(
        "backend.app:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
    )


if __name__ == "__main__":
    main()
