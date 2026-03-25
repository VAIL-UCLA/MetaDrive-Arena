"""
Video recorder for multi-agent races.

Captures BEV (bird's eye view) and optionally 3D camera frames during
race episodes and encodes them as MP4 videos using OpenCV.
After recording, videos are re-encoded to H.264 for browser compatibility.
"""

import os
import shutil
import subprocess
from typing import List, Optional, Tuple

import cv2
import numpy as np

class RaceVideoRecorder:
    """Records BEV and optional 3D camera video for a race.

    Usage:
        recorder = RaceVideoRecorder(video_dir="/path/to/videos/match_123")
        recorder.begin_episode(0)
        for step in race_loop:
            bev_frame = env.render(mode="topdown", ...)
            recorder.add_bev_frame(bev_frame)
            if cam_frame is not None:
                recorder.add_cam_frame(cam_frame)
        recorder.end_episode()
        video_manifest = recorder.get_manifest()
    """

    def __init__(
        self,
        video_dir: str,
        fps: int = 30,
        capture_every_n: int = 3,
        bev_size: Tuple[int, int] = (800, 800),
        cam_size: Optional[Tuple[int, int]] = None,
    ):
        """
        Args:
            video_dir: Directory to write video files.
            fps: Playback FPS of the output video.
            capture_every_n: Capture a frame every N env steps (1 = every step).
            bev_size: (width, height) of the BEV video.
            cam_size: (width, height) of the 3D camera video. None to auto-detect.
        """
        self.video_dir = video_dir
        self.fps = fps
        self.capture_every_n = capture_every_n
        self.bev_size = bev_size
        self.cam_size = cam_size

        os.makedirs(video_dir, exist_ok=True)

        self._step_counter = 0
        self._current_episode = -1
        self._bev_writer: Optional[cv2.VideoWriter] = None
        self._cam_writer: Optional[cv2.VideoWriter] = None
        self._manifest: dict = {}  # episode_idx -> {bev: path, cam: path}

    def begin_episode(self, episode_idx: int):
        """Start recording a new episode."""
        self._release_writers()
        self._current_episode = episode_idx
        self._step_counter = 0

        bev_path = os.path.join(self.video_dir, f"bev_ep{episode_idx}.mp4")
        self._bev_writer = self._make_writer(bev_path, self.bev_size)
        self._manifest[episode_idx] = {"bev": bev_path}

    def add_bev_frame(self, frame: np.ndarray):
        """Add a BEV frame. Called every env step; actual capture respects capture_every_n."""
        if self._bev_writer is None:
            return
        self._step_counter += 1
        if self._step_counter % self.capture_every_n != 0:
            return
        frame_bgr = self._prepare_frame(frame, self.bev_size)
        if frame_bgr is not None:
            self._bev_writer.write(frame_bgr)

    def add_cam_frame(self, frame: np.ndarray):
        """Add a 3D camera frame (optional)."""
        if frame is None:
            return
        # Lazily create cam writer on first frame
        if self._cam_writer is None:
            h, w = frame.shape[:2]
            size = self.cam_size or (w, h)
            cam_path = os.path.join(
                self.video_dir, f"cam_ep{self._current_episode}.mp4"
            )
            self._cam_writer = self._make_writer(cam_path, size)
            self._manifest[self._current_episode]["cam"] = cam_path
        if self._step_counter % self.capture_every_n != 0:
            return
        size = self.cam_size or (frame.shape[1], frame.shape[0])
        frame_bgr = self._prepare_frame(frame, size)
        if frame_bgr is not None:
            self._cam_writer.write(frame_bgr)

    def end_episode(self):
        """Finish recording the current episode and re-encode to H.264."""
        self._release_writers()
        self._reencode_episode(self._current_episode)

    def get_manifest(self) -> dict:
        """Return manifest of recorded video paths.

        Returns dict: {episode_idx: {"bev": "/abs/path.mp4", "cam": "/abs/path.mp4"}}
        """
        return self._manifest

    def _make_writer(
        self, path: str, size: Tuple[int, int]
    ) -> Optional[cv2.VideoWriter]:
        """Create a cv2.VideoWriter with H.264 codec, fallback to mp4v."""
        w, h = size
        for codec in ["mp4v"]:
            fourcc = cv2.VideoWriter_fourcc(*codec)
            writer = cv2.VideoWriter(path, fourcc, self.fps, (w, h))
            if writer.isOpened():
                return writer
            writer.release()
        print(f"[video_recorder] WARNING: could not create video writer for {path}")
        return None

    def _prepare_frame(
        self, frame: np.ndarray, target_size: Tuple[int, int]
    ) -> Optional[np.ndarray]:
        """Convert frame to BGR uint8 at target_size for cv2."""
        if frame is None or frame.size == 0:
            return None
        # Handle float frames
        if frame.dtype != np.uint8:
            frame = (np.clip(frame, 0, 1) * 255).astype(np.uint8)
        # RGB -> BGR for cv2
        if len(frame.shape) == 3 and frame.shape[2] >= 3:
            frame = cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)
        # Resize if needed
        tw, th = target_size
        if frame.shape[0] != th or frame.shape[1] != tw:
            frame = cv2.resize(frame, (tw, th), interpolation=cv2.INTER_AREA)
        return frame

    def _reencode_episode(self, episode_idx: int):
        """Re-encode episode videos from mp4v to H.264 for browser playback."""
        if episode_idx not in self._manifest:
            return
        for view_type, path in self._manifest[episode_idx].items():
            if not os.path.exists(path) or os.path.getsize(path) < 300:
                continue
            self._reencode_to_h264(path)

    @staticmethod
    def _reencode_to_h264(path: str):
        """Re-encode a single mp4v file to H.264 in-place using ffmpeg."""
        tmp_path = path + ".tmp.mp4"
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is None:
            print(f"[video_recorder] WARNING: ffmpeg not found, skipping H.264 re-encode for {path}")
            return
        try:
            subprocess.run(
                [ffmpeg, "-y", "-i", path,
                 "-c:v", "libopenh264",
                 "-movflags", "+faststart",
                 tmp_path],
                capture_output=True, timeout=120,
            )
            if os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 300:
                os.replace(tmp_path, path)
            else:
                print(f"[video_recorder] WARNING: H.264 re-encode produced invalid file for {path}")
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
        except Exception as e:
            print(f"[video_recorder] WARNING: H.264 re-encode failed for {path}: {e}")
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    def _release_writers(self):
        if self._bev_writer is not None:
            self._bev_writer.release()
            self._bev_writer = None
        if self._cam_writer is not None:
            self._cam_writer.release()
            self._cam_writer = None
