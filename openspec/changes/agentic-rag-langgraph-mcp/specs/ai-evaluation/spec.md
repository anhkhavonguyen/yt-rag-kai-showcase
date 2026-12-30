# Spec Delta

## ADDED Requirements

### Requirement: Ordinary evaluation runs stay single-agent
A run that doesn't belong to an experiment SHALL answer its cases with the single-agent pipeline. Only an experiment's configuration SHALL select multi-agent. Each run SHALL record the pipeline it used.

#### Scenario: Run from the AI Evaluation page
- **WHEN** the admin starts a run from the AI Evaluation page
- **THEN** its cases are answered as `/answer` would answer them, with the same estimate as before, and the run records the single-agent pipeline

### Requirement: Multi-agent cases are judged like any other
A multi-agent case SHALL be judged with the same metrics, thresholds and judge as a single-agent one. The passages judged SHALL be those the Answerer was given, and the answer SHALL be the final one, whatever the Reviewer's verdict.

#### Scenario: Rejected answer
- **WHEN** a case's final answer has the review status `rejected`
- **THEN** it is judged and counted like every other generated answer

### Requirement: Multi-agent requests count toward the daily budgets
Before a multi-agent case starts, the run SHALL reserve the most requests it can make to the answering and the agents' model, each on its own quota. When they don't fit the remaining budgets, the run SHALL stop as it does for any reached budget. Afterwards, only the requests actually attempted SHALL be counted.

#### Scenario: Approved at once
- **GIVEN** a multi-agent case reserved 2 answering and 4 agent model requests
- **WHEN** it is approved at once, using 1 answering and 2 agent model requests
- **THEN** the run counts 1 and 2 for it, and the rest is available to the next case

#### Scenario: Not enough budget left
- **GIVEN** 1 request to the answering model is left in the day's budget
- **WHEN** a multi-agent case is next
- **THEN** no request is made for it, and the run finishes as `partial` with the reason "daily budget reached"

### Requirement: Agent requests are recorded with the case
A multi-agent case's recorded model use SHALL list the agents' requests under answering, separately for each model, with the tokens the provider reported.

#### Scenario: Two models
- **WHEN** a multi-agent case is evaluated
- **THEN** its recorded use for answering has one entry for the answering model and one for the agents' model

### Requirement: Knowledge tools are checked before a multi-agent run
Before any model request, a multi-agent run SHALL check that the knowledge tools can read the documents its cases expect, and SHALL be refused otherwise.

#### Scenario: Read access missing
- **GIVEN** the database no longer lets the tools' credential read the knowledge base
- **WHEN** a batch with a multi-agent configuration is started
- **THEN** it is refused with a message about the tools' read access, and no model request is made

### Requirement: Agent requests are paced without counting the wait
During a run, every model request of an agent SHALL keep the run's minimum gap between requests. The time spent waiting for that gap SHALL NOT count toward the case's latency, or toward the time after which no retry is started.

#### Scenario: Six requests in one case
- **GIVEN** the gap between requests is 6 seconds
- **WHEN** a multi-agent case makes 6 model requests
- **THEN** their starts are at least 6 seconds apart, and the recorded latency leaves out the waiting
