# Spec Delta

## ADDED Requirements

### Requirement: Each evaluated case records its model use
For each case, a run SHALL record, separately for answering, embedding and judging: the configured model, the model the provider reports having served, the number of requests that returned a response, and the input and output tokens reported. Output tokens SHALL include reasoning tokens when the provider's total shows them. Counts the provider doesn't report SHALL be recorded as missing, not as zero.

#### Scenario: Token use recorded
- **GIVEN** the provider reports 1,200 input tokens, 150 completion tokens and 1,650 total tokens for an answer
- **WHEN** the case is evaluated
- **THEN** its result records 1,200 input and 450 output tokens for answering

#### Scenario: Served model differs from the configured one
- **GIVEN** the chat model is configured as `gemini-3.5-flash`
- **WHEN** the provider reports that `gemini-3.6-flash` served the answer
- **THEN** the case's result records both names

#### Scenario: Usage not reported
- **WHEN** the provider reports no token counts for an embedding request
- **THEN** the case is evaluated normally, and its embedding tokens are recorded as missing

### Requirement: Recording model use doesn't affect visitors
Answering a visitor's question SHALL NOT store token use, and `/answer`'s response SHALL be unchanged. A failure to read token use SHALL NOT fail an answer or an evaluated case.

#### Scenario: Visitor question
- **WHEN** a visitor asks a question through `/answer`
- **THEN** the response has the same fields as before, and nothing is written to evaluation storage

### Requirement: A run records its context limit
Each run SHALL record the most passages it lets the model be given. An ordinary evaluation run SHALL use the same limit as `/answer`, 4.

#### Scenario: Ordinary run
- **WHEN** the owner starts an evaluation run with `top_k` 8
- **THEN** the model is given at most 4 passages, as `/answer` would, and the run records a context limit of 4

### Requirement: A run can belong to an experiment
A run started by an experiment SHALL record its experiment, configuration and batch number. It SHALL use the experiment's metrics, thresholds, `top_k` and context limit instead of the evaluation defaults. Every other rule for runs applies unchanged, including pre-flight checks, budgets, pacing, early stopping and one active run at a time.

#### Scenario: Experiment metrics
- **GIVEN** the evaluation defaults score two metrics, and an experiment uses four
- **WHEN** a run of that experiment evaluates an answerable case
- **THEN** the case is scored on all four, and later ordinary runs still score two

### Requirement: Experiment runs stay out of the evaluation history
The evaluation history, its latest run and its suggested baselines SHALL NOT include runs that belong to an experiment. Their requests SHALL still count toward the daily budgets, and a run that belongs to an experiment SHALL still be shown as the active run while it is running.

#### Scenario: History after an experiment batch
- **GIVEN** the newest ordinary run finished yesterday, and an experiment batch finished today
- **WHEN** the admin opens the AI Evaluation page
- **THEN** yesterday's run is shown as the latest, and today's budget use includes the batch's requests
