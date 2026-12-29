# Spec Delta

## Purpose

Lets MeetKai write an answer with different language models from different providers, through one interface and one list of models. It exists to compare models fairly and without cost, and to keep answering visitors when the configured model can't.

## ADDED Requirements

### Requirement: Models are defined in one list
The system SHALL keep one list of chat models. Each entry SHALL have a short key, a label, a provider, the provider's exact model ID, its request settings, what the model supports, and its list price. The owner SHALL be able to add or change entries through configuration, without changing code.

#### Scenario: Owner adds a model
- **WHEN** the owner adds an entry for another OpenRouter model in the configuration and restarts the application
- **THEN** the model can be chosen in the lab and the command, like the built-in ones

#### Scenario: Invalid entry
- **WHEN** an entry in the configuration names an unknown provider or has no model ID
- **THEN** the application refuses to start, with a message naming the entry and the field

### Requirement: Model IDs are explicit
An entry SHALL name one specific model. IDs that let a gateway choose the model, or that follow the latest version, SHALL be refused.

#### Scenario: Router ID
- **WHEN** an entry has the model ID `openrouter/free` or `~z-ai/glm-latest:free`
- **THEN** it is refused with a message that a specific model is needed

### Requirement: The configured chat model is always in the list
The list SHALL contain an entry with the key `default` for the chat model of the existing settings. An answer made with it SHALL use the endpoint, prompt, settings, time limit and retries of the existing settings, as `/answer` does without fallback models.

#### Scenario: Default model
- **GIVEN** the settings name `gemini-3.5-flash` with the Gemini endpoint
- **WHEN** a question is answered with the model `default`
- **THEN** the request equals the first one `/answer` would make for the same question and passages

### Requirement: Every model gets the same prompt
For the same question and passages, every model SHALL receive the same system prompt and the same user message.

#### Scenario: Two models
- **WHEN** one question with the same passages is answered by `default` and by an OpenRouter model
- **THEN** the messages sent to both are identical

### Requirement: Each model has its own request settings
Temperature, the most output tokens, the time limit, the number of retries and the reasoning setting SHALL be configurable per model, with defaults from the application or the provider. The settings used SHALL be visible wherever a run's configuration is shown.

#### Scenario: Longer time limit
- **GIVEN** an OpenRouter model has a time limit of 60 seconds and the default model one of 30
- **WHEN** both take 45 seconds to answer
- **THEN** the OpenRouter model's answer is used, and the default model's request has failed with a timeout

### Requirement: Differences between models are respected
A request SHALL use only features that the chosen model's entry says it supports. When a model can't guarantee a JSON schema, the request SHALL ask for plain JSON and the reply SHALL be checked against the schema. A model without tool support SHALL be refused where tools are needed, before any request.

#### Scenario: Model without schema support
- **GIVEN** the free Gemma 4 31B supports JSON replies, but not a JSON schema
- **WHEN** a structured reply is requested from it
- **THEN** the request asks for JSON without a schema, and a reply that doesn't fit is reported as unusable

#### Scenario: Unsupported setting
- **WHEN** no host of an OpenRouter model supports a setting that the request contains
- **THEN** the request fails visibly, instead of the setting being ignored

### Requirement: A model says whether it can be used
Each entry SHALL be reported as available or not. An unavailable one SHALL come with its reason: the provider's key is missing, the model needs credits, or the existing settings point to another provider than the model's. An unavailable model SHALL NOT receive any request.

#### Scenario: No OpenRouter key
- **GIVEN** no OpenRouter key is configured
- **WHEN** the owner looks at the models
- **THEN** the default model is available, and the OpenRouter models are listed as needing a key

#### Scenario: Settings for another provider
- **GIVEN** `OPENAI_BASE_URL` doesn't point to the Gemini API
- **WHEN** the owner looks at the models
- **THEN** Gemini 3.5 Flash-Lite is listed as unavailable for that reason, and the configured key is never sent to Google

### Requirement: Models that cost money are blocked by default
An OpenRouter model whose ID isn't marked as free SHALL be unavailable unless the owner has explicitly allowed paid models. OpenRouter SHALL NOT be allowed to replace a model with its paid version or with any other model.

#### Scenario: Llama without permission to spend
- **GIVEN** an OpenRouter key is configured and paid models aren't allowed
- **WHEN** a request for Llama 4 Scout is attempted
- **THEN** it is refused as needing credits, and nothing is sent

#### Scenario: Free model is overloaded
- **WHEN** the free Gemma model can't answer because its host is overloaded
- **THEN** the request fails, and OpenRouter asks no other model or host

### Requirement: The host of an OpenRouter model is fixed
An OpenRouter entry SHALL name the host that runs the model, and requests SHALL go only to that host, so that results stay comparable.

#### Scenario: Second host appears
- **GIVEN** an entry names Google AI Studio as host
- **WHEN** OpenRouter adds another host for the same model
- **THEN** requests still go to Google AI Studio

### Requirement: Results have one shape for all providers
Every answer SHALL come with the provider, the requested model, the model the provider says it used, the response time, input and output tokens when they are reported, the reason the text ended, and the number of attempts.

#### Scenario: Tokens not reported
- **WHEN** a provider's response has no token counts
- **THEN** the answer is used, and its tokens are reported as unknown, not as 0

#### Scenario: Whole output spent on reasoning
- **WHEN** a model uses all its output tokens for reasoning and returns no text
- **THEN** the request counts as failed, not as an empty answer

### Requirement: Failures have one of six kinds
A failed request SHALL be reported as `not_configured`, `busy`, `quota`, `timeout`, `unavailable` or `error`. The report and the log SHALL contain the error type and HTTP status at most, never the provider's text, the key, the question or the passages.

#### Scenario: Daily limit reached
- **WHEN** OpenRouter refuses a request because the day's free requests are used up
- **THEN** the failure is `quota`, and it isn't retried

#### Scenario: Provider text
- **WHEN** a provider answers with an error message that contains part of the request
- **THEN** that message appears neither in the result nor in the log

### Requirement: Temporary failures are retried once, politely
For OpenRouter models, a `busy` or `unavailable` failure SHALL be retried at most once. The wait SHALL be the one the provider asks for, or 20 seconds without one. When the provider asks for more than 60 seconds, there SHALL be no retry. No other kind of failure SHALL be retried. Visitors' questions follow the stricter rule in "A fallback doesn't keep visitors waiting".

#### Scenario: Host busy for a moment
- **GIVEN** an experiment is answered by an OpenRouter model
- **WHEN** the first request fails with HTTP 429 and a reset time in 12 seconds
- **THEN** the request is repeated once after 12 seconds, and the answer reports 2 attempts

#### Scenario: Timeout
- **WHEN** a request reaches its time limit
- **THEN** the failure is `timeout`, and no second request is made

### Requirement: Visitors get the configured chat model first
`/answer` and the chat page SHALL ask the configured chat model first, and SHALL offer no way to choose another. While it answers, no other model SHALL be asked. The prompt and the fields of the response SHALL stay as before this change.

#### Scenario: Configured model answers
- **WHEN** a visitor asks a question and Gemini 3.5 Flash answers
- **THEN** one chat request was made, as before this change

#### Scenario: Model in a public request
- **WHEN** a visitor sends `{"query": "Who is Kai?", "model": "gemma-4-31b"}` to `/answer`
- **THEN** the configured chat model is asked first, and OpenRouter receives nothing

### Requirement: A fallback model can answer visitors
When the configured chat model fails for any reason, the fallback models SHALL be asked in their order, each once, with the same prompt and the same passages, until one answers. Such an answer SHALL be returned like any generated answer. When none answers, the visitor SHALL get the retrieved passages, as before this change. The question SHALL NOT be embedded or searched again.

#### Scenario: Flash's daily quota is used up
- **GIVEN** the default settings with the Gemini endpoint
- **WHEN** a visitor asks "What can Kai do?" and Gemini 3.5 Flash refuses with HTTP 429
- **THEN** Gemini 3.5 Flash-Lite writes the answer from the same passages, with citations and the answer mode `generated`

#### Scenario: Every model fails
- **WHEN** the configured model and all fallback models fail
- **THEN** the visitor gets the retrieved passages with the answer mode `extractive`

### Requirement: A free fallback is on by default
The fallback models SHALL be a list of keys that the owner can change through configuration. Without a value, it SHALL contain Gemini 3.5 Flash-Lite. The owner SHALL be able to turn the fallback off, which serves visitors as before this change. A key that isn't in the model list SHALL stop the application from starting. A model that is unavailable, or that is the configured chat model itself, SHALL be skipped, and the log SHALL say so once at the start.

#### Scenario: Nothing configured
- **GIVEN** the Gemini endpoint and no setting for the fallback
- **WHEN** the application starts
- **THEN** Gemini 3.5 Flash-Lite is the fallback, with the existing key

#### Scenario: Turned off
- **GIVEN** the owner turned the fallback off
- **WHEN** the configured model fails
- **THEN** no other model is asked, and the visitor gets the retrieved passages

#### Scenario: Another provider is configured
- **GIVEN** `OPENAI_BASE_URL` points to another provider and nothing is set for the fallback
- **WHEN** the application starts
- **THEN** it starts without a fallback, and the log names the skipped model

#### Scenario: Unknown key
- **WHEN** the list names `gemini-flash`, which isn't in the model list
- **THEN** the application refuses to start, with a message naming that key

### Requirement: Fallback models are free
An OpenRouter model that isn't marked as free SHALL NOT be accepted as a fallback, even when paid models are allowed, because anyone can send questions to the public chat.

#### Scenario: Paid model in the list
- **GIVEN** paid models are allowed
- **WHEN** the owner lists Llama 4 Scout as a fallback
- **THEN** the application refuses to start, with a message that a fallback has to be free

### Requirement: A fallback doesn't keep visitors waiting
While at least one fallback model is active, no model SHALL be asked twice for a visitor's question, and the application SHALL NOT wait for a rate limit to pass. No further model SHALL be asked once 40 seconds have passed since the question arrived.

#### Scenario: Provider asks to wait
- **WHEN** Gemini 3.5 Flash refuses a visitor's question and asks to wait 45 seconds
- **THEN** the first fallback model is asked at once

#### Scenario: Slow models
- **GIVEN** two fallback models are listed
- **WHEN** the configured model and the first fallback have both timed out after 50 seconds in total
- **THEN** the second fallback isn't asked, and the visitor gets the retrieved passages

### Requirement: Visitors' questions reach only listed providers
A visitor's question SHALL be sent only to the configured providers of the chat and embedding models, and to the providers of the fallback models. With the default list, that is no provider that didn't receive it before this change.

#### Scenario: OpenRouter key for experiments only
- **GIVEN** an OpenRouter key is configured and the fallback list has its default value
- **WHEN** a visitor asks a question and both Gemini models fail
- **THEN** OpenRouter receives nothing

### Requirement: The fallback is for visitors only
Evaluation runs, experiments, agents and the owner's commands SHALL NOT use a fallback model. When their model fails, the failure SHALL be reported, so that every result comes from the model it names.

#### Scenario: Evaluation while the quota is used up
- **GIVEN** a fallback is active for visitors
- **WHEN** Gemini 3.5 Flash fails during an evaluation run or `python -m evals`
- **THEN** no fallback model is asked, and the case is handled as before this change

### Requirement: The owner can check and try models from the command line
A command SHALL list the models with their provider, model ID and availability, without a model request. On request, it SHALL check at the provider whether each model still exists and is still free, and how many free requests are left today. It SHALL answer one question with a chosen model after showing the requests it will make and asking for confirmation.

#### Scenario: Checking before an experiment
- **WHEN** the owner runs the check
- **THEN** each OpenRouter model is shown as found or missing, with today's used and remaining free requests, and no model request was made

#### Scenario: Trying a model
- **WHEN** the owner asks "What can Kai do?" with `gemma-4-31b` and confirms
- **THEN** the answer, its citations, the model that served it, the response time and the tokens are printed

### Requirement: Tests never contact a provider
Automated tests of the models SHALL run without network access or credentials.

#### Scenario: Continuous integration
- **WHEN** the tests run in CI, where no key is configured
- **THEN** they pass, and any attempt to reach a provider fails the test
