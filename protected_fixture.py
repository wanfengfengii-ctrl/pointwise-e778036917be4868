"""Loopback fixtures for press workbench scenarios."""
import argparse
import json
from contextlib import closing, contextmanager
from http.client import HTTPConnection, RemoteDisconnected
from pathlib import Path
from sqlite3 import OperationalError
from tempfile import TemporaryDirectory
from threading import Thread

from press.impressions import read_impression
from workbench import http as workbench_http
from workbench.storage import open_database, transaction


def create_fixture_server(directory, port=0, *, drop_enabled=False):
    server = workbench_http.create_server(directory, port)

    class FixtureHandler(server.RequestHandlerClass):
        def do_GET(self):
            if self.path == "/healthz":
                self._send(200, {"status": "ready"})
            else:
                super().do_GET()

        def _send(self, status, result):
            if (drop_enabled and self.command == "POST" and 200 <= status < 300
                    and self.headers.get("X-Fixture-Drop-Reply") == "1"):
                self.close_connection = True
                return
            super()._send(status, result)

    server.RequestHandlerClass = FixtureHandler
    return server


class LoopbackClient:
    def __init__(self, port):
        self.port = port

    def call(self, path, body=None, *, status=200, drop_reply=False):
        method = "GET" if body is None else "POST"
        headers = {"Content-Type": "application/json"}
        if drop_reply:
            if body is None:
                raise ValueError("Only a POST reply may be dropped")
            headers["X-Fixture-Drop-Reply"] = "1"
        encoded = None if body is None else json.dumps(body).encode("utf-8")
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            conn.request(method, path, body=encoded, headers=headers)
            try:
                response = conn.getresponse()
            except RemoteDisconnected:
                if drop_reply:
                    return None
                raise
            with response:
                result = json.load(response)
                if drop_reply or response.status != status:
                    raise AssertionError((path, status, response.status, result))
                return result


@contextmanager
def running(directory):
    with create_fixture_server(directory, drop_enabled=True) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        try:
            yield server, LoopbackClient(server.server_port)
        finally:
            server.shutdown()
            worker.join(timeout=5)
            if worker.is_alive():
                raise RuntimeError("Fixture HTTP server did not stop")


@contextmanager
def without_desk(server):
    """Use between requests against an isolated fixture data directory."""
    original = Path(server.desk_path)
    stash = original.with_name(original.name + ".offline")
    stash.mkdir()
    saved = []
    blocked = False
    try:
        for suffix in ("", "-journal", "-wal", "-shm"):
            source = original.with_name(original.name + suffix)
            if source.exists():
                target = stash / source.name
                source.rename(target)
                saved.append((source, target))
        original.mkdir()
        blocked = True
        yield
    finally:
        if blocked:
            original.rmdir()
        for source, target in saved:
            target.rename(source)
        stash.rmdir()


def set_simulated_quality(server, batch, sheet, *, passes):
    """Set the virtual press observation for a sheet that has not been taken."""
    if type(passes) is not bool:
        raise ValueError("passes must be a bool")
    with closing(open_database(server.machine_path)) as db, transaction(db):
        update = db.execute(
            "UPDATE machine_positions SET imprint_ok = ? WHERE batch = ? AND sheet = ? AND consumed = 0",
            (int(passes), batch, sheet),
        )
        if update.rowcount != 1:
            raise ValueError(f"No unused fixture position for {batch}/{sheet}")


def seed(client, order, requests, *, batch="P", shift="day"):
    """Load qualified sheets and submit dispatches. A None value defers dispatch."""
    client.call("/inputs", {
        "batch": batch,
        "specifications": [{"booklet_type": "tactile", "min_um": 150, "max_um": 180}],
        "sheets": [{"sheet": paper, "position": index, "imprint_ok": True}
                   for index, paper in enumerate(order)],
        "booklets": [{"booklet": booklet, "booklet_type": "tactile"} for booklet in requests],
    })
    client.call("/shifts", {"shift": shift, "batch": batch})
    for paper in order:
        client.call("/samples", {"batch": batch, "sheet": paper, "booklet_type": "tactile",
                                 "thickness_um": 165, "mark_ok": True})
    results = {}
    for booklet, candidates in requests.items():
        if candidates is not None:
            results[booklet] = client.call("/dispatch", {
                "shift": shift, "booklet": booklet, "request": "D-" + booklet,
                "candidates": list(candidates),
            })
    return results


def check_fixture():
    k = {"shift": "day", "request": "D-K", "operation": "M-K"}
    u = {"shift": "day", "request": "D-U", "operation": "M-U"}
    with TemporaryDirectory(prefix="protected-press-fixture-") as directory:
        with running(directory) as (server, client):
            assert client.call("/healthz") == {"status": "ready"}
            orders = seed(client, "ABCD", {"K": "ABC", "U": "AB", "V": "D"})
            assert all(order["status"] == "accepted" for order in orders.values()), orders
            first = client.call("/press", k)
            assert (first["take"]["sheet"], first["impression"]["quality"]) == ("A", "pass"), first
            set_simulated_quality(server, "P", "B", passes=False)
            client.call("/press", u, drop_reply=True)
            outcome = client.call("/press/M-U")
            assert (outcome["take"]["sheet"], outcome["impression"]["quality"]) == ("B", "fail"), outcome
            with without_desk(server):
                try:
                    with closing(open_database(server.desk_path)):
                        pass
                except OperationalError:
                    pass
                else:
                    raise AssertionError("The workbench database was still reachable")
                with closing(open_database(server.machine_path)) as machine:
                    original = read_impression(machine, "M-U")
                    assert original.quality == "fail", original
        with running(directory) as (_, client):
            assert client.call("/press", u) == outcome
            takes = client.call("/machine/takes?batch=P")["takes"]
            assert [row["sheet"] for row in takes] == ["A", "B"], takes
    print(json.dumps({"takes": takes, "U": outcome["impression"]}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description="Press workbench loopback fixture")
    parser.add_argument("mode", choices=("serve", "check"))
    parser.add_argument("--host", choices=("127.0.0.1",), default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data-dir", default="data")
    args = parser.parse_args()
    if args.mode == "check":
        check_fixture()
        return
    with create_fixture_server(args.data_dir, args.port) as server:
        print(f"Listening on http://{args.host}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return


if __name__ == "__main__":
    main()
