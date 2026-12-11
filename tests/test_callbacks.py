import asyncio
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from mcp.server.mcpserver.exceptions import ToolError
from starlette.requests import Request

from callbacks import CallbackState, create_callback_app
from things import execute_url


class CallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_commands_use_background_callbacks(self):
        state = CallbackState(port=12345)
        scheme = "things-mcp-callback-1234567890ab"
        receive = create_callback_app(state).routes[0].endpoint

        async def launch(executable, option, url, **kwargs):
            self.assertEqual((executable, option), ("/usr/bin/open", "-g"))
            params = parse_qs(urlsplit(url).query)
            title = params["title"][0]
            for outcome in ("success", "error", "cancel"):
                callback = urlsplit(params[f"x-{outcome}"][0])
                self.assertEqual(callback.scheme, scheme)
                self.assertEqual(callback.netloc, "127.0.0.1:12345")
                _, route, request_id, callback_outcome = callback.path.split("/")
                self.assertEqual((route, callback_outcome), ("callbacks", outcome))
                if outcome == title:
                    request = Request({
                        "type": "http",
                        "method": "GET",
                        "path_params": {"request_id": request_id, "outcome": outcome},
                        "query_string": f"item={title}".encode(),
                    })
                    self.assertEqual((await receive(request)).status_code, 200)
                    self.assertEqual((await receive(request)).status_code, 410)
            return AsyncMock(returncode=0)

        with (
            patch("callbacks.register_callback_handler", return_value=scheme) as setup,
            patch("things.asyncio.create_subprocess_exec", side_effect=launch),
        ):
            outcomes = ("success", "error", "cancel")
            results = await asyncio.gather(*(
                execute_url(f"things:///add?title={outcome}", state)
                for outcome in outcomes
            ))
            setup.assert_called_once_with()
        self.assertEqual([result.outcome for result in results], list(outcomes))
        self.assertEqual([result.parameters["item"] for result in results], list(outcomes))
        self.assertFalse(state.pending)

    async def test_setup_failure_does_not_launch_things(self):
        state = CallbackState(port=12345)
        with (
            patch("callbacks.register_callback_handler", side_effect=OSError("test failure")),
            patch("things.asyncio.create_subprocess_exec") as launch,
            self.assertRaisesRegex(ToolError, "The Things command was not sent"),
        ):
            await execute_url("things:///add?title=test", state)
        launch.assert_not_called()
        self.assertFalse(state.pending)

    async def test_timeout_cleans_up_without_retrying(self):
        state = CallbackState(port=12345)
        with (
            patch("callbacks.register_callback_handler", return_value="test-callback"),
            patch("things.asyncio.create_subprocess_exec", return_value=AsyncMock(returncode=0)) as launch,
            patch("things.CALLBACK_TIMEOUT_SECONDS", 0),
            self.assertRaisesRegex(ToolError, "outcome is unknown"),
        ):
            await execute_url("things:///add?title=test", state)
        launch.assert_awaited_once()
        self.assertFalse(state.pending)
