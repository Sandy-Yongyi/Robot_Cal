import os
import sys
import math
import time
import multiprocessing
from model.utils.LoggerUtil import check_and_rotate_log, logger
from acquisition_sdk import PlcManager
from model.utils.TomlLoader import TomlLoader
from model.utils.FrameFifoConfig import get_frame_fifo_step_mm
from model.utils.ProcessHeartbeat import ProcessHeartbeat
from model.utils.UiTelemetry import UiStatusPublisher


class SimulatedPlcData:
    def __init__(self):
        self.ChainPulse = 0.0
        self.ChainSpeed = 0
        self.ChainStatus = "stopped"
        self.ChainCountCM = 0
        self.Status = 1
        self.Operate = 0
        self.AxisList = []


class PlcCommunicationProcess(multiprocessing.Process):
    def __init__(self, pulse_queue, *, heartbeat=None, heartbeat_interval_s=1.0, config_dir=None, stop_event=None):
        super().__init__()
        self.pulse_queue = pulse_queue
        self._heartbeat = ProcessHeartbeat(heartbeat, heartbeat_interval_s)
        self.ui_status = UiStatusPublisher(None, "plc")
        self.stop_event = stop_event if stop_event is not None else multiprocessing.Event()

        self.config_dir = config_dir or os.path.join(os.getcwd(), "model", "tomls")
        self.plc_config_path = os.path.join(self.config_dir, "PlcConfig.toml")
        self.read_data_config_path = os.path.join(self.config_dir, "ReadDataConfig.toml")

        self.plc = None
        self.plc_data = None
        self.read_data_config = {}
        self.max_pulse = 160000
        self.diff_start_pulse = 7
        self.pulse_to_mm = 1
        self.plc_connected = False
        self.plc_connection_generation = 0
        self.pulse_history = []
        self.chain_motion_status = "stopped"

        self.simulation_mode = False
        self.last_simulation_time = 0
        self.simulated_plc_data = SimulatedPlcData()

    def run(self):
        self._heartbeat.touch(force=True)
        sys.stdout = getattr(self, "stdout", sys.stdout)
        sys.stderr = getattr(self, "stderr", sys.stderr)
        try:
            self._initialize_runtime_state()
            if not self.stop_event.is_set() and (self.simulation_mode or self._initialize_connection()):
                self._run_main_loop()
        finally:
            if self.plc is not None:
                self._disconnect(self.plc)
            self._publish_ui_status(connected=False, force=True)

    def _initialize_runtime_state(self):
        self.read_data_config = TomlLoader.load(self.read_data_config_path)
        self.pulse_to_mm = float(self.read_data_config["pulse_to_mm"])
        if not math.isfinite(self.pulse_to_mm) or self.pulse_to_mm <= 0:
            raise ValueError("pulse_to_mm必须为正数")
        self.max_pulse = self.read_data_config.get("max_pulse", 160000)
        self.diff_start_pulse = self.read_data_config.get("diff_start_pulse", 7)
        self.fifo_unit_mm = self.read_data_config.get("fifo_unit_mm", 2)
        self.max_fifo = self._resolve_max_fifo()

    def _initialize_connection(self):
        plc_config = TomlLoader.load(self.plc_config_path)
        self.connection_type = plc_config["1"]["connection_type"]
        self.plc = PlcManager(self.plc_config_path).get_plc("1")
        self.plc_connected = self.plc.connect(self.connection_type)
        if not self.plc_connected and not self._handle_connection_error(self.plc):
            logger.error("PLC initial connection failed permanently. Exiting process.")
            return False
        print("PLC连接成功。")
        return True

    def _run_main_loop(self):
        while not self.stop_event.wait(0.09):
            self._heartbeat.touch()
            if not self._update_plc_data():
                return
            check_and_rotate_log()

    def _update_plc_data(self):
        try:
            if self.simulation_mode:
                self._update_simulated_plc_data()
            else:
                self.plc_data = self.plc.scan(self.connection_type)
                self.plc_data.ChainCountCM = self._pulse_to_chaincountcm(self.plc_data.ChainPulse)
                self._update_chain_status(self.plc_data.ChainCountCM, self.plc_data.ChainPulse)
            data = self.plc_data
            logger.debug(
                "[PlcTrace] received pulse=%s fifo=%s speed=%s motion=%s plc_status=%s operate=%s generation=%s simulated=%s",
                data.ChainPulse, data.ChainCountCM, data.ChainSpeed, self.chain_motion_status,
                getattr(data, "Status", None), getattr(data, "Operate", None), self.plc_connection_generation, self.simulation_mode,
            )
            self._publish_ui_status(connected=True)
            return True
        except OSError as exc:
            logger.error(f"Connection error during operation: {exc}")
            self._mark_plc_disconnected()
            return self._handle_connection_error(self.plc)

    def _update_simulated_plc_data(self):
        current_time = time.time()
        if current_time - self.last_simulation_time < 0.3:
            return
        data = self.simulated_plc_data
        pulse_step = max(1, int(round(float(self.fifo_unit_mm) * self.pulse_to_mm)))
        data.ChainPulse = self._advance_simulated_pulse(data.ChainPulse, pulse_step)
        data.ChainCountCM = self._pulse_to_chaincountcm(data.ChainPulse)
        self.plc_data = data
        self.last_simulation_time = current_time
        self._update_chain_status(data.ChainCountCM, data.ChainPulse)

    def _publish_ui_status(self, connected: bool, force: bool = False):
        if not self.ui_status.is_due(force):
            return
        data = self.plc_data
        self.ui_status.publish(
            force=force, connected=connected and not self.simulation_mode, simulated=self.simulation_mode,
            pulse=int(getattr(data, "ChainPulse", 0) or 0),
            chain_speed_mm_s=float(getattr(data, "ChainSpeed", 0) or 0),
            plc_status=getattr(data, "Status", None),
            motion=self.chain_motion_status,
        )

    def _pulse_to_chaincountcm(self, pulse):
        """将 pulse 换算为 chaincountcm。"""
        pulse_to_mm = float(self.pulse_to_mm or 1)
        return int(round(float(pulse) / pulse_to_mm / get_frame_fifo_step_mm(self.read_data_config)))

    def _resolve_max_fifo(self):
        """基于 pulse 重置阈值推导 chaincountcm 的最大值。"""
        return max(1, self._pulse_to_chaincountcm(self.max_pulse))

    def _get_fifo_step_delta(self, last_fifo: int, current_fifo: int) -> int:
        """计算 FIFO 的有符号步数，支持 max_fifo -> 0 的正常回绕。"""
        ring_size = self.max_fifo + 1
        last_fifo = int(last_fifo) % ring_size
        current_fifo = int(current_fifo) % ring_size
        forward_gap = (current_fifo - last_fifo) % ring_size

        if forward_gap == 0:
            return 0

        # 例如 max_fifo=3018 时：3018 -> 0 的 forward_gap 为 1，视为正常前进一帧。
        if forward_gap <= ring_size // 2:
            return forward_gap

        return forward_gap - ring_size

    def _advance_simulated_pulse(self, current_pulse, pulse_step):
        """仿真脉冲：递增到 max_pulse 时重置为 0。"""
        next_pulse = int(current_pulse) + int(pulse_step)
        reset_threshold = int(self.max_pulse)
        return 0 if next_pulse >= reset_threshold else next_pulse

    def _update_chain_status(self, fifo, pulse):
        self.pulse_history.append(pulse)
        if len(self.pulse_history) > 5:
            self.pulse_history.pop(0)

        status = "stopped"
        if len(self.pulse_history) == 5:
            pulse_delta = float(self.pulse_history[-1]) - float(self.pulse_history[0])
            half_pulse_range = float(self.max_pulse) / 2.0
            # 脉冲计数由最大值回到0时仍是正向运动，例如159997 -> 4的实际增量为7。
            if pulse_delta < -half_pulse_range:
                pulse_delta += float(self.max_pulse)
            elif pulse_delta > half_pulse_range:
                pulse_delta -= float(self.max_pulse)
            # logger.info(f"pulse_history: {self.pulse_history}")
            # 停止
            if len(set(self.pulse_history)) == 1:
                status = "stopped"
            elif pulse_delta > self.diff_start_pulse:
                status = "moving_forward"
            elif pulse_delta < -self.diff_start_pulse:
                status = "moving_reverse"

        self.chain_motion_status = status
        if hasattr(self, "plc_data") and self.plc_data is not None:
            setattr(self.plc_data, "ChainStatus", status)

        self.pulse_queue.put({
            "pulse": pulse,
            "fifo": fifo,
            "status": status,
            "plc_generation": self.plc_connection_generation,
        })

    def _disconnect(self, plc):
        try:
            plc.disconnect(connection_type=self.connection_type)
        except (OSError, ValueError):
            pass

    def _handle_connection_error(self, plc):
        """连接中断后，等待重连或收到停止信号。"""
        self.plc_connected = False
        max_retries = self.read_data_config["plc_connect_max_retries"]
        for attempt in range(max_retries):
            print(f"PLC连接失败，正在尝试第{attempt + 1}次重连...")
            self._disconnect(plc)
            with self._heartbeat.keep_alive(max_duration_s=11):
                if self.stop_event.wait(10):
                    return False
            if plc.connect(connection_type=self.connection_type):
                self.plc_connected = True
                logger.info("PLC reconnected successfully")
                return True
        logger.error(f"Failed to reconnect to PLC after {max_retries} attempts")
        return False

    def _mark_plc_disconnected(self):
        """立即暂停链条相关计时，并通知激光进程 PLC 已断连。"""
        self.plc_connected = False
        self.chain_motion_status = "stopped"
        self._publish_ui_status(connected=False, force=True)
        self.pulse_history.clear()
        self.plc_connection_generation += 1

        plc_data = getattr(self, "plc_data", None)
        if plc_data is not None:
            setattr(plc_data, "ChainStatus", "stopped")
        fifo = int(getattr(plc_data, "ChainCountCM", 0) or 0)
        self.pulse_queue.put({
            "pulse": -999,
            "fifo": fifo,
            "status": "stopped",
            "plc_generation": self.plc_connection_generation,
        })
        logger.warning(f"PLC disconnected, lidar acquisition paused at fifo={fifo}")
