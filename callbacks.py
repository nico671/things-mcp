import asyncio
import hashlib
import plistlib
import socket
import subprocess
import tempfile
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import uvicorn
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route


HANDLER_SCRIPT = Path(__file__).resolve().parent / "scripts" / "receive_callback.applescript"
REGISTER_HANDLER = """
ObjC.import("AppKit");
ObjC.import("CoreServices");

function run([path, scheme]) {
    const app = $.NSURL.fileURLWithPath(path);
    const status = $.LSRegisterURL(app, true);
    if (status !== 0) throw Error(`Launch Services registration failed (${status})`);

    const url = $.NSURL.URLWithString(`${scheme}://127.0.0.1`);
    const handler = $.NSWorkspace.sharedWorkspace.URLForApplicationToOpenURL(url);
    if (!handler || ObjC.unwrap(handler.path) !== path) {
        throw Error("Launch Services did not select the Things MCP callback handler");
    }
}
"""


def register_callback_handler() -> str:
    script = HANDLER_SCRIPT.read_bytes()
    # Give each handler version its own scheme so an older app cannot receive its URLs.
    version = hashlib.sha256(script).hexdigest()[:12]
    scheme = f"things-mcp-callback-{version}"
    cache = Path.home() / "Library" / "Caches" / "things-mcp"
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    app = cache / f"{scheme}.app"
    if not app.is_dir():
        with tempfile.TemporaryDirectory(dir=cache) as staging:
            bundle = Path(staging) / app.name
            subprocess.run(
                ["/usr/bin/osacompile", "-s", "-o", bundle],
                input=script,
                capture_output=True,
                timeout=10,
                check=True,
            )
            info = bundle / "Contents" / "Info.plist"
            plist = plistlib.loads(info.read_bytes())
            plist.update(
                CFBundleIdentifier=f"org.things-mcp.callback.{version}",
                CFBundleURLTypes=[
                    {"CFBundleURLSchemes": [scheme], "CFBundleTypeRole": "Viewer"}
                ],
                LSBackgroundOnly=True,
            )
            info.write_bytes(plistlib.dumps(plist))
            subprocess.run(
                ["/usr/bin/codesign", "--force", "--sign", "-", bundle],
                capture_output=True,
                timeout=10,
                check=True,
            )
            try:
                bundle.rename(app)
            except OSError:
                if not app.is_dir():
                    raise
    subprocess.run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-e", REGISTER_HANDLER, app, scheme],
        capture_output=True,
        timeout=10,
        check=True,
    )
    return scheme


class CallbackResult(BaseModel):
    outcome: Literal["success", "error", "cancel"]
    parameters: dict[str, str]


@dataclass
class CallbackState:
    port: int
    pending: dict[str, asyncio.Future[CallbackResult]] = field(default_factory=dict)
    _handler_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _handler_scheme: str | None = None

    async def callback_base_url(self) -> str:
        async with self._handler_lock:
            if self._handler_scheme is None:
                try:
                    self._handler_scheme = await asyncio.to_thread(register_callback_handler)
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    detail = str(exc)
                    if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
                        detail = exc.stderr.decode(errors="replace").strip()
                    raise ToolError(
                        f"Could not prepare the background Things callback handler: {detail}. "
                        "The Things command was not sent."
                    ) from exc
        return f"{self._handler_scheme}://127.0.0.1:{self.port}"


def create_callback_app(state: CallbackState) -> Starlette:
    async def receive(request: Request) -> PlainTextResponse:
        if request.method != "GET":
            return PlainTextResponse("Use GET for callbacks.", status_code=405)
        outcome = request.path_params["outcome"]
        if outcome not in {"success", "error", "cancel"}:
            return PlainTextResponse("Unknown callback outcome.", status_code=404)
        future = state.pending.get(request.path_params["request_id"])
        if future is None or future.done():
            return PlainTextResponse("This request is no longer waiting.", status_code=410)
        future.set_result(
            CallbackResult(outcome=outcome, parameters=dict(request.query_params))
        )
        return PlainTextResponse("Result received.", headers={"Cache-Control": "no-store"})

    return Starlette(
        routes=[
            Route("/callbacks/{request_id}/{outcome}", receive, methods=["GET"])
        ]
    )


class CallbackServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        # The MCP process owns shutdown signals; this listener must not intercept them.
        yield


@asynccontextmanager
async def callback_lifespan(_server: MCPServer) -> AsyncIterator[CallbackState]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        state = CallbackState(port=port)
        server = CallbackServer(
            uvicorn.Config(
                create_callback_app(state),
                log_level="warning",
                access_log=False,
                lifespan="off",
                timeout_graceful_shutdown=1,
            )
        )
        server_task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            while not server.started:
                if server_task.done():
                    await server_task
                    raise RuntimeError("The Things callback listener did not start.")
                await asyncio.sleep(0.01)
            yield state
        finally:
            for future in state.pending.values():
                future.cancel()
            state.pending.clear()
            server.should_exit = True
            await server_task
