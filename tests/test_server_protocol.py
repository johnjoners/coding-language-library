import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).parents[1]


def run_stdio(messages):
    input_text = "".join(message if isinstance(message, str) else json.dumps(message) + "\n"
                          for message in messages)
    completed = subprocess.run(
        [sys.executable, "-m", "mcp.server"], input=input_text,
        capture_output=True, text=True, cwd=ROOT, check=False,
    )
    return completed


class ServerProtocolTests(unittest.TestCase):
    def assert_ping_survives(self, message):
        completed = run_stdio([message, {"jsonrpc": "2.0", "id": 99, "method": "ping"}])
        self.assertEqual(completed.returncode, 0, completed.stderr)
        responses = [json.loads(line) for line in completed.stdout.splitlines()]
        self.assertEqual(len(responses), 2, completed.stdout)
        self.assertEqual(responses[-1], {"jsonrpc": "2.0", "id": 99, "result": {}})
        return responses[0]

    def test_all_tools_advertise_output_schemas_and_structured_results(self):
        from mcp.server import handle
        tools = handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        self.assertEqual(len(tools), 10)
        for tool in tools:
            with self.subTest(tool=tool["name"]):
                self.assertEqual(tool["outputSchema"]["type"], "object")
                self.assertIn("required", tool["outputSchema"])
        for name in ("inspect_project", "guide_build_project"):
            tool = next(tool for tool in tools if tool["name"] == name)
            self.assertEqual(tool["inputSchema"]["required"], ["path"])
            properties = tool["inputSchema"]["properties"]
            self.assertIn("continuation_token", properties)
            self.assertIn("max_bytes", properties)
            self.assertIn("offset", properties)
            self.assertEqual(tool["outputSchema"]["properties"]["pagination"]["type"], "object")

    def test_unpaired_surrogate_request_id_is_echoed_and_server_continues(self):
        response = self.assert_ping_survives({"jsonrpc": "2.0", "id": "\ud800", "method": "ping"})
        self.assertEqual(response, {"jsonrpc": "2.0", "id": "\ud800", "result": {}})

    def test_surrogate_in_project_manifest_is_returned_and_server_continues(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "package.json").write_text(
                json.dumps({"dependencies": {"example": "\ud800"}}), encoding="utf-8")
            response = self.assert_ping_survives({
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "inspect_project", "arguments": {"path": str(Path(directory).resolve())}},
            })
            self.assertFalse(response["result"]["isError"])
            project = json.loads(response["result"]["content"][0]["text"])["data"]
            self.assertEqual(project["dependencies[0]"]["requirement"], "\ud800")

    def test_nonfinite_limit_is_invalid_params_and_server_continues(self):
        message = ('{"jsonrpc":"2.0","id":1,"method":"tools/call",'
                   '"params":{"name":"search_index","arguments":{"query":"python","limit":1e400}}}\n')
        response = self.assert_ping_survives(message)
        self.assertEqual(response["id"], 1)
        self.assertEqual(response["error"]["code"], -32602)

    def test_nested_nonfinite_parameter_is_invalid_and_server_continues(self):
        response = self.assert_ping_survives(
            '{"jsonrpc":"2.0","id":1,"method":"ping","params":{"x":[{"y":-1e400}]}}\n')
        self.assertEqual(response["id"], 1)
        self.assertEqual(response["error"]["code"], -32602)

    def test_nonfinite_id_returns_invalid_request_and_server_continues(self):
        response = self.assert_ping_survives('{"jsonrpc":"2.0","id":1e400,"method":"ping"}\n')
        self.assertIsNone(response["id"])
        self.assertEqual(response["error"]["code"], -32600)

    def test_null_id_is_a_request_and_notifications_have_no_reply(self):
        completed = run_stdio([
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": None, "method": "ping"},
            {"jsonrpc": "2.0", "id": 99, "method": "ping"},
        ])
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual([json.loads(line) for line in completed.stdout.splitlines()], [
            {"jsonrpc": "2.0", "id": None, "result": {}},
            {"jsonrpc": "2.0", "id": 99, "result": {}},
        ])

    def test_non_json_numeric_constants_return_parse_error_and_continue(self):
        for constant in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(constant=constant):
                message = ('{"jsonrpc":"2.0","id":1,"method":"ping","params":{"n":'
                           + constant + '}}\n')
                response = self.assert_ping_survives(message)
                self.assertEqual(response["id"], None)
                self.assertEqual(response["error"]["code"], -32700)

    def test_invalid_envelopes_return_invalid_request_and_continue(self):
        cases = [
            ({"id": 1, "method": "ping"}, 1),
            ({"jsonrpc": "1.0", "id": 2, "method": "ping"}, 2),
            ({"jsonrpc": "2.0", "id": 3}, 3),
            ({"jsonrpc": "2.0", "id": 4, "method": None}, 4),
            ({"jsonrpc": "2.0"}, None),
            ({"jsonrpc": "2.0", "id": True, "method": "ping"}, None),
            ({"jsonrpc": "2.0", "id": [], "method": "ping"}, None),
        ]
        for message, expected_id in cases:
            with self.subTest(message=message):
                response = self.assert_ping_survives(message)
                self.assertEqual(response["id"], expected_id)
                self.assertEqual(response["error"]["code"], -32600)

    def test_scalar_ping_params_return_invalid_params_and_continue(self):
        for params in (None, 1, "bad", True):
            with self.subTest(params=params):
                response = self.assert_ping_survives({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": params})
                self.assertEqual(response["id"], 1)
                self.assertEqual(response["error"]["code"], -32602)

    def test_non_string_tool_names_return_invalid_params_and_continue(self):
        for name in ([], {}, ["ping"]):
            with self.subTest(name=name):
                response = self.assert_ping_survives({
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": name, "arguments": {}},
                })
                self.assertEqual(response, {
                    "jsonrpc": "2.0", "id": 1,
                    "error": {"code": -32602, "message": "invalid params: tool name must be a string"},
                })

    def test_deep_json_returns_parse_error_and_continue(self):
        for depth in (1200, 5000):
            with self.subTest(depth=depth):
                response = self.assert_ping_survives("[" * depth + "]" * depth + "\n")
                self.assertEqual(response, {
                    "jsonrpc": "2.0", "id": None,
                    "error": {"code": -32700, "message": "parse error"},
                })

    def test_excessive_integer_returns_parse_error_and_continue(self):
        response = self.assert_ping_survives('{"id":' + "9" * 5000 + ',"method":"ping"}\n')
        self.assertEqual(response, {
            "jsonrpc": "2.0", "id": None,
            "error": {"code": -32700, "message": "parse error"},
        })

    def test_deep_request_id_returns_bounded_error_and_continue(self):
        nested_id = "[" * 700 + "0" + "]" * 700
        message = ('{"jsonrpc":"2.0","id":' + nested_id +
                   ',"method":"tools/call","params":{"name":[],"arguments":{}}}\n')
        response = self.assert_ping_survives(message)
        self.assertEqual(response, {
            "jsonrpc": "2.0", "id": None,
            "error": {"code": -32600, "message": "invalid request: excessively nested value"},
        })

    def test_other_non_object_envelopes_return_bounded_errors_and_continue(self):
        for envelope in (None, True, 42, "ping", [], {}):
            with self.subTest(envelope=envelope):
                message = envelope if envelope != "ping" else '"ping"\n'
                if envelope == {}:
                    message = {"id": 1, "method": "tools/call", "params": []}
                response = self.assert_ping_survives(message)
                self.assertIn("error", response)
                self.assertLess(len(json.dumps(response)), 200)


if __name__ == "__main__":
    unittest.main()
