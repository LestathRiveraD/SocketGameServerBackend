# Legacy: TCP chat server (not used)

`server.py` is the first prototype: a raw TCP chat server for 4 clients that speaks newline text.
It was replaced by the Socket.IO game server in `server/` (issue #7), because the clients use
Socket.IO. It is kept here only for reference: nothing imports it, and `pytest` does not run
`test_server.py` (see `testpaths` in `pytest.ini`).

To try it anyway: `python legacy/server.py --port 5001`, and `python -m unittest legacy/test_server.py`.
