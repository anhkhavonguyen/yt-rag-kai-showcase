# Spec Delta

## ADDED Requirements

### Requirement: Ordinary runs use the configured chat model unless a setting names another
A run that doesn't belong to an experiment SHALL be answered by the configured chat model, or by the model that the setting `EVAL_CHAT_MODEL` names by its key in the model list. The setting SHALL NOT change who answers visitors, who judges, or which model answers a configuration of an experiment. A model that can't be used SHALL be refused when a run is planned or started, with the reason and before any model request, and SHALL NOT keep the application from starting.

#### Scenario: Run from the AI Evaluation page
- **GIVEN** an OpenRouter key is configured and `EVAL_CHAT_MODEL` isn't set
- **WHEN** the admin starts a run from the AI Evaluation page
- **THEN** the configured chat model answers, with the same estimate as before this change, and OpenRouter receives nothing

#### Scenario: Evaluate Nemotron while Flash's budget is used up
- **GIVEN** `EVAL_CHAT_MODEL` is `nemotron-3.5-super-vl`, and today's budget of Gemini 3.5 Flash is used up
- **WHEN** the admin starts a run from the AI Evaluation page
- **THEN** the confirmation names Nemotron, its answers count toward OpenRouter's budget, and the run starts

#### Scenario: Experiment with the configured model
- **GIVEN** `EVAL_CHAT_MODEL` is `nemotron-3.5-super-vl`
- **WHEN** a batch runs whose baseline has no model of its own
- **THEN** the configured chat model answers the baseline

#### Scenario: Wrong key
- **GIVEN** `EVAL_CHAT_MODEL` is `nvidia`
- **WHEN** the admin plans a run
- **THEN** it is refused, the message names the setting and lists the keys, and the chat page keeps working

### Requirement: Each run records its provider and model
A run SHALL record the provider, the model ID, the host if one is fixed, and the request settings that answered its cases, next to the retrieval settings, prompt version and dataset version that it already records.

#### Scenario: OpenRouter run
- **WHEN** a run is answered by the free Gemma 4 31B
- **THEN** its record names OpenRouter, `google/gemma-4-31b-it:free`, Google AI Studio, the temperature, the most output tokens and the reasoning setting

### Requirement: Models can share one daily budget
Requests to OpenRouter's free models SHALL count toward one shared daily budget, because the provider limits the account and not the model. Requests to other models SHALL keep their budget per model.

#### Scenario: Two free models
- **GIVEN** the shared budget is 45 and a run used 20 requests on Gemma today
- **WHEN** a run with Nemotron is planned
- **THEN** 25 requests are left for it

### Requirement: Each budget follows its provider's day
Budgets of Gemini models SHALL reset at midnight Pacific time. The budget of OpenRouter's free models SHALL reset at midnight UTC.

#### Scenario: Between the two midnights
- **GIVEN** both budgets were used up during 29 December
- **WHEN** a run is planned at 02:00 UTC on 30 December
- **THEN** the OpenRouter budget is full again, and the Gemini budget is still used up

### Requirement: OpenRouter's own count is respected
Before a run with a free OpenRouter model starts, the application SHALL read the account's used and remaining free requests from OpenRouter, without a model request. It SHALL use whichever count leaves fewer requests, its own or OpenRouter's. When the count can't be read, the run SHALL be refused.

#### Scenario: Requests made elsewhere
- **GIVEN** the application counted 5 requests today, and OpenRouter reports 30 of 50 used
- **WHEN** a run that needs 25 requests is started
- **THEN** it is refused, because only 20 are left

#### Scenario: OpenRouter unreachable
- **WHEN** the count can't be read
- **THEN** the run is refused with a message that OpenRouter can't be reached, and no model request is made

### Requirement: Every attempt counts toward the budget
Each request that was sent SHALL be counted, including failed ones and retries. A retry SHALL NOT be made when the budget has no request left for it.

#### Scenario: Retry
- **WHEN** a case needed two attempts
- **THEN** the run's count for that quota rises by 2

#### Scenario: Last request
- **GIVEN** the last request of the budget failed with a temporary failure
- **WHEN** a retry would be allowed otherwise
- **THEN** it isn't made, and the case isn't evaluated

### Requirement: A used-up quota ends the run
When a model's daily quota turns out to be used up during a run, the run SHALL stop at once and finish as `partial`, with the quota as the reason. Its remaining cases SHALL stay pending.

#### Scenario: Limit reached early
- **WHEN** OpenRouter reports the daily limit at the fourth of 10 cases
- **THEN** 3 cases are evaluated, no further request is sent, and the run is `partial`

### Requirement: Waiting isn't counted as latency
The latency recorded for a case SHALL leave out the time spent waiting between requests and before a retry.

#### Scenario: Retry after 12 seconds
- **WHEN** an answer took one failed attempt of 1 second, a wait of 12 seconds and a second attempt of 3 seconds
- **THEN** the wait of 12 seconds isn't part of the case's latency

### Requirement: The judge stays independent of the compared models
Every configuration SHALL be scored by the same configured judge model with the same metrics and thresholds. Choosing a chat model SHALL NOT change the judge. When a compared model is also the judge, the experiment SHALL say that this model scored its own answers.

#### Scenario: OpenRouter answers
- **WHEN** a case is answered by Nemotron
- **THEN** its scores come from the configured judge, as for every other configuration

#### Scenario: The judge is compared
- **GIVEN** Gemini 3.5 Flash-Lite is the judge
- **WHEN** the admin opens an experiment in which it also answers
- **THEN** a note names the configuration whose answers were scored by the model that wrote them
