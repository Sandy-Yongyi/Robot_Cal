import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
from scipy.spatial.transform import Rotation

from control.DataProcessingProcess import DataProcessingProcess
from acquisition_sdk import CabinetPointCloudRecognizer
from acquisition_sdk._internal.dataprocess.complete_workpiece.CabinetPointCloudRecognizer import pose_from_alignment


class CabinetPointCloudRecognizerTests(unittest.TestCase):
    def test_registration_recovers_origin_relative_pose(self):
        rng = np.random.default_rng(0)
        points = rng.uniform(0, 220, size=(2400, 3))
        for axis, face in enumerate(np.array_split(points, 3)):
            face[:, axis] = 0
        points += [350, 280, 150]
        rotation = Rotation.from_euler("xyz", [0, 0, 2], degrees=True)
        with TemporaryDirectory() as directory:
            np.savetxt(Path(directory) / "reference.txt", points)
            matcher = CabinetPointCloudRecognizer({"reference_identifier": 12, "reference_path": "reference.txt"}, directory)
            result = matcher.recognize(rotation.apply(points))
        self.assertEqual(result["identifier"], 12)
        pose = result["pose"]
        np.testing.assert_allclose([pose[key] for key in ("dx_mm", "dy_mm", "dz_mm")], [0, 0, 0], atol=1)
        self.assertAlmostEqual(pose["rz_deg"], 2, delta=0.15)

    def test_multiple_references_choose_matching_geometry_and_refuse_a_tie(self):
        rng = np.random.default_rng(17)
        points = rng.uniform(0, 250, size=(2400, 3))
        for axis, face in enumerate(np.array_split(points, 3)):
            face[:, axis] = 0
        points += [350, 280, 150]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            np.savetxt(root / "other.txt", points * 3)
            np.savetxt(root / "reference.txt", points)
            references = [{"identifier": 1, "path": "other.txt"}, {"identifier": 2, "path": "reference.txt"}]
            matcher = CabinetPointCloudRecognizer({"references": references}, root)
            result = matcher.recognize(points + [5, -4, 6])
            self.assertEqual(result["identifier"], 2)
            pose = result["pose"]
            np.testing.assert_allclose([pose[key] for key in ("dx_mm", "dy_mm", "dz_mm")], [5, -4, 6], atol=1)
            references[0]["path"] = "reference.txt"
            matcher = CabinetPointCloudRecognizer({"references": references}, root)
            result = matcher.recognize(points)
            self.assertIsNone(result["identifier"])
            self.assertIsNone(result["pose"])
            self.assertEqual(result["match_reason"], "ambiguous_reference")

    def test_pose_uses_common_zero_and_inverse_alignment(self):
        transform = np.eye(4)
        transform[:3, :3] = Rotation.from_euler("xyz", [3, -8, 12], degrees=True).as_matrix()
        transform[:3, 3] = [10, -20, 30]
        pose = pose_from_alignment(np.linalg.inv(transform))
        np.testing.assert_allclose(pose["transform_ref_to_current"], transform, atol=1e-10)
        np.testing.assert_allclose([pose[key] for key in ("dx_mm", "dy_mm", "dz_mm")], [10, -20, 30], atol=1e-10)
        np.testing.assert_allclose([pose[key] for key in ("rx_deg", "ry_deg", "rz_deg")], [3, -8, 12], atol=1e-10)

    def test_second_method_receives_original_xyz_and_preserves_result_channel(self):
        points = np.array([[1, 2, 3]])
        worker = SimpleNamespace(
            read_data_config={"workpiece_origin_side": "right"},
            matching_method="point_cloud",
            recognizer=Mock(),
            sequence=0,
            result_queue=Mock(),
            viz_queue=None,
            _has_valid_points=DataProcessingProcess._has_valid_points,
            _build_block_data=Mock(return_value=None),
            _push_visualization_data=Mock(),
        )
        worker.recognizer.recognize.return_value = {"identifier": 12, "pose": {"dx_mm": 10}}
        DataProcessingProcess._process_data(worker, {"all_data": points})
        self.assertIs(worker.recognizer.recognize.call_args.args[0], points)
        result = worker.result_queue.put.call_args.args[0]
        self.assertEqual((result["identifier"], result["status"], result["pose"]["dx_mm"]), (12, "matched", 10))


if __name__ == "__main__":
    unittest.main()
