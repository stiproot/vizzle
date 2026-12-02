"""Tests for the live-reload server."""

import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from vizzle_cli import server


def test_inject_live_reload() -> None:
    page = "<html><body><p>hi</p></body></html>"
    injected = server.inject_live_reload(page)
    assert "EventSource" in injected
    assert injected.index("EventSource") < injected.index("</body>")


def test_hub_wait_times_out_without_change() -> None:
    hub = server.ReloadHub()
    generation = hub.generation
    assert hub.wait_for_change(generation, timeout=0.05) == generation


def test_hub_wakes_waiters_on_notify() -> None:
    hub = server.ReloadHub()
    seen: list[int] = []
    thread = threading.Thread(target=lambda: seen.append(hub.wait_for_change(hub.generation, timeout=5.0)))
    thread.start()
    time.sleep(0.05)
    hub.notify()
    thread.join(timeout=5.0)
    assert seen == [1]


def test_source_watch_dirs_prunes_vendored_and_hidden_trees(tmp_path: Path) -> None:
    for rel in ("src/app", "node_modules/dep/lib", ".git/objects", "packages/core/src", "target/debug"):
        (tmp_path / rel).mkdir(parents=True)

    watched = {str(p.relative_to(tmp_path)) for p in server.source_watch_dirs(tmp_path)}
    assert {".", "src", "src/app", "packages", "packages/core", "packages/core/src"} <= watched
    assert not any(part in name for name in watched for part in ("node_modules", ".git", "target"))


def test_source_watch_dirs_respects_the_limit(tmp_path: Path) -> None:
    for i in range(10):
        (tmp_path / f"d{i}").mkdir()
    assert len(server.source_watch_dirs(tmp_path, limit=4)) == 4


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any directory")
def test_source_watch_dirs_skips_unreadable_subtrees(tmp_path: Path) -> None:
    blocked = tmp_path / "state"
    (blocked / "inner").mkdir(parents=True)
    (tmp_path / "src").mkdir()
    blocked.chmod(0o000)
    try:
        watched = {str(p.relative_to(tmp_path)) for p in server.source_watch_dirs(tmp_path)}
        assert "src" in watched
        assert not any(name.startswith("state") for name in watched)
    finally:
        blocked.chmod(0o755)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any directory")
def test_watcher_survives_an_unreadable_directory(tmp_path: Path) -> None:
    """Repos routinely hold state dirs owned by another user (e.g. a container
    volume); one must not take live reload down with it."""
    blocked = tmp_path / "state"
    blocked.mkdir()
    (blocked / "data").write_text("x")
    blocked.chmod(0o000)
    (tmp_path / "app.py").write_text("class A:\n    pass\n")

    hub = server.ReloadHub()
    stop = threading.Event()
    errors: list[str] = []
    thread = server.start_watcher(tmp_path, hub, stop, errors.append)
    try:
        time.sleep(0.5)  # let the watcher settle
        assert thread.is_alive()
        assert errors == []

        generation = hub.generation
        (tmp_path / "app.py").write_text("class A:\n    x: int\n")
        assert hub.wait_for_change(generation, timeout=10.0) != generation
    finally:
        stop.set()
        blocked.chmod(0o755)


def test_server_serves_page_and_pushes_reload_on_file_change(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("class A:\n    pass\n")

    hub = server.ReloadHub()
    stop = threading.Event()
    httpd = server.make_server(lambda: "<html><body>ok</body></html>", hub, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    server.start_watcher(tmp_path, hub, stop)
    port = httpd.server_address[1]

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            body = response.read().decode()
        assert "ok" in body and "EventSource" in body

        events: list[bytes] = []

        def listen() -> None:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/events", timeout=10) as stream:
                events.append(stream.readline())

        listener = threading.Thread(target=listen, daemon=True)
        listener.start()
        time.sleep(0.5)  # let the watcher and the SSE subscription settle

        (tmp_path / "app.py").write_text("class A:\n    x: int\n")
        listener.join(timeout=10.0)
        assert events and events[0].startswith(b"data: reload")
    finally:
        stop.set()
        httpd.shutdown()
        httpd.server_close()


def test_loopback_server_refuses_a_foreign_host_header() -> None:
    # A DNS-rebinding page reaches 127.0.0.1 with its own hostname in `Host`.
    hub = server.ReloadHub()
    httpd = server.make_server(lambda: "<html><body>ok</body></html>", hub, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    try:
        for host in ("127.0.0.1", "localhost", "[::1]"):
            request = urllib.request.Request(f"http://127.0.0.1:{port}/", headers={"Host": f"{host}:{port}"})
            with urllib.request.urlopen(request, timeout=5) as response:
                assert response.status == 200
        request = urllib.request.Request(f"http://127.0.0.1:{port}/", headers={"Host": f"attacker.example:{port}"})
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(request, timeout=5)
        assert err.value.code == 400
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_page_the_core_refuses_shows_the_error_and_still_reloads() -> None:
    """A selection the reader is mid-way through fixing must not end the request."""

    def refuse() -> str:
        raise ValueError("the include globs (x/**) match none of the 3 source files under .")

    hub = server.ReloadHub()
    httpd = server.make_server(refuse, hub, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            body = response.read().decode()
        assert response.status == 200
        assert "Error: the include globs (x/**)" in body
        assert "EventSource" in body, "the error page must keep the live-reload hook"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_host_classification() -> None:
    assert (
        server.host_is_loopback("127.0.0.1") and server.host_is_loopback("::1") and server.host_is_loopback("localhost")
    )
    assert not server.host_is_loopback("0.0.0.0") and not server.host_is_loopback("attacker.example")
    assert server.request_host("[::1]:8499") == "::1"
    assert server.request_host("localhost:8499") == "localhost"
    assert server.request_host("localhost") == "localhost"
    assert server.request_host(None) == ""
