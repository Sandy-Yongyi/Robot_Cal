import os
import sys
import queue
import numpy as np
import multiprocessing
from dataclasses import asdict
from acquisition_sdk import BlockData, CabinetTypeRecognizer, DataFindBlocks, DataPartitionWholeCloud
from model.utils.TomlLoader import TomlLoader
from model.utils.LidarDirectionUtil import SIDE_DIRECTIONS
from model.utils.WorkpieceOriginUtil import get_origin_side, transform_points_for_origin
from model.utils.LoggerUtil import logger
from model.utils.LoggerUtil import check_and_rotate_log
from model.utils.ProcessHeartbeat import ProcessHeartbeat


class DataProcessingProcess(multiprocessing.Process):
    def __init__(self, raw_data_queue, result_queue, viz_queue=None, config_dir=None,
                 heartbeat=None, heartbeat_interval_s: float = 1.0):
        super().__init__()
        self.raw_data_queue = raw_data_queue
        self.result_queue = result_queue
        self.viz_queue = viz_queue
        self.config_dir = config_dir or (os.getcwd() + "\\model\\tomls")
        self._heartbeat = ProcessHeartbeat(heartbeat, heartbeat_interval_s)
        self.process_config = TomlLoader.load(f"{self.config_dir}\\ProcessConfig.toml")
        if self.process_config.get("send_data_type") != 2:
            raise ValueError("柜型匹配需要 ProcessConfig.toml 中的 send_data_type = 2")
        self.read_data_config = TomlLoader.load(f"{self.config_dir}\\ReadDataConfig.toml")
        self.recognizer = CabinetTypeRecognizer(TomlLoader.load(os.path.join(self.config_dir, "CabinetTypeConfig.toml")))
        self.sequence = 0
        self.shutdown_flag = False
        # 标准输出重定向
        self.stdout = sys.stdout
        self.stderr = sys.stderr

    def run(self):
        self._heartbeat.touch(force=True)
        if hasattr(self, 'stdout'):
            sys.stdout = self.stdout
        if hasattr(self, 'stderr'):
            sys.stderr = self.stderr
        # 初始化数据处理控制器
        if self.process_config["find_boundary_type"] == 3:
            self._partition_points = DataPartitionWholeCloud(self.process_config).process
        else:
            self._partition_points = DataFindBlocks(self.process_config).start_process

        while not self.shutdown_flag:
            self._heartbeat.touch()
            try:
                raw_data = self.raw_data_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                with self._heartbeat.keep_alive(max_duration_s=60):
                    self._process_data(raw_data)
                check_and_rotate_log()
            except queue.Full:
                logger.error("Cabinet matching result queue is full")
                self.result_queue.cancel_join_thread()
                return
            except Exception:
                logger.exception("Cabinet matching failed")

    def _process_data(self, raw_data):
        same_origin = int(raw_data.get("translate_data_origin", 1 if "all_data" in raw_data else 2) or 2) == 1
        if same_origin:
            origin_dir = 2 if get_origin_side(self.read_data_config) == "right" else 1
            sources = (("all", origin_dir),)
        else:
            sources = ((key, index) for index, key in enumerate(SIDE_DIRECTIONS, start=1))

        clouds = [(key, index, raw_data.get(f"{key}_data")) for key, index in sources]
        clouds = [(key, index, points) for key, index, points in clouds if self._has_valid_points(points)]
        if not clouds:
            return

        self.sequence += 1
        lidar_status = int(raw_data.get("lidar_status", 0) or 0)
        geometry = {}
        previews = []
        matches = set()
        for key, index, points in clouds:
            blocks = self._build_block_data(points, lidar_status, data_dir=index, same_origin=same_origin)
            previews.append((points, blocks))
            if isinstance(blocks, BlockData):
                geometry[key] = asdict(blocks)
            matches.add(self.recognizer.recognize(blocks))

        identifier = (next(iter(matches)) or None) if len(matches) == 1 else None
        result = {
            "sequence": self.sequence,
            "identifier": identifier,
            "status": "matched" if identifier is not None else "unmatched",
            "block_data": geometry or None,
        }
        self.result_queue.put(result)
        for points, blocks in previews:
            self._push_visualization_data(points, blocks, same_origin, result)

    @staticmethod
    def _has_valid_points(data):
        if data is None:
            return False
        if isinstance(data, np.ndarray):
            return data.size > 0
        return len(data) > 0

    def _build_block_data(self, data, lidar_status, data_dir, same_origin=False):
        data_array = np.array(data)
        process_points = data_array[:, :3]
        if same_origin:
            process_points = transform_points_for_origin(process_points, self.read_data_config)

        self._heartbeat.touch(force=True)
        processed = self._partition_points(process_points, lidar_status, data_dir=1)
        self._heartbeat.touch(force=True)
        print(f"data_dir: {data_dir}, processed:{processed}")
        if isinstance(processed, BlockData):
            return processed
        return None

    def _push_visualization_data(self, points, block_data, same_origin, result=None):
        if self.viz_queue is None:
            return

        points_array = np.asarray(points, dtype=float)
        if points_array.ndim == 1:
            points_array = points_array.reshape(1, -1)
        if points_array.shape[1] < 3:
            return

        display_points = points_array[:, :3]
        if same_origin:
            display_points = transform_points_for_origin(
                display_points,
                self.read_data_config,
            )

        viz_data = {
            "points": display_points,
            "boxes": block_data,
            "match_result": result,
        }

        try:
            self.viz_queue.put_nowait(viz_data)
        except queue.Full:
            try:
                self.viz_queue.get_nowait()
                self.viz_queue.put_nowait(viz_data)
            except (queue.Empty, queue.Full):
                pass
