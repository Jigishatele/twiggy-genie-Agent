"""Tests run against a real server on a free port, with a real MCP client. Each test file gets its own SQLite database."""

import json
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import uvicorn
from anyio.from_thread import start_blocking_portal
from mcp import Client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from app.main import create_app

DATA = Path(__file__).parent.parent / "data"
RESTAURANTS = json.loads((DATA / "restaurants.json").read_text("utf8"))
DISHES = json.loads((DATA / "dishes.json").read_text("utf8"))


class McpUser:
    def __init__(self, portal, client: Client):
        self.portal, self.client = portal, client
        self.tools = portal.call(client.list_tools).tools

    def result(self, outcome) -> dict:
        if not outcome.is_error:
            return outcome.structured_content
        text = outcome.content[0].text
        return json.loads(text) if text.startswith("{") else {"error": {"code": "SCHEMA", "message": text}}

    def call(self, name: str, **args) -> dict:
        return self.result(self.portal.call(self.client.call_tool, name, args))

    def call_together(self, name: str, calls: list[dict]) -> list[dict]:
        """Sends all calls at the same moment."""
        futures = [self.portal.start_task_soon(self.client.call_tool, name, args) for args in calls]
        return [self.result(future.result()) for future in futures]


class Reply:
    def __init__(self, stream: str):
        self.events = [json.loads(line[6:]) for line in stream.split("\n\n") if line.startswith("data: ")]
        self.text = ""
        for event in self.events:
            if event["type"] == "token":
                self.text += event["text"]
            elif event["type"] == "replace":
                self.text = event["text"]
        self.tools = [e["trace"] for e in self.events if e["type"] == "tool_end"]
        self.preview = self._first("preview", "preview")
        self.order = self._first("order", "order")
        self.done = next((e for e in self.events if e["type"] == "done"), None)

    def _first(self, kind: str, key: str):
        return next((e[key] for e in self.events if e["type"] == kind), None)


class TestServer:
    __test__ = False

    def __init__(self, portal, database_url: str, llm=None, stage_seconds: float = 60):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        self.portal, self.base, self._clients = portal, f"http://127.0.0.1:{port}", []
        app = create_app(database_url, llm, port, stage_seconds)
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", timeout_graceful_shutdown=1))
        self.thread = threading.Thread(target=self.server.run)
        self.thread.start()
        while not self.server.started:
            assert self.thread.is_alive(), "the server did not start"
            time.sleep(0.02)
        self.client = httpx.Client(base_url=self.base, timeout=30)

    def http(self, path: str, body=None, token: str = "", method: str = "", cookie: str = "") -> httpx.Response:
        headers = {**({"Authorization": f"Bearer {token}"} if token else {}), **({"Cookie": cookie} if cookie else {})}
        response = self.client.request(method or ("GET" if body is None else "POST"), path, json=body, headers=headers)
        self.client.cookies.clear()
        return response

    def error(self, *args, **kwargs) -> str:
        return self.http(*args, **kwargs).json()["error"]["code"]

    def eval_token(self, **profile) -> str:
        return self.http("/api/eval/token", profile).json()["token"]

    def mcp(self, token: str) -> McpUser:
        http = create_mcp_http_client(headers={"Authorization": f"Bearer {token}"})
        manager = self.portal.wrap_async_context_manager(Client(streamable_http_client(f"{self.base}/mcp", http_client=http)))
        self._clients.append(manager)
        return McpUser(self.portal, manager.__enter__())

    def user(self, **profile) -> McpUser:
        return self.mcp(self.eval_token(**profile))

    def chat(self, token: str, message: str) -> Reply:
        return Reply(self.http("/api/chat", {"message": message}, token).text)

    def close(self) -> None:
        for manager in self._clients:
            manager.__exit__(None, None, None)
        self.client.close()
        self.server.should_exit = True
        self.thread.join()


@pytest.fixture(scope="session")
def portal():
    with start_blocking_portal() as portal:
        yield portal


@pytest.fixture(scope="module")
def database_url(tmp_path_factory) -> str:
    return f"sqlite:///{(tmp_path_factory.mktemp('db') / 'test.db').as_posix()}"


@pytest.fixture(scope="module")
def start(portal, database_url):
    servers: list[TestServer] = []

    def _start(**options) -> TestServer:
        servers.append(TestServer(portal, database_url, **options))
        return servers[-1]

    yield _start
    for server in servers:
        server.close()


@pytest.fixture(scope="module")
def app(start: Callable[..., TestServer]) -> TestServer:
    return start()
