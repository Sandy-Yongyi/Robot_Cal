import warnings
from pathlib import Path

import numpy as np
from scipy.spatial.transform import Rotation

from acquisition_sdk._internal.pointcloud.PointCloudFileProcess import load_txt_cloud


def pose_from_alignment(current_to_reference):
    reference_to_current = np.linalg.inv(current_to_reference)
    with warnings.catch_warnings(record=True) as angle_warnings:
        warnings.simplefilter("always", UserWarning)
        angles = Rotation.from_matrix(reference_to_current[:3, :3]).as_euler("xyz", degrees=True)
    dx, dy, dz = reference_to_current[:3, 3]
    rx, ry, rz = angles
    return {
        "coordinate_system": "scan",
        "dx_mm": float(dx), "dy_mm": float(dy), "dz_mm": float(dz),
        "rx_deg": float(rx), "ry_deg": float(ry), "rz_deg": float(rz),
        "euler_singular": bool(angle_warnings),
        "transform_ref_to_current": reference_to_current.tolist(),
    }


class CabinetPointCloudRecognizer:
    """Match a combined scan against labeled references in the raw scan coordinates."""

    def __init__(self, config, config_dir):
        self.reference_paths = self._read_reference_paths(config, config_dir)
        self.voxel = float(config.get("voxel_mm", 10))
        self.distance = float(config.get("verification_distance_mm", 18))
        self.min_overlap = float(config.get("min_bidirectional_overlap", 0.72))
        self.max_rmse = float(config.get("max_rmse_mm", 9))
        values = [self.voxel, self.distance, self.min_overlap, self.max_rmse]
        if not np.isfinite(values).all() or min(values) <= 0 or self.min_overlap > 1 or self.max_rmse > self.distance:
            raise ValueError("点云配准距离和体素必须为正，覆盖率须在 (0, 1]，RMSE 上限不得大于验证距离")
        self._references = {}
        self._reference_features = {}

    @staticmethod
    def _read_reference_paths(config, config_dir):
        references = config.get("references")
        if references is None and ("reference_identifier" in config or "reference_path" in config):
            references = [{"identifier": config.get("reference_identifier"), "path": config.get("reference_path")}]
        if not isinstance(references, list) or not references:
            raise ValueError("请在 PointCloudMatchingConfig.toml 配置至少一个 [[references]]")
        paths = {}
        for reference in references:
            if not isinstance(reference, dict):
                raise ValueError("每个点云基准须包含 identifier 和 path")
            identifier, source = reference.get("identifier"), reference.get("path")
            if type(identifier) is not int or identifier <= 0 or identifier in paths:
                raise ValueError(f"点云基准 identifier 必须是唯一的正整数: {identifier}")
            if not isinstance(source, str) or not source.strip():
                raise ValueError(f"请配置柜号 {identifier} 的基准 path")
            path = Path(config_dir) / source
            if not path.is_file():
                raise ValueError(f"柜号 {identifier} 的基准文件不存在: {path}")
            paths[identifier] = path
        return paths

    def _pyramid(self, points):
        cloud = self._o3d.geometry.PointCloud(self._o3d.utility.Vector3dVector(np.ascontiguousarray(points, dtype=np.float64)))
        levels = []
        for scale in (4, 2, 1):
            voxel = self.voxel * scale
            level = cloud.voxel_down_sample(voxel)
            level.estimate_normals(self._o3d.geometry.KDTreeSearchParamHybrid(radius=2.5 * voxel, max_nn=40))
            levels.append(level)
        return levels

    def _refine(self, current, reference, transform):
        for source, target, scale in zip(current, reference, (4, 2, 1)):
            result = self._registration.registration_icp(
                source, target, self.distance * scale, transform,
                self._registration.TransformationEstimationPointToPlane(),
                self._registration.ICPConvergenceCriteria(max_iteration=30),
            )
            transform = result.transformation
        return transform

    def _score(self, source, target, transform):
        forward = self._registration.evaluate_registration(source, target, self.distance, transform)
        reverse = self._registration.evaluate_registration(target, source, self.distance, np.linalg.inv(transform))
        metrics = {
            "current_overlap": forward.fitness, "reference_overlap": reverse.fitness,
            "current_rmse_mm": forward.inlier_rmse, "reference_rmse_mm": reverse.inlier_rmse,
        }
        if min(forward.fitness, reverse.fitness) < self.min_overlap or max(forward.inlier_rmse, reverse.inlier_rmse) > self.max_rmse:
            return metrics, False
        indices = np.asarray(forward.correspondence_set)[:, 1]
        points = np.asarray(target.points)[indices]
        normals = np.asarray(target.normals)[indices]
        centered = points - points.mean(axis=0)
        extent = np.linalg.norm(np.ptp(np.asarray(target.points), axis=0))
        if extent <= 0:
            return metrics, False
        jacobian = np.column_stack((np.cross(centered / extent, normals), normals))
        singular_values = np.linalg.svd(jacobian, compute_uv=False)
        metrics["constraint_ratio"] = float(singular_values[-1] / max(singular_values[0], np.finfo(float).eps))
        return metrics, metrics["constraint_ratio"] >= 0.01

    def _features(self, cloud):
        search = self._o3d.geometry.KDTreeSearchParamHybrid(radius=20 * self.voxel, max_nn=100)
        return self._registration.compute_fpfh_feature(cloud, search)

    def _global_alignment(self, source, target, features, target_features):
        registration = self._registration
        distance = 6 * self.voxel
        return registration.registration_ransac_based_on_feature_matching(
            source, target, features, target_features, True, distance,
            registration.TransformationEstimationPointToPoint(False), 3,
            [registration.CorrespondenceCheckerBasedOnEdgeLength(0.9), registration.CorrespondenceCheckerBasedOnDistance(distance)],
            registration.RANSACConvergenceCriteria(30000, 0.999),
        ).transformation

    def _global_match(self, current, reference, features, target_features):
        candidates = []
        for _ in range(3):
            initial = self._global_alignment(current[0], reference[0], features, target_features)
            transform = self._refine(current, reference, initial)
            metrics, matched = self._score(current[-1], reference[-1], transform)
            overlap = min(metrics["current_overlap"], metrics["reference_overlap"])
            rmse = max(metrics["current_rmse_mm"], metrics["reference_rmse_mm"])
            candidates.append((matched, overlap, -rmse, transform, metrics))
        candidates.sort(key=lambda candidate: candidate[:3], reverse=True)
        matched, overlap, rmse_score, transform, metrics = candidates[0]
        for other_matched, other_overlap, other_rmse_score, other_transform, _ in candidates[1:]:
            if not other_matched or overlap - other_overlap > 0.02 or abs(rmse_score - other_rmse_score) > 1:
                continue
            difference = other_transform @ np.linalg.inv(transform)
            angle = Rotation.from_matrix(difference[:3, :3]).magnitude()
            center = reference[-1].get_center()
            displacement = difference[:3, :3] @ center + difference[:3, 3] - center
            if angle > np.deg2rad(3) or np.linalg.norm(displacement) > 2 * self.voxel:
                return transform, metrics, "ambiguous_alignment"
        return transform, metrics, None if matched else "registration_quality"

    def _get_reference(self, identifier, path):
        if identifier not in self._references:
            reference = self._pyramid(load_txt_cloud([path])[:, :3])
            if min(len(level.points) for level in reference) < 6:
                raise ValueError(f"柜号 {identifier} 的基准点云有效点不足: {path}")
            self._references[identifier] = reference
        return self._references[identifier]

    @staticmethod
    def _select_reference(candidates):
        viable = [candidate for candidate in candidates if candidate[3] != "registration_quality"]
        if not viable:
            best = max(candidates, key=lambda candidate: min(candidate[2]["current_overlap"], candidate[2]["reference_overlap"]))
            return None, None, best[2], "registration_quality"
        best_overlap = max(min(metrics["current_overlap"], metrics["reference_overlap"]) for _, _, metrics, _ in viable)
        close = [candidate for candidate in viable if min(candidate[2]["current_overlap"], candidate[2]["reference_overlap"]) >= best_overlap - 0.02]
        close.sort(key=lambda candidate: max(candidate[2]["current_rmse_mm"], candidate[2]["reference_rmse_mm"]))
        identifier, transform, metrics, reason = close[0]
        if len(close) > 1:
            runner_up = close[1][2]
            gap = max(runner_up["current_rmse_mm"], runner_up["reference_rmse_mm"]) - max(metrics["current_rmse_mm"], metrics["reference_rmse_mm"])
            if gap <= 1:
                return None, None, metrics, "ambiguous_reference"
        return identifier, transform, metrics, reason

    def recognize(self, points):
        import open3d as o3d

        self._o3d = o3d
        self._registration = o3d.pipelines.registration
        data = np.asarray(points)
        if data.ndim != 2 or data.shape[1] < 3:
            return {"identifier": None, "pose": None, "match_reason": "invalid_points"}
        xyz = data[:, :3]
        current = self._pyramid(xyz[np.isfinite(xyz).all(axis=1)])
        if min(len(level.points) for level in current) < 6:
            return {"identifier": None, "pose": None, "match_reason": "insufficient_points"}
        candidates = []
        features = None
        for identifier, path in self.reference_paths.items():
            reference = self._get_reference(identifier, path)
            transform = self._refine(current, reference, np.eye(4))
            metrics, matched = self._score(current[-1], reference[-1], transform)
            reason = None
            if not matched:
                if features is None:
                    features = self._features(current[0])
                if identifier not in self._reference_features:
                    self._reference_features[identifier] = self._features(reference[0])
                transform, metrics, reason = self._global_match(current, reference, features, self._reference_features[identifier])
            candidates.append((identifier, transform, metrics, reason))
        identifier, transform, metrics, reason = self._select_reference(candidates)
        return {
            "identifier": identifier if reason is None else None,
            "pose": pose_from_alignment(transform) if reason is None else None,
            "match_reason": reason,
            "match_metrics": metrics,
        }
