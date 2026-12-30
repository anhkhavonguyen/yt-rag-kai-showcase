# Spec Delta

## ADDED Requirements

### Requirement: Each multi-agent answer is recorded as one trace
Each multi-agent question SHALL produce one trace whose root span records the answer mode, review status, whether there was a retry, the number of model retries and failed tool calls, citations and latency. Each run of an agent SHALL be one agent span under it, in the order they ran.

#### Scenario: Answer with one rewrite
- **WHEN** an answer is rejected once, rewritten and approved
- **THEN** the trace has agent spans for researcher, answerer, reviewer, answerer and reviewer, and its root span is tagged as retried and `approved`

#### Scenario: Finding rejected answers
- **WHEN** the owner filters traces in Datadog by the review status `rejected`
- **THEN** the traces of those answers are listed

### Requirement: Each knowledge tool call is one tool span
Each MCP tool call SHALL be recorded as one tool span under the agent that made it, with the tool's name, its arguments, the number of results and its outcome. The embedding and search it causes SHALL appear under it.

#### Scenario: Search by the Researcher
- **WHEN** the Researcher searches the knowledge base
- **THEN** its span contains a tool span named `search_knowledge_base`, which contains the embedding and retrieval spans

#### Scenario: Time limit reached
- **WHEN** a tool call reaches its time limit
- **THEN** its tool span is marked as failed with a timeout, and shows how long it took

#### Scenario: Refused call
- **WHEN** a tool call is refused because of its arguments
- **THEN** its tool span is marked as failed, by error type only

### Requirement: Agent spans aren't metered as model calls
Only actual model requests SHALL be recorded as LLM spans, one for each attempt, with its provider and model. A multi-agent answer SHALL make at most 6 of them, not counting retries after temporary failures. Agent and tool spans SHALL NOT be LLM spans.

#### Scenario: Approved at once
- **WHEN** a multi-agent answer is approved at once
- **THEN** its trace has exactly 3 LLM spans: one each for the Researcher, the Answerer and the Reviewer

### Requirement: Agent traces follow the text capture setting
When `OBSERVABILITY_CAPTURE_TEXT` is `false`, agent and tool spans SHALL contain no question, search query, passage, draft or review text, only lengths, names, IDs, scores, counts and outcomes.

#### Scenario: Text capture off
- **GIVEN** `OBSERVABILITY_CAPTURE_TEXT` is `false`
- **WHEN** the admin asks "What can Kai do?" with the multi-agent pipeline
- **THEN** that text and the Reviewer's reasons appear nowhere in the trace, while the steps, tool names and review status do

### Requirement: Multi-agent answers carry the live answer checks
The root span of a multi-agent answer SHALL carry the same rule-based answer checks as a single-agent one.

#### Scenario: Generated answer
- **WHEN** a multi-agent answer is generated with tracing on
- **THEN** its root span has `retrieval_top_score`, `cites_sources`, `citations_valid` and `plain_text`
