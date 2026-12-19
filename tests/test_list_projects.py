import json
import unittest
from unittest.mock import AsyncMock, patch

from things import mcp


class ListProjectsTests(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_lists_distinct_projects_with_typed_children(self):
        project = {
            "id": "project-1",
            "title": "Research",
            "notes": "Project notes",
            "tags": ["Work, internal"],
            "status": "open",
            "area": "Work",
            "area_id": "area-1",
            "activation_date": "2026-12-11",
            "deadline_date": None,
            "creation_date": "2026-12-09T12:30:00-05:00",
            "modification_date": "2026-12-10T12:30:00-05:00",
            "completion_date": None,
            "cancellation_date": None,
        }
        todo = {
            **{key: value for key, value in project.items() if key != "area_id"},
            "id": "todo-1",
            "title": "Read sources",
            "project": "Research",
            "list_id": "project-1",
            "status": "completed",
            "completion_date": "2026-12-10T12:30:00-05:00",
        }
        native_projects = [
            {**project, "items": [todo]},
            {**project, "id": "project-2", "area": None, "area_id": None, "items": []},
        ]
        output = json.dumps({"items": native_projects}).encode()
        process = AsyncMock(returncode=0, communicate=AsyncMock(return_value=(output, b"")))

        tool = next(tool for tool in await mcp.list_tools() if tool.name == "list_projects")
        self.assertFalse(tool.model_dump(by_alias=True)["inputSchema"].get("properties"))
        with patch("reads.asyncio.create_subprocess_exec", return_value=process) as launch:
            response = await mcp.call_tool("list_projects", {})

        launch.assert_awaited_once()
        self.assertEqual(launch.call_args.args[2:], ("projects",))
        self.assertFalse(response.is_error, response.content)
        result = response.structured_content
        first, second = result["items"]
        self.assertEqual((first["id"], second["id"]), ("project-1", "project-2"))
        self.assertEqual(first["title"], second["title"])
        self.assertEqual(first["tags"], ["Work, internal"])
        self.assertEqual((first["area"], first["area_id"]), ("Work", "area-1"))
        self.assertIsNone(second["area_id"])
        self.assertEqual(second["items"], [])
        self.assertFalse(first["completed"])
        self.assertFalse(first["canceled"])
        child, = first["items"]
        self.assertEqual((child["status"], child["list_id"]), ("completed", "project-1"))
        self.assertEqual(child["when_date"], "2026-12-11")
        self.assertIsNone(child["heading"])
        self.assertIn("headings", result["unavailable_fields"])
        self.assertIn("items.heading", result["unavailable_fields"])

    async def test_mcp_lists_no_projects(self):
        process = AsyncMock(returncode=0, communicate=AsyncMock(return_value=(b'{"items": []}', b"")))
        with patch("reads.asyncio.create_subprocess_exec", return_value=process):
            response = await mcp.call_tool("list_projects", {})
        self.assertFalse(response.is_error, response.content)
        self.assertEqual(response.structured_content["items"], [])
