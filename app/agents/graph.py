"""
The flow between the agents, as a LangGraph graph:

    researcher -> answerer -> reviewer -> done
        ^            ^           |
        |            +--rewrite--+
        +------------research----+

Compiled once. Nothing is kept between questions: there is no checkpointer, and
what one question uses travels with it as the graph's context.
"""

from langgraph.graph import END, START, StateGraph

from .answerer import answerer
from .researcher import researcher
from .reviewer import reviewer
from .run import AgentRun
from .state import State, after_review, first_state
from .tools import open_toolbox

# The longest path has 6 steps. LangGraph stops the flow beyond this, should the routing ever be wrong.
_STEP_LIMIT = 8


def _build():
    flow = StateGraph(State, context_schema=AgentRun)
    flow.add_node("researcher", researcher)
    flow.add_node("answerer", answerer)
    flow.add_node("reviewer", reviewer)
    flow.add_edge(START, "researcher")
    flow.add_conditional_edges("researcher", lambda state: END if state["stopped"] else "answerer",
                               ["answerer", END])
    flow.add_conditional_edges("answerer", lambda state: END if state["stopped"] else "reviewer", ["reviewer", END])
    flow.add_conditional_edges("reviewer", lambda state: after_review(state) or END, ["answerer", "researcher", END])
    return flow.compile()


_GRAPH = _build()


async def run_agents(question: str, make_run, server=None):
    """(the final state, its AgentRun). `make_run` gets the tools and returns the AgentRun."""
    async with open_toolbox(server) as toolbox:
        run = make_run(toolbox)
        state = await _GRAPH.ainvoke(first_state(question), context=run, config={"recursion_limit": _STEP_LIMIT})
    return state, run
