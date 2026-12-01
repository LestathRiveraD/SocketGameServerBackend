#!/usr/bin/env python3
"""Integration test: connect four clients and verify message broadcasts."""
from __future__ import annotations

import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path

SERVER = Path(__file__).with_name("server.py")


class ChatServerIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Ask the OS for a free local port.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as temp:
            temp.bind(("127.0.0.1", 0))
            cls.port = temp.getsockname()[1]

        cls.process = subprocess.Popen(
            [sys.executable, str(SERVER), "--host", "127.0.0.1", "--port", str(cls.port)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        cls.clients = []
        try:
            for _ in range(100):
                try:
                    probe = socket.create_connection(("127.0.0.1", cls.port), timeout=0.1)
                    probe.close()
                    break
                except OSError:
                    if cls.process.poll() is not None:
                        raise RuntimeError("Server exited before becoming ready")
                    time.sleep(0.05)
            else:
                raise RuntimeError("Server did not start in time")
        except Exception:
            cls.process.terminate()
            cls.process.wait(timeout=2)
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        for client in getattr(cls, "clients", []):
            try:
                client.close()
            except OSError:
                pass
        cls.process.terminate()
        try:
            cls.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            cls.process.kill()
            cls.process.wait(timeout=2)

    def connect_client(self):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=2)
        sock.settimeout(2)
        reader = sock.makefile("r", encoding="utf-8", newline="\n")
        welcome = reader.readline().strip()
        self.assertRegex(welcome, r"^Connected as client-\d+$")
        self.clients.append(sock)
        return sock, reader, welcome.split()[-1]

    def test_four_clients_exchange_messages_and_disconnect_cleanly(self):
        connected = [self.connect_client() for _ in range(4)]
        clients = [item[0] for item in connected]
        readers = [item[1] for item in connected]
        client_ids = [item[2] for item in connected]

        # Each of the four clients sends one message. The other three must
        # receive it; the sender must not receive its own broadcast.
        for index, (sock, reader, client_id) in enumerate(connected):
            message = f"hello-from-user-{index + 1}"
            sock.sendall((message + "\n").encode("utf-8"))

            expected = f"[{client_id}] {message}"
            for other_index, other_reader in enumerate(readers):
                if other_index == index:
                    continue
                received = other_reader.readline().strip()
                self.assertEqual(received, expected)

        # A client disconnecting must not stop the remaining clients.
        clients[0].shutdown(socket.SHUT_RDWR)
        clients[0].close()
        self.clients.remove(clients[0])
        clients[1].sendall(b"still-here-after-disconnect\n")
        for index in (2, 3):
            self.assertEqual(
                readers[index].readline().strip(),
                f"[{client_ids[1]}] still-here-after-disconnect",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
