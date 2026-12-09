"""UI-neutral state snapshots shared by the controller and PySide6 views."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any


@dataclass(frozen=True, slots=True)
class LogEvent:
    level: str
    message: str
    source: str = "system"
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class DeviceState:
    name: str
    online: bool = False
    detail: str = "未连接"


@dataclass(frozen=True, slots=True)
class TaskState:
    name: str = "等待任务"
    stage: str = "待机"
    progress: int | None = None


@dataclass(frozen=True, slots=True)
class UiState:
    strategy_name: str
    running: bool = False
    stopping: bool = False
    chain_position: int = 0
    chain_speed: int = 25
    chain_speed_mm_s: float | None = None
    pc_auto_mode: bool | None = None
    chain_status: str = "待机"
    points: Any | None = None
    boxes: Any | None = None
    devices: tuple[DeviceState, ...] = ()
    task: TaskState = TaskState()
    alarms: tuple[str, ...] = ()
    logs: tuple[LogEvent, ...] = ()
    reference_scene: dict[str, Any] | None = None

    @classmethod
    def empty(cls, strategy_name: str) -> "UiState":
        return cls(strategy_name=strategy_name)

    def with_log(self, event: LogEvent, limit: int = 500) -> "UiState":
        if limit < 1:
            raise ValueError("limit must be a positive integer")
        return replace(self, logs=(self.logs + (event,))[-limit:])
