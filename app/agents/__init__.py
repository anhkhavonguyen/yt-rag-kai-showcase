"""
Answers a question with three agents: a Researcher, an Answerer and a Reviewer.

- `run.py` has the limits, and the counts and clock of one question.
- `state.py` has what the agents hand to each other, and where the flow goes next.
- `researcher.py`, `answerer.py` and `reviewer.py` are the agents.
- `tools.py` calls the MeetKai MCP server; `graph.py` connects the agents with LangGraph.
- `service.py` answers a question; `routes.py` has the admin page and its API.

Admin only: visitors keep the single-agent pipeline. `app.main` imports `routes.py`,
which loads neither LangGraph nor MCP; the first question does.
Design: openspec/changes/agentic-rag-langgraph-mcp/design.md
"""

import os

# LangGraph brings LangSmith, which uploads every question and answer when one of these
# is "true". Set here, because this always runs before LangGraph is imported.
for _name in ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2"):
    os.environ[_name] = "false"
