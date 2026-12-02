import queue
import unittest
from unittest.mock import Mock

import numpy as np

from acquisition_sdk import BlockData, InsideData, OutsideData, SubInsideData
from control.DataProcessingProcess import DataProcessingProcess
from control.PipelineRuntime import PipelineRuntime


class CabinetAcquisitionTests(unittest.TestCase):
    def test_complete_cloud_reports_configured_identifier(self):
        results = queue.Queue()
        previews = queue.Queue()
        processor = DataProcessingProcess(queue.Queue(), results, previews)
        # Profile 1 also specifies an internal partition.
        processor._build_block_data = Mock(return_value=BlockData(
            outside_data=[OutsideData(outside_x_min=1822, outside_x_max=2541, outside_y_min=1359, outside_y_max=2987, outside_z_min=0, outside_z_max=1648)],
            inside_data=[InsideData(subinside_datalist=[SubInsideData(
                subinside_x_min=1827, subinside_x_max=2541, subinside_y_min=1943, subinside_y_max=2392, subinside_z_min=730, subinside_z_max=1280,
            )])],
        ))

        processor._process_data({"all_data": np.ones((3, 3))})

        result = results.get_nowait()
        self.assertEqual((result["sequence"], result["identifier"], result["status"]), (1, 1, "matched"))
        self.assertEqual(result, previews.get_nowait()["match_result"])

    def test_ui_keeps_the_displayed_cabinet_id_paired_with_its_cloud(self):
        runtime = PipelineRuntime()
        runtime.running = True
        runtime.result_queue = queue.Queue()
        previews = queue.Queue()
        runtime.collector.set_visualization_queue(previews)
        displayed = {"sequence": 1, "identifier": 2, "status": "matched"}
        next_result = {"sequence": 2, "identifier": None, "status": "unmatched"}
        runtime.result_queue.put(next_result)
        previews.put({"points": np.ones((3, 3)), "match_result": displayed})

        self.assertEqual("匹配序号 2", runtime.poll()["task"].stage)
        self.assertEqual(next_result, runtime.latest_result)

        previews.put({"points": np.zeros((3, 3)), "match_result": next_result})
        self.assertEqual("未匹配到唯一型号", runtime.poll()["task"].stage)
