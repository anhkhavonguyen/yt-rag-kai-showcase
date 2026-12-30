# Spec Delta

## ADDED Requirements

### Requirement: The agents run inside the one free service
The multi-agent pipeline and its MCP server SHALL run in the existing free web service. They SHALL NOT need another service, worker, port, paid plan or secret.

#### Scenario: Blueprint unchanged
- **WHEN** this change is deployed
- **THEN** `render.yaml` still defines one web service on the free plan, with no new secret

### Requirement: The agents cost nothing until they are used
Starting the application and answering visitors SHALL NOT load the agent and MCP libraries. They SHALL be loaded in the background by the first multi-agent question, while other requests are still answered.

#### Scenario: Only visitors
- **WHEN** the service starts and answers questions through `/answer`
- **THEN** neither library is loaded

#### Scenario: First multi-agent question
- **WHEN** the libraries are being loaded for the first multi-agent question
- **THEN** `/healthz` still answers

### Requirement: Agent libraries send nothing to third parties
The agent libraries SHALL NOT send questions, evidence, answers or usage data to any tracing or telemetry service of their own, even when environment variables ask for it.

#### Scenario: LangSmith variables present
- **GIVEN** the environment turns on LangSmith tracing and has a LangSmith key
- **WHEN** a multi-agent question is answered
- **THEN** nothing is sent to LangSmith

### Requirement: Setup and limits are documented
The README and the deployment guide SHALL explain what the agents and tools do, the requests a question can make per model, the settings, how to check that the tools' database access is read-only, how to connect a local MCP client, and how to measure memory use.

#### Scenario: Owner prepares the first question
- **WHEN** the owner follows the deployment guide
- **THEN** they can confirm read-only access and see what one question can cost before asking it
