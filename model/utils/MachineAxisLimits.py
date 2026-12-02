"""Read configured axis limits for device configuration validation."""

AXIS_LIMIT_KEY: dict[str, dict[str, int]] = {
    "H2D_XYservo": {"y": 0, "x": 1},
    "inout_up": {"y": 0, "x": 1},
    "inout_down": {"y": 0, "x": 1},
}

FOUR_AXIS_CONFIG_INDEX = {"y1": 0, "x1": 1, "y2": 2, "x2": 3}


def get_axis_config_index(machine_type: str, axis_name: str) -> int | None:
    """获取轴在 max_limit_speed / min_limit_pos / max_limit_pos 中的索引。"""
    limit_key = AXIS_LIMIT_KEY.get(machine_type, {})
    if axis_name.startswith("x"):
        lookup = "x"
    elif axis_name.startswith("y"):
        lookup = "y"
    elif axis_name.startswith("r"):
        lookup = "r"
    else:
        lookup = axis_name
    return limit_key.get(lookup)


def get_axis_config_value(machine_cfg: dict, axis_name: str, config_key: str, default: int = 0) -> int:
    """按设备通用轴定义读取配置值，如 safe_pos / max_limit_speed / min_limit_pos / max_limit_pos。"""
    machine_type = machine_cfg.get("type", "")
    values = machine_cfg.get(config_key, [])
    idx = get_axis_config_index(machine_type, axis_name)
    if machine_type in ("inout_up", "inout_down") and isinstance(values, (list, tuple)) and len(values) >= 4:
        # 四元素按独立轴读取；两元素按 Y/X 共用。
        idx = FOUR_AXIS_CONFIG_INDEX.get(axis_name, idx)
    if idx is not None and isinstance(values, (list, tuple)) and idx < len(values):
        return int(values[idx] or 0)
    return default


def get_axis_speed_limit(machine_cfg: dict, axis_name: str, default: int = 300) -> int:
    """获取设备指定轴的最大速度。"""
    return get_axis_config_value(machine_cfg, axis_name, "max_limit_speed", default)


def get_axis_position_limits(machine_cfg: dict, axis_name: str, default_min: int = 0, default_max: int = 1000) -> tuple[int, int]:
    """获取设备指定轴的位置最小/最大限位。"""
    min_limit = get_axis_config_value(machine_cfg, axis_name, "min_limit_pos", default_min)
    max_limit = get_axis_config_value(machine_cfg, axis_name, "max_limit_pos", default_max)
    return min_limit, max_limit
