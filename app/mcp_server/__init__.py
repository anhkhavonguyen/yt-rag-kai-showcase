"""
MeetKai's MCP server: three read-only tools for looking things up in the knowledge base.

- `reader.py` reads the knowledge base with the key that can't write.
- `server.py` offers the tools, checks their input, and limits size and time.
- `python -m app.mcp_server` starts it for an MCP client on this computer.

The web app offers no address for it, and importing `app.main` doesn't load it.
Design: openspec/changes/agentic-rag-langgraph-mcp/design.md, Decisions 1 to 3.
"""
