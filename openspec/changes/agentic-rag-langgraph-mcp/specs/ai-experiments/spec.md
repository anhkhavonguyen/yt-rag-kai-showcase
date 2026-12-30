# Spec Delta

## ADDED Requirements

### Requirement: An experiment can compare pipelines
The published parameters SHALL include the pipeline, with the named choices single-agent (the production default) and multi-agent. A configuration that doesn't set it SHALL use single-agent, and any other value SHALL be refused.

#### Scenario: Single against multi-agent
- **WHEN** the admin creates an experiment whose configurations differ only in the pipeline
- **THEN** it is accepted, and each configuration's cases are answered by its own pipeline

#### Scenario: Pipeline and model together
- **WHEN** a configuration sets the pipeline to multi-agent and the model to the free Gemma 4 31B
- **THEN** its cases are answered by the agents, with Gemma writing the answers

#### Scenario: Unknown pipeline
- **WHEN** a configuration sets the pipeline to `swarm`
- **THEN** the experiment is refused with a message naming the configuration and the allowed choices

#### Scenario: Experiment from before this change
- **GIVEN** a stored experiment whose configurations have no pipeline
- **WHEN** its next batch runs
- **THEN** every configuration is answered by the single-agent pipeline

### Requirement: The pipeline comparison is offered as a template
The lab SHALL offer a template that compares single-agent, as the baseline, with multi-agent, both with the same model, 6 passages retrieved and a context limit of 4, on all four metrics.

#### Scenario: Choosing the template
- **WHEN** the admin picks the template
- **THEN** the form is filled in with both configurations, and nothing starts

### Requirement: Batches plan for each pipeline's most requests
A batch SHALL be planned and estimated with the most requests that each configuration's pipeline can make per case: 1 request to the configuration's model for single-agent; 2 to it and 4 to the agents' model for multi-agent. Requests that count on the same quota SHALL be added together.

#### Scenario: Ten Flash requests left
- **GIVEN** Gemini Flash has 10 requests left today and no case is partly done
- **WHEN** the owner continues an experiment with one single-agent and one multi-agent configuration, both with Flash
- **THEN** the batch covers 3 cases, planned at 9 Flash requests

#### Scenario: Free OpenRouter model
- **GIVEN** 45 free OpenRouter requests are left and no case is partly done
- **WHEN** the owner continues the same experiment with Gemma in both configurations
- **THEN** the batch covers 15 cases, planned at 45 OpenRouter requests

### Requirement: Agent settings are controlled variables
For an experiment with a multi-agent configuration, the first batch SHALL also freeze the agents' model with its settings, and the version of the agents' instructions and limits. A change in either SHALL refuse further batches. Other experiments SHALL NOT be affected by them.

#### Scenario: Agent instructions changed
- **GIVEN** a pipeline experiment has one finished batch
- **WHEN** the Reviewer's instructions change and the owner continues it
- **THEN** the batch is refused with a message naming the agent instructions

#### Scenario: Retrieval experiment already running
- **GIVEN** a single-agent experiment was started before this change
- **WHEN** the owner continues it after this change
- **THEN** the batch isn't refused because of agent settings

### Requirement: Pipelines are compared on everything they use
Tokens and cost of a multi-agent answer SHALL include every agent's requests, and its latency SHALL cover the whole flow. Differences between pipelines SHALL NOT be dismissed because the passages were the same.

#### Scenario: Cost of a reviewed answer
- **WHEN** a multi-agent case used the answering model twice and the agents' model four times
- **THEN** its answer tokens and cost include all six requests, each at its own model's price

#### Scenario: Same passages, different answers
- **WHEN** both pipelines gave the model the same passages in every compared case, and enough cases were compared
- **THEN** the verdict follows from the scores, and isn't "no real difference"
