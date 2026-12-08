# Robot_Cal 混合源码版本

在项目根目录使用部署所用的 Windows Python 运行以下命令，需要 Cython、setuptools 和 Visual Studio x64 C++ 工具链。

```powershell
python tools/build_robot_cal_pyd.py
```

输出位于 `output/Robot_Cal_pyd_年月日_时分秒`。使用相同 Python 主次版本和位数启动输出目录的 `main.py`，运行依赖见 `requirements.txt`。

SDK 仅保留以下四个 Python 源文件，其余 Python 模块及包初始化文件编译为独立 pyd。

- CabinetTypeRecognizer.py
- FrameQueueManager.py
- LidarAcquisitionProcess.py
- LidarAcquisitionStrategies.py

应用的 control、model、view 保留源码，同时复制 lib、本地配置和入口文件。采集点云、历史日志和测试文件不随版本复制。

编译中间文件位于 `_build`，成功验证后自动清理，日志保存在 `build.log`。`build_manifest.json` 记录 Python 版本、开放模块和编译数量。脚本检查 SDK 源码清单并执行导入验证。本操作只生成本地目录。
