from types import SimpleNamespace
from unittest.mock import patch
import hmac

from scripts import watcher


def test_mobile_signature_and_expiry():
    with patch("paho.mqtt.client.Client") as factory, patch.object(watcher, "launch_server") as launch:
        watcher.listen_mobile("test")
        client = factory.return_value
        client.on_connect(client, None, None, SimpleNamespace(is_failure=False), None)
        channel = client.subscribe.call_args.args[0]

        def deliver(stamp, key=b"test", retained=False):
            signature = hmac.digest(key, b"start:" + stamp, "sha256").hex().encode()
            msg = SimpleNamespace(topic=channel, retain=retained, payload=stamp + b"." + signature)
            client.on_message(client, None, msg)

        with patch("time.time", return_value=1800000000):
            deliver(b"1799999900")
            deliver(b"1800000000", b"wrong")
            deliver(b"1800000000", retained=True)
            launch.assert_not_called()
            deliver(b"1800000000")
            deliver(b"1800000000")
            launch.assert_called_once()


def test_single_console():
    with patch.object(watcher, "console", None), patch.object(watcher, "last_start", None), patch.object(watcher, "start_console") as start:
        with patch("socket.create_connection", side_effect=ConnectionRefusedError):
            start.return_value.poll.return_value = None
            watcher.launch_server()
            watcher.launch_server()
            start.assert_called_once()
            start.return_value.poll.return_value = 0
            watcher.launch_server()
            assert start.call_count == 2
