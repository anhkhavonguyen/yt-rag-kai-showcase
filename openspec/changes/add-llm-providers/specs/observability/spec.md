# Spec Delta

## ADDED Requirements

### Requirement: Model spans name the real provider and model
Each LLM span SHALL name the provider that received the request and the exact model ID. Requests to OpenRouter SHALL be labelled `openrouter`, and record the host and the model it reports to have used.

#### Scenario: OpenRouter answer
- **WHEN** a case is answered by the free Gemma 4 31B
- **THEN** its LLM span has the provider `openrouter`, the model `google/gemma-4-31b-it:free`, its tokens and its duration

#### Scenario: Comparing models in Datadog
- **WHEN** the owner groups LLM spans by model
- **THEN** each compared model has its own latency, tokens and errors

### Requirement: Retries and failures are visible
Each attempt SHALL be its own LLM span. The root span SHALL record the number of retries and, when no answer was written, the kind of the last failure.

#### Scenario: Second attempt succeeds
- **WHEN** a request fails with HTTP 503 and its retry succeeds
- **THEN** the trace has two LLM spans, the first marked as failed with the error type and status, and the root span records 1 retry

#### Scenario: Timeout
- **WHEN** a model reaches its time limit
- **THEN** its LLM span is marked as failed, and the root span records the failure `timeout`

### Requirement: Fallback answers can be found
For each question, the root span and the log SHALL name the model that answered and say whether it was a fallback. The owner SHALL be able to filter traces by it. The log SHALL name each model that failed before, with its kind of failure.

#### Scenario: Flash-Lite steps in
- **WHEN** Gemini 3.5 Flash fails with HTTP 429 and Gemini 3.5 Flash-Lite answers a visitor
- **THEN** the trace has a failed span for Flash and a successful one for Flash-Lite, its root span is marked as a fallback answer by Flash-Lite, and the log names both models and the kind of failure

#### Scenario: How often the fallback is needed
- **WHEN** the owner filters the traces of `/answer` by fallback answers
- **THEN** only questions that a fallback model answered are listed

### Requirement: Logs contain no content and no secrets
The application's log SHALL NOT contain visitors' questions, passages, prompts, answers, provider error text or keys, whatever the text capture setting. Failures SHALL be logged by error type and HTTP status. Responses to clients SHALL NOT contain internal error text either.

#### Scenario: Visitor's question
- **WHEN** a visitor asks a question on the chat page
- **THEN** the log has the length of the question and the outcome, but not its text

#### Scenario: Embedding fails
- **WHEN** the embedding provider answers with an error message
- **THEN** the log has the error type and status, and the message appears nowhere in the log or the response
