import unittest

from mcp import server


class ServerToolMetadataTests(unittest.TestCase):
    def test_every_tool_is_annotated_read_only_and_closed_world(self):
        for name, (_, specification) in server.TOOLS.items():
            with self.subTest(tool=name):
                self.assertEqual(specification["annotations"], {
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                })


if __name__ == "__main__":
    unittest.main()
