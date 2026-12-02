import unittest
from queue import Queue
from unittest.mock import Mock, patch

from acquisition_sdk._internal.plc.PlcCommon import BasePlc
from control.PlcCommunicationProcess import PlcCommunicationProcess
from model.MovingFrameData import END, START, ReceiveMovingFrameData


class PlcReconnectTests(unittest.TestCase):
    def setUp(self):
        self.process = PlcCommunicationProcess(Queue(), stop_event=Mock())
        self.process.connection_type = "tcp"
        self.process.read_data_config = {"plc_connect_max_retries": 2}
        self.process.stop_event.wait.return_value = False
        self.process.plc = BasePlc("1", {"tcp_ip": "127.0.0.1", "tcp_port": 20001, "udp_ip": "127.0.0.1", "udp_port": 6002})

    def test_reconnect_resumes_passive_receive_and_changes_pulse_generation(self):
        disconnected = Mock()
        disconnected.recv.side_effect = ConnectionResetError("connection lost")
        self.process.plc._tcp_socket = disconnected
        self.process.plc_connected = True
        reconnected = Mock()
        reconnected.recv.return_value = START + ReceiveMovingFrameData(ChainPulse=42).to_bytes() + END

        with patch("acquisition_sdk._internal.plc.PlcCommon.socket.socket", return_value=reconnected):
            self.assertTrue(self.process._update_plc_data())
            self.assertEqual(-999, self.process.pulse_queue.get_nowait()["pulse"])
            self.assertTrue(self.process.plc_connected)
            reconnected.sendall.assert_not_called()
            self.assertTrue(self.process._update_plc_data())

        disconnected.close.assert_called_once_with()
        self.assertEqual({"pulse": 42, "fifo": 4, "status": "stopped", "plc_generation": 1}, self.process.pulse_queue.get_nowait())
        disconnected.sendall.assert_not_called()
        reconnected.sendall.assert_not_called()

    def test_reconnect_retries_when_opening_socket_fails(self):
        failed = Mock()
        failed.connect.side_effect = ConnectionRefusedError("connection refused")
        reconnected = Mock()
        with patch("acquisition_sdk._internal.plc.PlcCommon.socket.socket", side_effect=[failed, reconnected]) as sockets:
            self.assertTrue(self.process._handle_connection_error(self.process.plc))

        self.assertEqual(2, sockets.call_count)
        failed.close.assert_called_once_with()
        reconnected.sendall.assert_not_called()
        self.assertTrue(self.process.plc_connected)

    def test_tcp_passively_reads_successive_48_axis_feedback_frames(self):
        first = ReceiveMovingFrameData(ChainPulse=128)
        first.AxisList[-1].Pos = 991
        second = ReceiveMovingFrameData(ChainPulse=132)
        second.AxisList[-1].Pos = 995
        raw_first = START + first.to_bytes() + END
        raw_second = START + second.to_bytes() + END
        self.assertEqual(310, len(raw_first))
        socket = Mock()
        socket.recv.side_effect = [raw_first[:172], raw_first[172:], raw_second]
        self.process.plc._tcp_socket = socket

        for pulse, position in ((128, 991), (132, 995)):
            self.assertTrue(self.process._update_plc_data())
            self.assertEqual(pulse, self.process.plc_data.ChainPulse)
            self.assertEqual(48, len(self.process.plc_data.AxisList))
            self.assertEqual(position, self.process.plc_data.AxisList[-1].Pos)
        socket.sendall.assert_not_called()

    def test_udp_reads_feedback_without_sending_request(self):
        socket = Mock()
        socket.recvfrom.return_value = (START + ReceiveMovingFrameData(ChainPulse=20).to_bytes() + END, ("127.0.0.1", 6002))
        self.process.connection_type = "udp"
        self.process.plc._udp_socket = socket

        self.assertTrue(self.process._update_plc_data())
        self.assertEqual(20, self.process.plc_data.ChainPulse)
        socket.sendall.assert_not_called()
        socket.sendto.assert_not_called()
