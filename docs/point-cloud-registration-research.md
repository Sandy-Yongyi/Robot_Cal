# 工件点云识别与相对位姿调研

取 `D:/draw_points/robot_auto/combined_20261204_101626.txt` 为参考点云，逐份判断当前扫描是否能与参考工件可靠对应，只有通过验收才输出基准到当前的相对位姿。首选仓库已有的 Open3D，用多尺度 ICP 处理同坐标系中的小位移，用 FPFH + RANSAC 为大位移或姿态未知的扫描生成候选。两个路径共用质量门禁。

## 样本与现有依赖

九份 `combined_*.txt` 均可全量读取，每行有效数据为三列有限坐标。基准 830,431 点，12 月其余六份为 884,718–963,135 点。6 月两份分别有 1,121,816 和 1,122,182 点。基准的 XYZ 跨度约为 755.1／1789.6／713.1，6 月两份的 XYZ 跨度约为 515–526／1322–1331／2518–2524。两份 6 月扫描可作为预期负样本，12 月六份可作为待核实的正样本。日期和沿扫描轴的跨度只能作为样本筛选依据，标签需核实。跨度会随工件旋转与扫描覆盖范围改变。

九份文件的 Z 最小值均为 0。采集代码既支持将工件起点作为 Z 原点，也支持保留实际扫描位置。归零情况需要根据这些文件的采集模式或元数据核实。若每次扫描独立归零，绝对设备坐标下的 ΔZ 需要同基准的编码器起点或绝对坐标才能恢复。10 mm 体素采样后，基准约 6.9 万点，12 月其他扫描约 5.3–6.9 万点，可据此估算粗配准输入规模。 [相对起点 Z 计算](../acquisition_sdk/_internal/lidar/LidarAcquisitionProcess.py#L352)、[保留实际位置的策略](../acquisition_sdk/_internal/lidar/LidarAcquisitionStrategies.py#L139)

仓库 [requirements.txt](../requirements.txt) 已声明 `open3d~=0.19.0` 与 `scipy~=1.14.1`。读取可复用 [PointCloudFileProcess.py](../acquisition_sdk/_internal/pointcloud/PointCloudFileProcess.py) 中的 `load_txt_cloud`。运行时可缓存参考工件区域的多级体素点云、法向与 FPFH。用标定确认输入长度单位和扫描坐标系后，将同样的单位用于体素、距离阈值和输出位移。

## 开源实现

| 实现 | 方法及适用位置 | 一手来源 |
| --- | --- | --- |
| Open3D | 全局配准示例对体素点云估计法向并计算 FPFH，用特征对应生成刚体假设，按距离和边长一致性筛选。FGR 可作速度对照，最终用同一门禁评分。 | [全局配准教程](https://open3d.org/docs/release/tutorial/pipelines/global_registration.html)、[v0.19.0 配准源码](https://github.com/isl-org/Open3D/blob/v0.19.0/cpp/open3d/pipelines/registration/Registration.cpp) |
| Open3D ICP | 点到面 ICP 依赖目标法向和合适初值。可以分层调用普通 ICP，或使用张量接口的 `multi_scale_icp`，从粗体素和较宽匹配距离逐级收紧。 | [ICP 教程](https://open3d.org/docs/release/tutorial/pipelines/icp_registration.html)、[多尺度 ICP 接口](https://www.open3d.org/html/python_api/open3d.t.pipelines.registration.multi_scale_icp.html) |
| PCL | C++ 的 `SampleConsensusPrerejective` 从 FPFH 的多个近邻中抽样，用采样点间距早期淘汰假设，再检查源点云的内点比例。示例的阈值依据自身场景设定。 | [官方教程与示例](https://github.com/PointCloudLibrary/pcl/blob/master/doc/tutorials/content/alignment_prerejective.rst) |
| TEASER++ | 输入成对的候选点，适合检验特征对应中混入大量错配时的效果。刚体示例关闭尺度估计，以测量噪声设置 `noise_bound`，求出旋转与平移。重复结构导致的多个几何可行解仍需应用层处理。 | [MIT SPARK 仓库](https://github.com/MIT-SPARK/TEASER-plusplus)、[Python 刚体示例](https://github.com/MIT-SPARK/TEASER-plusplus/blob/master/examples/teaser_python_ply/teaser_python_ply.py) |

## 扫描处理与拒识

1. 保持三轴一致的长度单位。剔除已知夹具、背景与无效点，保留同一工件区域的非共面特征和区分姿态的端部。采样间距、覆盖范围与视线差异会改变最近邻指标，所有候选统一在相同体素尺度、验证区域和距离阈值下复核。
2. 当前扫描设为源，参考设为目标。采集坐标系一致且有小位移先验时，用单位阵启动多尺度点到面 ICP。若得分不达标或采集姿态未知，用 FPFH + RANSAC 获取初值，再用同一套 ICP 精配准。重复结构场景下，应从多个合理的初值生成候选，并对相近位姿聚类。Open3D 的单次配准调用返回一个结果，可通过多次运行或已知对称轴初值构造候选。
3. 对验证点云用候选矩阵和它的逆分别计算两个方向的内点占比，分别记录对应数及内点 RMSE，必要时加入残差中位数和 95 分位数。Open3D 0.19 的普通配准源码按源点数归一化 `fitness`，无对应时 `fitness` 和 `inlier_rmse` 均为零，故要先检查对应数量。覆盖不对称时，按有效扫描区域设置两个方向的阈值。 [Open3D 对应点与指标计算](https://github.com/isl-org/Open3D/blob/v0.19.0/cpp/open3d/pipelines/registration/Registration.cpp)
4. 检查内点是否覆盖不同结构，避免仅凭大平面或单条边接受结果。可在最终点到面内点上对六自由度雅可比做奇异值分析，检查约束很弱的方向。计算前按固定工件尺度归一化旋转与平移量纲，并统一旋转中心。若不同姿态给出相近分数且超过下游允许的位置或角度差，返回姿态歧义。若源点或验证区域不足、最佳候选覆盖不足、残差过大或自由度约束不足，记录拒识理由并将位姿留空。

## 位姿方向与输出

Open3D 输出 `T_ref_from_cur`，按列向量应用为 `p_ref = R_c2r @ p_cur + t_c2r`。报告工件相对基准的移动时输出它的逆 `T_cur_from_ref`，其中 `R = R_c2r.T`，`t = -R @ t_c2r`。六轴统一采用扫描坐标系的固定原点 `(0, 0, 0)` 和坐标轴，按 `p_cur = R @ p_ref + t` 应用，即绕原点旋转后平移。`ΔX/ΔY/ΔZ` 直接取 `t` 的三个分量。配准内部如有临时居中，先还原到原始坐标系再提取六轴。 [Open3D 配准方向与求值实现](https://github.com/isl-org/Open3D/blob/v0.19.0/cpp/open3d/pipelines/registration/Registration.cpp)

使用 SciPy 的 `Rotation.from_matrix(R).as_euler("xyz", degrees=True)` 输出 `Rx/Ry/Rz`，表示依次绕过原点的固定 X、Y、Z 轴外旋，单位为度。遇万向节锁时保留矩阵并标记欧拉角奇异。建议以 JSON 保存样本名、基准名、状态、拒识理由、双向覆盖、对应数、残差、两方向的 4×4 矩阵、坐标系和单位、原点 `(0, 0, 0)`、六轴结果及各阶段耗时。若下游需要机器人基座坐标系中的位姿，先核实扫描原点是否共用，再按已标定的扫描坐标系与机器人基座坐标系变换做坐标转换。 [SciPy 1.14.1 Rotation.as_euler](https://docs.scipy.org/doc/scipy-1.14.1/reference/generated/scipy.spatial.transform.Rotation.as_euler.html)

## 验证办法

- 基准自身回配验证零位姿。分别施加已知平移、绕 `(0, 0, 0)` 的纯旋转及其组合，复核变换方向、平移分量、角度约定和逆变换。即使工件远离原点，绕原点的纯旋转也应输出接近零的 ΔXYZ。另做遮挡、噪声、对称结构和低覆盖扰动，复核拒识分支。
- 用已核实身份的样本逐份报告结果，并同时记录 Open3D 粗配准、ICP 和门禁用时。验收还需独立样本，包括近似外形的其他工件、预期的大姿态和扫描缺失，以及具有已知位移或外部测量值的现场样本。
- 用独立样本确定体素尺度、各层最大对应距离、最终验证距离及质量阈值。初版用这批 TXT 联调时，基准自配成功，另外六份 12 月扫描通过，两份 6 月扫描被拒绝。现场位姿没有独立测量值，暂未验证绝对精度。

## 软件中启用第二种匹配方式

在 [ProcessConfig.toml](../model/tomls/ProcessConfig.toml) 用 `cabinet_matching_method` 切换。默认 `"bounds"` 使用原有柜型匹配。选择 `"point_cloud"` 时，在 [PointCloudMatchingConfig.toml](../model/tomls/PointCloudMatchingConfig.toml) 添加一组或多组 `[[references]]`，每组用 `identifier` 指定唯一的实际柜号，用 `path` 指定其基准 TXT。将配准阈值写在首组基准之前。相对路径以配置目录为基准。点云配准使用完整工件模式和同原点合并点云 `translate_data_origin = 1`，输入可来自实时采集或 TXT 回放。修改后重启采数或回放。

当前扫描与所有配置的基准分别配准。通过质量检查的候选按双向覆盖率和 RMSE 比较。双向覆盖接近且 RMSE 无法区分时，给出 `ambiguous_reference`，柜号和位姿留空。只有确定唯一基准后才提取该基准到当前工件的六轴位姿，右下角显示该柜号的基准。

中心三维视图显示当前采集点云。匹配通过时，右下角显示未经配准变换的基准点云小预览及提取到的内框、外框、挂具。区间匹配的预览文件由 [CabinetTypeConfig.toml](../model/tomls/CabinetTypeConfig.toml) 的 `[reference_preview].directory` 和匹配柜号的 `reference_source` 指定。基准文件缺失时保留匹配结果，右下角提示文件不可用。

左下角显示匹配柜号，点云配准模式另显示六轴。结果队列中的 `pose` 提供扫描坐标系位姿及基准到当前的矩阵，运行日志包含该位姿。质量不足或全局候选出现歧义时，结果中的 `identifier` 和 `pose` 为空。初始阈值以本批样本作联调，现场精度需用独立测量验收。每件 Z 归零的点云仍输出本地扫描坐标系结果，设备公共原点下的位姿需要另有可靠的编码器起点。
