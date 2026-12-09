# Robot_Cal 开发说明

源代码运行方式和配置见项目首页 README。控制中心使用 PySide6，启动入口是 `main.py`。运行 `python -m model.runtime.qt_preview` 可预览界面。

## SDK v0.2.5（2026-12-09）

- 完整工件整云内分区通过 `DataProcessingProcess` 选择。设置 `find_boundary_type = 3` 启用，默认配置沿用各项目。

## 进程和数据流

- `PlcCommunicationProcess` 读取 PLC 的链条位置、速度和连接状态。雷达用带连接代次的脉冲快照判断扫描位置。PLC 主动推送反馈，载荷为 302 字节，包含 48 轴数据。
- `LidarAcquisitionProcess` 采集并累积完整工件，使用共享内存队列交给保存进程。
- `DataProcessingProcess` 复用 `DataFindBlocks` 提取框体，调用 `CabinetTypeRecognizer`，向运行时输出 `sequence`、`identifier`、`status` 和 `block_data`。TXT 也使用该处理进程。
- `PipelineRuntime` 管理启停、进程健康和结果读取。`RuntimeStateCollector` 合并预览与状态供 Qt 轮询。

源代码位于 `acquisition_sdk/`。现有 Windows SDK 构建脚本可用 `release_sdk.cmd` 调用。编译版依赖 Windows x64、CPython 3.11，并需要与本项目的控制代码、配置、PLC 报文和依赖一起部署。构建后用 `python main.py --check-deployment` 检查配置及运行依赖。

离线测试：

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
python -m unittest discover -s tests
```
