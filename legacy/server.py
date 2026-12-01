#!/usr/bin/env python3
from __future__ import annotations

import argparse
import socket
import threading
from typing import Dict, Optional, Tuple

MAX_CLIENTS = 4
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 5000


class ChatServer:
    def __init__(self, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
                 max_clients: int = MAX_CLIENTS) -> None:
        if max_clients < 1:
            raise ValueError("max_clients must be at least 1")
        self.host = host
        self.port = port
        self.max_clients = max_clients
        self._server_socket: Optional[socket.socket] = None
        self._lock = threading.Lock()
        self._clients: Dict[socket.socket, Tuple[str, Tuple[str, int]]] = {}
        self._next_client_id = 1
        self._stopping = threading.Event()

    def serve_forever(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            self._server_socket = server
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind((self.host, self.port))
            server.listen(self.max_clients)
            server.settimeout(0.5)
            print(f"Listening on {self.host}:{self.port} (max clients: {self.max_clients})")

            try:
                while not self._stopping.is_set():
                    try:
                        conn, address = server.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        if self._stopping.is_set():
                            break
                        raise

                    with self._lock:
                        if len(self._clients) >= self.max_clients:
                            reject = True
                            client_id = ""
                        else:
                            reject = False
                            client_id = f"client-{self._next_client_id}"
                            self._next_client_id += 1
                            self._clients[conn] = (client_id, address)

                    if reject:
                        try:
                            conn.sendall(b"Server is full (maximum 4 clients).\n")
                        except OSError:
                            pass
                        conn.close()
                        continue

                    print(f"{client_id} connected from {address}")
                    try:
                        conn.sendall(f"Connected as {client_id}\n".encode("utf-8"))
                    except OSError:
                        self._remove_client(conn)
                        continue

                    threading.Thread(
                        target=self._handle_client,
                        args=(conn,),
                        daemon=True,
                        name=client_id,
                    ).start()
            finally:
                self.shutdown()

    def _handle_client(self, conn: socket.socket) -> None:
        try:
            # makefile buffers TCP bytes into newline-delimited messages
            with conn.makefile("r", encoding="utf-8", newline="\n") as reader:
                for line in reader:
                    message = line.rstrip("\r\n")
                    if not message:
                        continue
                    with self._lock:
                        client = self._clients.get(conn)
                    if client is None:
                        break
                    client_id, _ = client
                    payload = f"[{client_id}] {message}\n".encode("utf-8")
                    self._broadcast(payload, exclude=conn)
        except (ConnectionError, OSError, UnicodeError) as exc:
            print(f"Client connection ended: {exc}")
        finally:
            self._remove_client(conn)

    def _broadcast(self, payload: bytes, exclude: Optional[socket.socket] = None) -> None:
        # Take a snapshot under lock; perform network I/O outside the lock.
        with self._lock:
            recipients = [sock for sock in self._clients if sock is not exclude]

        for recipient in recipients:
            try:
                recipient.sendall(payload)
            except OSError:
                self._remove_client(recipient)

    def _remove_client(self, conn: socket.socket) -> None:
        with self._lock:
            client = self._clients.pop(conn, None)
        if client is not None:
            print(f"{client[0]} disconnected")
        try:
            conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            conn.close()
        except OSError:
            pass

    def shutdown(self) -> None:
        self._stopping.set()
        if self._server_socket is not None:
            try:
                self._server_socket.close()
            except OSError:
                pass
        with self._lock:
            clients = list(self._clients)
        for conn in clients:
            self._remove_client(conn)


def main() -> None:
    parser = argparse.ArgumentParser(description="Minimal four-client TCP chat server")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Interface to bind (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="TCP port (default: 5000)")
    args = parser.parse_args()
    ChatServer(args.host, args.port).serve_forever()


if __name__ == "__main__":
    main()
