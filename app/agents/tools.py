"""The agents' MCP client: the MeetKai server's tools, called in this process with the full protocol."""

import logging
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict, List, Optional

from mcp import Client

from ..core import observability
from ..mcp_server.server import TIME_LIMIT_S, create_server
from .state import Finding

logger = logging.getLogger(__name__)

SEARCH, READ = "search_knowledge_base", "get_document_chunks"
# What the Researcher's model may ask for. It never sees a result, so the third tool,
# which returns no passages, would be of no use to it.
OFFERED = (SEARCH, READ)
# The schema fields that every provider understands. The server enforces the others.
_SCHEMA_FIELDS = ("type", "description", "minimum", "maximum")


class Toolbox:
    """The server's tools for one question."""

    def __init__(self, client: Client, tools: List[Any]):
        self._client = client
        self._schemas = {tool.name: tool.input_schema for tool in tools}
        self._descriptions = {tool.name: tool.description for tool in tools}

    def offered(self) -> List[Dict[str, Any]]:
        """The tools for a model, in OpenAI's format."""
        return [{"type": "function", "function": {
            "name": name,
            "description": self._descriptions[name],
            "parameters": {
                "type": "object",
                "properties": {field: {key: value for key, value in schema.items() if key in _SCHEMA_FIELDS}
                               for field, schema in self._schemas[name]["properties"].items()},
                "required": self._schemas[name].get("required", []),
            },
        }} for name in OFFERED]

    def with_defaults(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """The arguments with the tool's defaults filled in, so that equal calls look equal."""
        properties = self._schemas[name]["properties"]
        return {**{field: schema["default"] for field, schema in properties.items() if "default" in schema},
                **arguments}

    async def call(self, name: str, arguments: Dict[str, Any]) -> Optional[List[Finding]]:
        """The passages a tool returns, or None when it failed. One tool span either way."""
        with observability.tool(name) as span:
            span.record(input=arguments)
            started = time.monotonic()
            try:
                result = await self._client.call_tool(name, arguments)
                failure = "ToolError" if result.is_error else None
            except Exception as exc:
                failure = type(exc).__name__
            if failure:
                if time.monotonic() - started >= TIME_LIMIT_S:
                    failure = "Timeout"
                span.fail(failure)
                logger.warning("Tool %s failed: %s", name, failure)
                return None
            findings = _findings(name, result.structured_content)
            span.record(metadata={"results": len(findings)}, output=as_documents(findings))
            return findings


def _findings(tool: str, content: Dict[str, Any]) -> List[Finding]:
    """A result's passages. Those of one document take its title and source from the result itself."""
    return [Finding(
        chunk_id=passage["chunk_id"], text=passage["text"], similarity=passage.get("score"), found_by=tool,
        **{field: passage.get(field, content.get(field)) for field in ("document_id", "title", "source")},
    ) for passage in content["passages"]]


def as_documents(findings: List[Finding]) -> List[Dict[str, Any]]:
    """Passages in the form that traces show."""
    return [{"id": found["chunk_id"], "name": found["title"], "text": found["text"],
             **({} if found["similarity"] is None else {"score": found["similarity"]})} for found in findings]


@asynccontextmanager
async def open_toolbox(server=None) -> AsyncIterator[Toolbox]:
    """A client connected to the MeetKai MCP server, or to the given one."""
    async with Client(server or create_server()) as client:
        yield Toolbox(client, (await client.list_tools()).tools)
