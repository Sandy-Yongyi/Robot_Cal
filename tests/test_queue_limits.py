import multiprocessing
import queue
import unittest

from model.utils.QueueUtil import QueueLimits


class QueueLimitTests(unittest.TestCase):
    def test_realtime_overflow_is_latched_without_dropping_queued_data(self):
        limits = QueueLimits({"queue_limits": {"realtime_frames": 1}})
        overflow = multiprocessing.Event()
        channel = limits.create("realtime_frames", overflow=overflow)
        try:
            channel.put({"fifo": 325})
            with self.assertRaises(queue.Full):
                channel.put({"fifo": 326})
            self.assertTrue(overflow.is_set())
            self.assertEqual({"fifo": 325}, channel.get(timeout=2))
        finally:
            channel.close()

    def test_configured_queue_rejects_a_non_positive_limit(self):
        with self.assertRaisesRegex(ValueError, "pulse"):
            QueueLimits({"queue_limits": {"pulse": 0}})
