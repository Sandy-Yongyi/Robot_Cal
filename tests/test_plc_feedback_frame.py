import unittest


class PlcFeedbackFrameTests(unittest.TestCase):
    def test_feedback_preserves_axis_layout_and_received_flags(self):
        from model.MovingFrameData import ReceiveMovingFrameData

        frame = ReceiveMovingFrameData(ChainPulse=2030, ChainSpeed=26, HeartBeat=123, Status=1, Operate=127)
        frame.AxisList[-1].Speed = 17
        restored, offset = ReceiveMovingFrameData.from_bytes(frame.to_bytes())

        self.assertEqual(302, offset)
        self.assertEqual((2030, 26, 123, 1, 127), (restored.ChainPulse, restored.ChainSpeed, restored.HeartBeat, restored.Status, restored.Operate))
        self.assertEqual(48, len(restored.AxisList))
        self.assertEqual(17, restored.AxisList[-1].Speed)
