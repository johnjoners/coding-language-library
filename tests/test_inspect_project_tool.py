import json
import subprocess
import sys
import unittest
from pathlib import Path

from mcp import server


class InspectProjectToolTests(unittest.TestCase):
    def test_non_object_jsonrpc_envelope_returns_error_and_continues(self):
        requests = [[], {"jsonrpc": "2.0", "id": 1, "method": "ping"}]
        completed = subprocess.run(
            [sys.executable, "-m", "mcp.server"],
            input="".join(json.dumps(request) + "\n" for request in requests),
            capture_output=True, text=True, cwd=Path(__file__).parents[1], check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        responses = [json.loads(line) for line in completed.stdout.splitlines()]
        self.assertEqual(responses, [
            {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request: envelope must be an object"}},
            {"jsonrpc": "2.0", "id": 1, "result": {}},
        ])

    def test_null_tool_params_returns_error_and_continues(self):
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": None},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        ]
        completed = subprocess.run(
            [sys.executable, "-m", "mcp.server"],
            input="".join(json.dumps(request) + "\n" for request in requests),
            capture_output=True, text=True, cwd=Path(__file__).parents[1], check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        responses = [json.loads(line) for line in completed.stdout.splitlines()]
        self.assertEqual(responses, [
            {"jsonrpc": "2.0", "id": 1, "error": {"code": -32602, "message": "invalid params: expected an object"}},
            {"jsonrpc": "2.0", "id": 2, "result": {}},
        ])

    def test_array_tool_arguments_return_protocol_error_and_continue(self):
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "search_index", "arguments": []}},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        ]
        completed = subprocess.run(
            [sys.executable, "-m", "mcp.server"],
            input="".join(json.dumps(request) + "\n" for request in requests),
            capture_output=True, text=True, cwd=Path(__file__).parents[1], check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        responses = [json.loads(line) for line in completed.stdout.splitlines()]
        self.assertEqual(responses, [
            {"jsonrpc": "2.0", "id": 1, "error": {"code": -32602, "message": "invalid params: arguments must be an object"}},
            {"jsonrpc": "2.0", "id": 2, "result": {}},
        ])

    def test_rejects_an_empty_project_path(self):
        with self.assertRaisesRegex(ValueError, "path"):
            server.tool_inspect_project({"path": ""})


if __name__ == "__main__":
    unittest.main()
