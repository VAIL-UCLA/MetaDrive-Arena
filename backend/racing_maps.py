"""Custom racing map variants for the evaluation server.

Defines additional track geometries beyond the default "circuit" map in MetaDrive.
Each map subclasses PGMap and builds its track in _generate() using Straight/Curve blocks.

The CustomRacingEnv subclass swaps in a map manager that picks the map class
based on map_config["map_name"].
"""

from collections import defaultdict, deque

from metadrive.component.map.pg_map import PGMap
from metadrive.component.pg_space import Parameter
from metadrive.component.pgblock.curve import Curve
from metadrive.component.pgblock.first_block import FirstPGBlock
from metadrive.component.pgblock.straight import Straight
from metadrive.constants import PGLineType
from metadrive.envs.marl_envs.marl_racing_env import MultiAgentRacingEnv, RacingMap
from metadrive.manager.pg_map_manager import PGMapManager


def _build_track(pg_map, specs):
    """Shared helper: given a PGMap instance and a list of block specs, build the track."""
    parent_node_path = pg_map.engine.worldNP
    physics_world = pg_map.engine.physics_world

    LANE_NUM = pg_map.config["lane_num"]
    LANE_WIDTH = pg_map.config["lane_width"]

    last_block = FirstPGBlock(
        pg_map.road_network, lane_width=LANE_WIDTH, lane_num=LANE_NUM,
        render_root_np=parent_node_path, physics_world=physics_world,
        remove_negative_lanes=True,
        side_lane_line_type=PGLineType.GUARDRAIL, center_line_type=PGLineType.GUARDRAIL,
    )
    pg_map.blocks.append(last_block)

    block_index = 1
    for kind, params in specs:
        cls = Straight if kind == "straight" else Curve
        last_block = cls(
            block_index, last_block.get_socket(0), pg_map.road_network, 1,
            remove_negative_lanes=True,
            side_lane_line_type=PGLineType.GUARDRAIL, center_line_type=PGLineType.GUARDRAIL,
        )
        last_block.construct_from_config(params, parent_node_path, physics_world)
        pg_map.blocks.append(last_block)
        block_index += 1


class RacingMapSpeedway(PGMap):
    """Long straights with gentle varied curves. Tests top speed and handling.

    Net turn: +45 -60 +30 = +15 degrees (open track, no closed loop).
    """
    def _generate(self):
        assert len(self.road_network.graph) == 0, "Map is not empty, please create a new map to read config"
        _build_track(self, [
            ("straight", {Parameter.length: 200}),
            ("curve", {Parameter.length: 80, Parameter.radius: 100, Parameter.angle: 45, Parameter.dir: 1}),
            ("straight", {Parameter.length: 200}),
            ("curve", {Parameter.length: 80, Parameter.radius: 80, Parameter.angle: 60, Parameter.dir: 0}),
            ("straight", {Parameter.length: 200}),
            ("curve", {Parameter.length: 80, Parameter.radius: 100, Parameter.angle: 30, Parameter.dir: 1}),
            ("straight", {Parameter.length: 100}),
        ])


class RacingMapSerpentine(PGMap):
    """Alternating left-right S-curves. Tests steering consistency."""
    def _generate(self):
        assert len(self.road_network.graph) == 0, "Map is not empty, please create a new map to read config"
        _build_track(self, [
            ("straight", {Parameter.length: 80}),
            ("curve", {Parameter.length: 60, Parameter.radius: 40, Parameter.angle: 90, Parameter.dir: 1}),
            ("curve", {Parameter.length: 60, Parameter.radius: 40, Parameter.angle: 90, Parameter.dir: 0}),
            ("straight", {Parameter.length: 80}),
            ("curve", {Parameter.length: 60, Parameter.radius: 50, Parameter.angle: 90, Parameter.dir: 1}),
            ("curve", {Parameter.length: 60, Parameter.radius: 50, Parameter.angle: 90, Parameter.dir: 0}),
            ("straight", {Parameter.length: 100}),
            ("curve", {Parameter.length: 80, Parameter.radius: 60, Parameter.angle: 120, Parameter.dir: 1}),
            ("curve", {Parameter.length: 80, Parameter.radius: 60, Parameter.angle: 120, Parameter.dir: 0}),
            ("straight", {Parameter.length: 80}),
        ])


class RacingMapHairpin(PGMap):
    """Tight U-turns with recovery straights. Tests handling and acceleration."""
    def _generate(self):
        assert len(self.road_network.graph) == 0, "Map is not empty, please create a new map to read config"
        _build_track(self, [
            ("straight", {Parameter.length: 100}),
            ("curve", {Parameter.length: 40, Parameter.radius: 25, Parameter.angle: 180, Parameter.dir: 1}),
            ("straight", {Parameter.length: 150}),
            ("curve", {Parameter.length: 40, Parameter.radius: 25, Parameter.angle: 180, Parameter.dir: 0}),
            ("straight", {Parameter.length: 150}),
            ("curve", {Parameter.length: 40, Parameter.radius: 30, Parameter.angle: 180, Parameter.dir: 1}),
            ("straight", {Parameter.length: 100}),
            ("curve", {Parameter.length: 60, Parameter.radius: 40, Parameter.angle: 90, Parameter.dir: 0}),
            ("straight", {Parameter.length: 80}),
        ])


class RacingMapOval(PGMap):
    """Simple oval: two long straights connected by two wide 180-degree curves."""
    def _generate(self):
        assert len(self.road_network.graph) == 0, "Map is not empty, please create a new map to read config"
        _build_track(self, [
            ("straight", {Parameter.length: 200}),
            ("curve", {Parameter.length: 80, Parameter.radius: 80, Parameter.angle: 120, Parameter.dir: 1}),
            ("straight", {Parameter.length: 200}),
            ("curve", {Parameter.length: 80, Parameter.radius: 80, Parameter.angle: 180, Parameter.dir: 1}),
        ])


RACING_MAPS = {
    "circuit": RacingMap,
    "oval": RacingMapOval,
    "speedway": RacingMapSpeedway,
    "serpentine": RacingMapSerpentine,
    "hairpin": RacingMapHairpin,
}


class MultiMapManager(PGMapManager):
    """Map manager that selects the map class based on the env's _map_name attribute.

    Caches one map instance per map_name so it's only created once.
    The map_name is set by CustomRacingEnv before engine setup.
    """
    def __init__(self):
        super().__init__()
        self._maps_by_name = {}
        self.map_name = "oval"

    def reset(self):
        config = self.engine.global_config
        map_name = self.map_name
        map_cls = RACING_MAPS.get(map_name, RacingMap)

        if map_name in self._maps_by_name:
            _map = self._maps_by_name[map_name]
        else:
            _map = self.spawn_object(map_cls, map_config=config["map_config"], random_seed=None)
            self._maps_by_name[map_name] = _map
        self.load_map(_map)


class CustomRacingEnv(MultiAgentRacingEnv):
    """MultiAgentRacingEnv with support for multiple map variants.

    Pass map_name ("oval", "speedway", "serpentine", "hairpin") inside
    map_config or as a top-level key.  It is extracted before MetaDrive
    validates the config, so it never reaches MetaDrive's strict Config class.
    """
    def __init__(self, config):
        # Extract map_name before MetaDrive validates the config dict.
        # It can live in map_config or at the top level.
        if isinstance(config, dict):
            mc = config.get("map_config")
            if isinstance(mc, dict) and "map_name" in mc:
                self._map_name = mc.pop("map_name")
            elif "map_name" in config:
                self._map_name = config.pop("map_name")
            else:
                self._map_name = "oval"
        else:
            self._map_name = "oval"
        super().__init__(config=config)

    def setup_engine(self):
        super().setup_engine()
        mgr = MultiMapManager()
        mgr.map_name = self._map_name
        self.engine.update_manager("map_manager", mgr)


def main():
    """Drive interactively on a racing map with WASD controls.

    Opens a 3D window (front camera) and a BEV topdown window side by side.
    Use WASD to steer, press T to toggle expert takeover.

    Usage:
        python -m evaluation_server.backend.racing_maps [map_name]

    Default map is "circuit". Available maps: circuit, oval, speedway, serpentine, hairpin.
    """
    import argparse
    import sys

    import cv2
    import metadrive.envs.marl_envs.marl_racing_env as _racing_mod
    import numpy as np

    parser = argparse.ArgumentParser(description="Drive interactively on a racing map")
    parser.add_argument(
        "map", nargs="?", default="circuit",
        help=f"Map name. Available: {', '.join(RACING_MAPS.keys())}",
    )
    args = parser.parse_args()

    if args.map not in RACING_MAPS:
        print(f"Unknown map '{args.map}'. Available: {', '.join(RACING_MAPS.keys())}")
        sys.exit(1)

    original_map = _racing_mod.RacingMap
    _racing_mod.RacingMap = RACING_MAPS[args.map]

    env = None
    try:
        env = _racing_mod.MultiAgentRacingEnv({
            "num_agents": 1,
            "use_render": True,
            "manual_control": True,
            "horizon": 5000,
        })
        obs, info = env.reset()

        # Compute BEV film size from the map bounding box
        bbox = env.current_map.road_network.get_bounding_box()
        x_ext = bbox[1] - bbox[0]
        y_ext = bbox[3] - bbox[2]
        film_px = int(np.ceil(1.15 * max(x_ext, y_ext))) + 10
        bev_size = (film_px, film_px)
        bev_display_size = (600, 600)

        print(f"Map: {args.map}  ({int(x_ext)}x{int(y_ext)})")
        print("Controls: W=throttle  S=brake  A=left  D=right  T=expert takeover  Q/ESC=quit")

        ep = 0
        while True:
            actions = {agent_id: [0, 0] for agent_id in env.agents}
            obs, reward, term, trunc, info = env.step(actions)

            # Render BEV topdown
            try:
                bev_frame = env.render(
                    mode="topdown",
                    film_size=bev_size,
                    screen_size=bev_size,
                    scaling=1,
                    target_agent_heading_up=False,
                    center_on_map=True,
                    window=False,
                )
                # bev_frame is RGB, cv2 expects BGR
                bev_bgr = cv2.cvtColor(bev_frame, cv2.COLOR_RGB2BGR)
                bev_bgr = cv2.resize(bev_bgr, bev_display_size)
                cv2.imshow(f"BEV - {args.map}", bev_bgr)
            except Exception:
                pass

            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), 27):  # q or ESC
                break

            done = term.get("__all__", False) or trunc.get("__all__", False)
            if done:
                ep += 1
                print(f"Episode {ep} done. Resetting...")
                obs, info = env.reset()

    finally:
        _racing_mod.RacingMap = original_map
        if env is not None:
            env.close()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
