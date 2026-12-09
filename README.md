# Robot_Cal 点云采数与柜型匹配

## SDK v0.2.4（2026-12-09）

- 完整工件整云内分区通过 `DataProcessingProcess` 选择。设置 `find_boundary_type = 3` 启用，默认配置沿用各项目。

## 启动

在 Windows x64、Python 3.11 环境中执行：

```powershell
python -m pip install -r requirements.txt
python main.py --check-deployment
python main.py
```

打开窗口后点击「启动采数」。程序从 PLC 读取链条脉冲，用雷达采集整件工件，将点云保存到 `data/points`，并在界面的「柜型匹配」区显示序号。PLC 主动推送 48 轴反馈，载荷为 302 字节。软件建立连接后直接接收。

| 运行方式 | 数据流 |
| --- | --- |
| `CONTROL_TYPE = 2` | 实时采数 → 保存点云 → 匹配柜型。默认方式。 |
| `CONTROL_TYPE = 1` | 读 TXT 点云并匹配，同时读取 PLC 反馈。 |
| `CONTROL_TYPE = 3` | 导入 TXT 查看点云。 |

```powershell
python main.py --control-type 1 --data-path "D:\points" --data-name "combined_sample.txt"
python main.py --control-type 3 --data-path "D:\points\combined_sample.txt"
```

## 型号配置和结果

- `model/tomls/CabinetTypeConfig.toml` 配置外框、内部分区与各轴容差。每个启用项的 `type` 是对应的型号序号。
- `ModeConfig.toml` 使用 `strategy_name = 2`，`ProcessConfig.toml` 使用 `send_data_type = 2`，按整件提取框体几何。现场的雷达方向、坐标和脉冲标定分别在 `SystemConfig.toml`、`LidarConfig.toml` 和 `ReadDataConfig.toml` 中调整。
- `sequence` 是本轮运行中的工件流水号，`identifier` 是匹配到的型号序号。没有唯一匹配时，`status` 为 `unmatched`，`identifier` 为 `None`。独立原点模式下，有效方向的识别结果须一致。
- `control/DataProcessingProcess.py` 将识别结果和几何信息写入结果队列，同时向界面发送配对的点云与序号。应用可从 `PipelineRuntime.latest_result` 读取最近一条结果。
