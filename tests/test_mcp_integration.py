"""Live loopback Streamable HTTP tests with the official MCP Python SDK."""
import asyncio
import importlib.util
import json
import socket
import tempfile
import unittest
from pathlib import Path

from tests.public_fixtures import fixture, MEMBERS
from workbench.mcp_adapter import build_mcp_server
from workbench.runtime import IntegratedRuntime


@unittest.skipUnless(importlib.util.find_spec("mcp"), "official MCP SDK lock not installed")
class McpHttpIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_real_mcp_client_auth_schemas_and_runtime_authorization(self):
        import uvicorn
        from httpx2 import AsyncClient
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared.exceptions import MCPError
        from mcp.server.auth.provider import AccessToken
        from mcp.server.auth.settings import AuthSettings

        bundle, grant = fixture()
        with tempfile.TemporaryDirectory() as directory:
            runtime = IntegratedRuntime(directory, {"sample_alpha": {"grant": grant, "members": MEMBERS}})
            tokens = {"approved-test-viewer": "v", "approved-test-collector": "c"}

            class Verifier:
                async def verify_token(self, token):
                    subject = tokens.get(token)
                    if subject is None:
                        return None
                    return AccessToken(token=token, client_id="test-host", subject=subject,
                                      scopes=["ontology"], resource=None)

            auth = AuthSettings(
                issuer_url="http://127.0.0.1",
                resource_server_url="http://127.0.0.1",
                required_scopes=["ontology"],
                validate_token_resource=False,
            )
            verifier = Verifier()
            server = build_mcp_server(runtime, token_verifier=verifier, auth=auth)
            app = server.streamable_http_app(json_response=True, stateless_http=True)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            service = uvicorn.Server(uvicorn.Config(
                app, host="127.0.0.1", port=port, log_level="critical", access_log=False,
            ))
            task = asyncio.create_task(service.serve())
            try:
                for _ in range(100):
                    if service.started:
                        break
                    if task.done():
                        await task
                    await asyncio.sleep(0.05)
                self.assertTrue(service.started, "MCP Streamable HTTP server did not start")
                url = f"http://127.0.0.1:{port}/mcp"
                async with AsyncClient(headers={"Authorization": "Bearer approved-test-viewer"}) as http:
                    async with Client(streamable_http_client(url, http_client=http)) as client:
                        listed = await client.list_tools()
                        expected = json.loads((Path(__file__).resolve().parents[1] / "contracts" / "mcp_server_v1.json").read_text())
                        actual = {tool.name: tool for tool in listed.tools}
                        self.assertEqual(set(actual), {tool["name"] for tool in expected["tools"]})
                        for contract in expected["tools"]:
                            self.assertEqual(actual[contract["name"]].input_schema, contract["inputSchema"])
                            self.assertEqual(actual[contract["name"]].output_schema, contract["outputSchema"])

                        coverage = await client.call_tool("oe_source_coverage", {"project": "sample_alpha"})
                        self.assertFalse(coverage.is_error)
                        self.assertEqual(coverage.structured_content["project"], "sample_alpha")
                        self.assertEqual(coverage.structured_content["transport_configured"], 0)

                        denied = await client.call_tool("oe_module_build", {"project": "sample_alpha", "expected": 0})
                        self.assertTrue(denied.is_error)
                        self.assertIn("access_denied", denied.content[0].text)
                        self.assertNotIn("principal", actual["oe_module_build"].input_schema["properties"])

                        cross_project = await client.call_tool("oe_source_coverage", {"project": "sample_beta"})
                        self.assertTrue(cross_project.is_error)
                        self.assertIn("access_denied", cross_project.content[0].text)

                        bad_page = await client.call_tool("oe_module_query", {"project": "sample_alpha", "offset": -1})
                        self.assertTrue(bad_page.is_error)
                        self.assertIn("invalid_request", bad_page.content[0].text)
                        page = await client.call_tool("oe_module_query", {
                            "project": "sample_alpha", "offset": 0, "limit": 1,
                        })
                        self.assertFalse(page.is_error)
                        self.assertEqual(page.structured_content["reason"], "no_module_release")
                        over_budget = await client.call_tool("oe_module_query", {
                            "project": "sample_alpha", "limit": 101,
                        })
                        self.assertTrue(over_budget.is_error)
                        self.assertIn("invalid_request", over_budget.content[0].text)

                    async with AsyncClient(headers={"Authorization": "Bearer approved-test-collector"}) as http:
                        async with Client(streamable_http_client(url, http_client=http)) as client:
                            imported = await client.call_tool("oe_research_ingest", {
                                "project": "sample_alpha", "expected": 0, "export": bundle,
                            })
                            self.assertFalse(imported.is_error)
                            self.assertGreater(imported.structured_content["facts"], 0)
                            draft = await client.call_tool("oe_draft_summary", {"project": "sample_alpha"})
                            self.assertFalse(draft.is_error)
                            queued = await client.call_tool("oe_construction_enqueue", {
                                "project": "sample_alpha", "expected": draft.structured_content["revision"],
                                "request_id": "mcp-cancel-flow",
                            })
                            self.assertFalse(queued.is_error)
                            job_id = queued.structured_content["id"]
                            self.assertEqual(queued.structured_content["state"], "queued")
                            cancelled = await client.call_tool("oe_construction_cancel", {
                                "project": "sample_alpha", "job_id": job_id,
                            })
                            self.assertFalse(cancelled.is_error)
                            self.assertEqual(cancelled.structured_content["state"], "cancelled")

                            tokens.pop("approved-test-collector")
                            with self.assertRaises(MCPError):
                                revoked = await client.call_tool("oe_construction_jobs", {"project": "sample_alpha"})
            finally:
                service.should_exit = True
                await asyncio.wait_for(task, timeout=10)


if __name__ == "__main__":
    unittest.main()
