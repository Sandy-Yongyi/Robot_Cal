"""wx-free production runtime used by the PySide6 control center.

It owns the same queues and worker processes as the legacy controller.  Qt
polls this object through ``ControlCenter`` instead of using wx timers.
"""

from __future__ import annotations

import multiprocessing
import os
import queue
import time
from collections import deque
from typing import Any

from model.utils.ConfigurationService import ConfigurationService
from acquisition_sdk import LidarAcquisitionProcess
from control.PlcCommunicationProcess import PlcCommunicationProcess
from model.utils.QueueUtil import QueueLimits
from model.telemetry.RuntimeStateCollector import RuntimeStateCollector
from model.runtime.ProcessHealthMonitor import ProcessHealthMonitor
from acquisition_sdk import PointCloudFileProcess, resolve_txt_files
from model.telemetry.UiState import DeviceState, TaskState
from acquisition_sdk import DataFilter
from model.utils.LidarDirectionUtil import get_active_lidar_config
from model.utils.LoggerUtil import logger, manage_log_files, log_directory
from acquisition_sdk import PointCloudSaveService, stop_pipeline
from model.utils.TomlLoader import TomlLoader
from model.utils.UiTelemetry import UiStatusPublisher


class SubprocessRedirect:
    MAX_LOG_CHARS = 4096

    def __init__(self, output_queue, is_stderr: bool = False):
        self.output_queue = output_queue
        self.is_stderr = is_stderr
        self._pending = ""

    def write(self, text: str) -> int:
        self._pending += text
        while "\n" in self._pending:
            line, self._pending = self._pending.split("\n", 1)
            if line.strip():
                self._publish(line.rstrip("\r"))
        self._pending = self._pending[:self.MAX_LOG_CHARS]
        return len(text)

    def flush(self) -> None:
        if self._pending:
            self._publish(self._pending)
            self._pending = ""

    def _publish(self, line: str) -> None:
        try:
            self.output_queue.put_nowait(("stderr" if self.is_stderr else "stdout", line[:self.MAX_LOG_CHARS]))
        except queue.Full:
            pass


class PipelineRuntime:
    """Production mode 2 plus developer TXT/PLC (1) and file-view (3) modes."""

    def __init__(self, config_dir: str | None = None, *, control_type: int = 2, data_path: str | None = None, data_name: str | None = None):
        if type(control_type) is not int or control_type not in (1, 2, 3):
            raise ValueError("control_type 只支持 1/2/3")
        self.control_type = control_type
        self.data_path = os.path.abspath(os.path.expanduser(data_path)) if data_path else None
        self.data_name = data_name
        self.toml_path = config_dir or os.path.join(os.getcwd(), "model", "tomls")
        self.mode_config_path = os.path.join(self.toml_path, "ModeConfig.toml")
        self.configuration_service = ConfigurationService(os.path.join(self.toml_path, "ReadDataConfig.toml"), self.mode_config_path)
        self.read_data_config = self.configuration_service.load_read_data()
        self.mode_config = TomlLoader.load(self.mode_config_path)
        self.sys_config = TomlLoader.load(os.path.join(self.toml_path, "SystemConfig.toml"))
        self.strategy_name = "complete_workpiece"
        self.chain_speed = int(self.read_data_config.get("lidar_scan_speed", 25))
        self.process_heartbeat_interval_s = float(self.read_data_config.get("process_heartbeat_interval_s", 1))
        self.process_unresponsive_timeout_s = int(self.read_data_config.get("process_unresponsive_timeout_s", 60))
        self.queue_limits = QueueLimits(self.read_data_config)
        self.log_queue = self.queue_limits.create("log")
        self.ui_status_queue = self.queue_limits.create("ui_status")
        self._ui_feedback: dict[str, dict] = {}
        self.processes: list[Any] = []
        self.process_heartbeats: dict[Any, Any] = {}
        self.save_service = None
        self.lidar_acquisition = None
        self.plc_handler = None
        self.data_processor = None
        self.file_loader = None
        self.running = False
        self._stop_event = None
        self._overflow = None
        self.result_queue = None
        self.latest_result = None
        self._display_result = None
        self._faults: deque[str] = deque(maxlen=10)
        self.filter = DataFilter()
        self.collector = RuntimeStateCollector(self.log_queue, self.filter, float(self.read_data_config.get("point_cloud_preview_voxel_mm", 10)))
        self.health_monitor = ProcessHealthMonitor(self.process_unresponsive_timeout_s)

    @staticmethod
    def _heartbeat():
        return multiprocessing.Value("d", time.monotonic())

    def _register(self, process: Any, heartbeat: Any) -> None:
        self.processes.append(process)
        self.process_heartbeats[process] = heartbeat

    def start_pipeline(self) -> None:
        if self.running:
            return
        if self.has_live_workers():
            raise RuntimeError("仍有工作进程未退出，禁止重新启动")
        self._ui_feedback.clear()
        self.ui_status_queue = self.queue_limits.create("ui_status")
        self._faults.clear()
        self.latest_result = None
        self._display_result = None
        self.result_queue = None
        self._overflow = None
        viz_queue = self.queue_limits.create("preview")
        if self.control_type == 3:
            files = resolve_txt_files(self.data_path, self.data_name)
            heartbeat = self._heartbeat()
            self.file_loader = PointCloudFileProcess(
                files, viz_queue, self.ui_status_queue, heartbeat, self.process_heartbeat_interval_s, read_data_config=self.read_data_config,
            )
            self.collector.set_visualization_queue(viz_queue)
            self._start_worker(self.file_loader, heartbeat)
            self.running = True
            return

        from control.DataProcessingProcess import DataProcessingProcess

        mode = TomlLoader.load(self.mode_config_path)
        if type(mode.get("strategy_name")) is not int or mode["strategy_name"] != 2:
            raise ValueError("采数与型号匹配仅支持 strategy_name = 2（完整工件）")
        lidar_config = get_active_lidar_config(self.sys_config)
        if self.control_type == 2 and not lidar_config:
            raise ValueError("SystemConfig.toml 至少配置一个激光方向")
        manage_log_files(log_directory)
        self._overflow = multiprocessing.Event()
        self._stop_event = multiprocessing.Event()
        raw_data_queue = self.queue_limits.create("raw_workpieces", overflow=self._overflow if self.control_type == 2 else None)
        pulse_queue = self.queue_limits.create("pulse", drop_oldest=True)
        self.result_queue = self.queue_limits.create("processed_workpieces", minimum=32, overflow=self._overflow)

        heartbeat = self._heartbeat()
        self.data_processor = DataProcessingProcess(raw_data_queue, self.result_queue, viz_queue, self.toml_path, heartbeat, self.process_heartbeat_interval_s)
        producer_heartbeat = self._heartbeat()
        if self.control_type == 1:
            from control.DataProcessWorker import DataProcessWorker

            resolve_txt_files(self.data_path, self.data_name)
            self.file_loader = DataProcessWorker(
                raw_data_queue, pulse_queue, None, self.data_path, data_name=self.data_name, strategy_name=self.strategy_name,
                config_dir=self.toml_path, heartbeat=producer_heartbeat, heartbeat_interval_s=self.process_heartbeat_interval_s,
            )
            self.file_loader.draw_type = 2
            if not self.file_loader._discover_point_cloud_datasets():
                raise ValueError("未找到符合原点配置的 TXT 数据集")
        else:
            # The processing worker publishes the preview paired with the matching input.
            self.save_service = PointCloudSaveService.from_config_file(
                os.path.join(self.toml_path, "ReadDataConfig.toml"), os.path.join(os.getcwd(), "data", "points"), None,
            )
            self.save_service.start()
            self._register(self.save_service.worker, self.save_service.heartbeat)
            self._stop_event = self.save_service.stop_event
            self.lidar_acquisition = LidarAcquisitionProcess(
                pulse_queue=pulse_queue, raw_data_queue=raw_data_queue, viz_queue=viz_queue,
                lidar_config=lidar_config, config_dir=self.toml_path,
                strategy_name=self.strategy_name, heartbeat=producer_heartbeat,
                heartbeat_interval_s=self.process_heartbeat_interval_s,
                save_pool_descriptor=self.save_service.pool.descriptor, save_task_queue=self.save_service.task_queue,
                save_ack_queue=self.save_service.ack_queue, save_status_queue=self.save_service.status_queue,
                stop_event=self._stop_event,
            )
            self.lidar_acquisition.ui_status = UiStatusPublisher(self.ui_status_queue, "lidar")

        plc_heartbeat = self._heartbeat()
        self.plc_handler = PlcCommunicationProcess(
            pulse_queue, heartbeat=plc_heartbeat, heartbeat_interval_s=self.process_heartbeat_interval_s,
            config_dir=self.toml_path, stop_event=self._stop_event,
        )
        self.plc_handler.ui_status = UiStatusPublisher(self.ui_status_queue, "plc")
        self.collector.set_visualization_queue(viz_queue)
        self._start_worker(self.data_processor, heartbeat)
        self._start_worker(self.plc_handler, plc_heartbeat)
        self._start_worker(self.lidar_acquisition if self.control_type == 2 else self.file_loader, producer_heartbeat)
        self.running = True
        logger.info("PySide6 cabinet acquisition pipeline started")

    def _start_worker(self, worker, heartbeat):
        worker.daemon = True
        worker.stdout = SubprocessRedirect(self.log_queue)
        worker.stderr = SubprocessRedirect(self.log_queue, is_stderr=True)
        worker.start()
        self._register(worker, heartbeat)

    def stop_pipeline(self) -> list[str]:
        if not self.running and not self.processes and self.save_service is None:
            return []
        self.running = False
        if self._stop_event is not None:
            self._stop_event.set()
        errors = stop_pipeline(
            list(self.processes), self.lidar_acquisition, self.save_service,
            int(self.read_data_config.get("point_cloud_acquisition_stop_timeout_s", 15)),
            int(self.read_data_config.get("point_cloud_save_shutdown_timeout_s", 120)),
        )
        if self.has_live_workers():
            return list(errors or []) + ["部分进程未退出，共享资源已保留"]
        self.processes = []
        self.process_heartbeats = {}
        self.save_service = None
        self.lidar_acquisition = None
        self.plc_handler = None
        self.data_processor = None
        self.file_loader = None
        self._ui_feedback.clear()
        self.collector.set_visualization_queue(None)
        return errors

    def has_live_workers(self) -> bool:
        return any(process.is_alive() for process in self.processes)

    def poll(self) -> dict[str, Any]:
        snapshot = self.collector.poll()
        self._poll_worker_updates(snapshot.get("match_result"))
        if self.running and self._overflow is not None and self._overflow.is_set():
            snapshot["fault"] = "采数或匹配结果队列已满，请检查处理速度后重新启动"
        fault = self.health_monitor.check(self.processes, self.process_heartbeats, self.save_service, now=time.monotonic()) if self.running else None
        if fault is not None:
            if not self._faults or self._faults[-1] != fault.detail:
                self._faults.append(fault.detail)
            snapshot["fault"] = fault.detail
        snapshot["chain_speed"] = self.chain_speed
        snapshot["chain_status"] = "运行中" if self.running else "待机"
        if self.control_type == 3:
            return self._file_view_snapshot(snapshot)
        now = time.monotonic()

        def device_feedback(source, worker):
            feedback = self._ui_feedback.get(source, {})
            alive = worker is not None and worker.is_alive()
            fresh = bool(feedback) and 0 <= now - float(feedback.get("timestamp", 0)) <= 5
            online = bool(alive and fresh and feedback.get("connected"))
            detail = "通讯正常" if online else ("等待通讯反馈" if alive else "未连接")
            if alive and fresh and not feedback.get("connected"):
                detail = "仿真模式" if feedback.get("simulated") else "设备通讯异常"
            return online, detail
        plc_online, plc_detail = device_feedback("plc", self.plc_handler)
        lidar_online, lidar_detail = device_feedback("lidar", self.lidar_acquisition)
        if self.control_type == 1:
            lidar_online, lidar_detail = False, "TXT 联调 · 不启用激光"
        plc_feedback = self._ui_feedback.get("plc", {})
        snapshot["chain_speed_mm_s"] = float(plc_feedback["chain_speed_mm_s"]) if plc_online and "chain_speed_mm_s" in plc_feedback else None
        result = self._display_result
        if result is None:
            snapshot["task"] = TaskState(name="柜型匹配", stage="等待工件" if self.running else "待机")
        else:
            identifier = result["identifier"]
            detail = f"匹配序号 {identifier}" if identifier is not None else "未匹配到唯一型号"
            pose = result.get("pose")
            if pose is not None:
                translation = "  ".join(f"Δ{axis.upper()} {pose[f'd{axis}_mm']:+.2f}" for axis in "xyz")
                rotation = "  ".join(f"R{axis} {pose[f'r{axis}_deg']:+.2f}" for axis in "xyz")
                suffix = "（欧拉角奇异）" if pose["euler_singular"] else ""
                detail = f"{detail}\n{translation} mm\n{rotation} °{suffix}"
            snapshot["task"] = TaskState(name=f"第 {result['sequence']} 件工件", stage=detail, progress=100)
        if plc_online:
            snapshot["chain_position"] = int(plc_feedback.get("pulse", 0))
            if self.running:
                motion = plc_feedback.get("motion", "stopped")
                snapshot["chain_status"] = {"moving_forward": "链条前进", "moving_reverse": "链条后退", "stopped": "链条停止"}.get(motion, "运行中")
        plc_status = plc_feedback.get("plc_status") if plc_online else None
        snapshot["pc_auto_mode"] = bool(int(plc_status) & 2) if plc_status is not None else None
        servo_ready = plc_status is not None and bool(int(plc_status) & 1)
        servo_detail = "伺服状态待反馈" if plc_online else "等待 PLC"
        if plc_status is not None:
            servo_detail = "" if servo_ready else "异常"
            if self.strategy_name != "continuous_bidirectional":
                mode = "PC自动模式" if int(plc_status) & 2 else "PLC点动模式"
                servo_detail = f"{servo_detail} · {mode}" if servo_detail else mode
        snapshot["devices"] = (
            DeviceState("PLC", plc_online, plc_detail),
            DeviceState("激光", lidar_online, lidar_detail),
            DeviceState("伺服", servo_ready, servo_detail),
        )
        lidar_status = self._ui_feedback.get("lidar", {}).get("status")
        lidar_alarm = {1: "激光有遮挡", 2: "激光异常", 3: "激光断连"}.get(lidar_status)
        snapshot["alarms"] = tuple(self._faults) + ((lidar_alarm,) if lidar_alarm else ())
        return snapshot

    def _poll_worker_updates(self, match_result):
        if self.running and match_result is not None:
            self._display_result = match_result
        if self.result_queue is not None:
            for _ in range(32):
                try:
                    self.latest_result = self.result_queue.get_nowait()
                except queue.Empty:
                    break
        status_queue = getattr(self.lidar_acquisition, "lidar_status_queue", None)
        if status_queue is not None:
            try:
                self._ui_feedback["lidar"] = status_queue.get_nowait()
            except queue.Empty:
                pass
        for _ in range(32):
            try:
                message = self.ui_status_queue.get_nowait()
            except queue.Empty:
                break
            if isinstance(message, dict) and message.get("source") in {"plc", "lidar", "files"}:
                self._ui_feedback[message["source"]] = message

    def _file_view_snapshot(self, snapshot):
        feedback = self._ui_feedback.get("files", {})
        detail = feedback.get("detail", "等待导入 TXT 点云" if self.running else "待机")
        if feedback.get("state") == "error":
            snapshot["fault"] = detail
            if detail not in self._faults:
                self._faults.append(detail)
        snapshot["chain_status"] = detail
        snapshot["task"] = TaskState(name="TXT 点云查看", stage=detail)
        snapshot["devices"] = tuple(DeviceState(name, False, "文件查看 · 不启用") for name in ("PLC", "激光", "伺服"))
        snapshot["alarms"] = tuple(self._faults)
        return snapshot

    def save_chain_speed(self, speed: int) -> None:
        if self.control_type == 3:
            raise RuntimeError("文件查看模式不能修改生产配置")
        self.configuration_service.save_chain_speed(speed)
        self.read_data_config["lidar_scan_speed"] = speed
        self.chain_speed = speed

    def is_password_required(self) -> bool:
        if self.control_type == 3:
            return False
        return self.configuration_service.is_password_required()

    def verify_password(self, password: str) -> bool:
        return password == self.configuration_service.get_configured_password()
