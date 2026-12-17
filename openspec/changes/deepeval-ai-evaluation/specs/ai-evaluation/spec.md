# Spec Delta

## Purpose

Measures the quality of the assistant's answers over a versioned dataset with metrics scored by a language model acting as judge:
- faithfulness and contextual recall by default;
- answer relevancy and contextual precision when enabled.

Runs are stored with their configuration, so the owner can see whether a change to the prompt, model, embeddings or retrieval made answers better or worse. Everything runs on free plans, within daily request budgets.

## ADDED Requirements

### Requirement: The evaluation dataset is kept in the repository
The repository SHALL hold one evaluation dataset file. Each case has:
- a unique ID;
- a question;
- an expected answer;
- the IDs of the default documents expected to support it;
- tags;
- whether the profile can answer it.

The dataset SHALL be validated before any run and by the test suite. A case with an unknown field, a duplicate ID, an empty question or expected answer, or an unknown document ID is invalid.

#### Scenario: Valid dataset
- **WHEN** the test suite checks the dataset
- **THEN** every case ID is unique, every expected document is a default document ID, and every answerable case lists at least one expected document

#### Scenario: Invalid case
- **GIVEN** a case lists the document `kai_salary_v1`, which is not a default document
- **WHEN** a run is requested
- **THEN** the run is refused before any model request, with a message naming that case's ID

### Requirement: The dataset covers the assistant's documented behavior
The dataset SHALL hold at least 30 cases and at most 100. Each of these categories, by tag, SHALL appear at least twice:
- single-document facts;
- multi-document synthesis or comparison;
- processes or approaches;
- "who" questions;
- the "Kai" / "Kha Vo" alias;
- questions the profile can't answer.

The dataset SHALL also tag between 5 and 10 cases `smoke`. Together these cover every category at least once, for low-cost routine runs.

#### Scenario: Coverage
- **WHEN** the test suite reads the dataset
- **THEN** it holds between 30 and 100 cases, and each listed category tag appears on at least two cases

#### Scenario: Smoke subset
- **WHEN** the test suite reads the dataset
- **THEN** between 5 and 10 cases are tagged `smoke`, and together they carry every category tag

#### Scenario: Unanswerable question
- **WHEN** the dataset is read
- **THEN** it contains "What are Kai's rates?", marked unanswerable, whose expected answer says the profile doesn't cover it and points to Kai's LinkedIn

### Requirement: Expected answers are grounded in the knowledge base
Each answerable case's expected answer SHALL state only facts found in its expected documents' text in the default documents. Each unanswerable case's expected answer SHALL state that the profile doesn't cover the question.

#### Scenario: Owner verification
- **WHEN** the owner reviews the dataset before the first run
- **THEN** every expected answer can be traced to the text of its listed documents, or is a statement that the profile doesn't cover the question

### Requirement: A run evaluates a selection of the dataset
A run SHALL evaluate all cases, or only the cases with given IDs or given tags, optionally capped at a number of cases, in dataset order. A run MAY set `top_k` between 1 and 20; otherwise it uses `/answer`'s default. An unknown case ID or tag, or an empty selection, SHALL be refused before any model request.

#### Scenario: Run by tag
- **WHEN** the owner starts a run for the tag `multi-doc`
- **THEN** only cases tagged `multi-doc` are evaluated, in dataset order

#### Scenario: Unknown case ID
- **WHEN** the owner starts a run for the case ID `nope`
- **THEN** the run is refused and no model request is made

### Requirement: Cases are answered through the same pipeline as `/answer`
Each case's question SHALL be answered by the same question-answering pipeline that serves `/answer`: same retrieval, prompt, chat model and fallback behavior. It SHALL give the same text, citations and answer mode that `/answer` would return for the same question and `top_k` at that moment.

The models are those configured for the process running the evaluation. A command-line run may therefore evaluate another chat model through its own settings, and the run records which model it used.

#### Scenario: Same answer as a visitor
- **GIVEN** the knowledge base and model configuration are unchanged
- **WHEN** a case is evaluated with `top_k` 6
- **THEN** its recorded answer text, citations and answer mode are those the pipeline produces for that question with `top_k` 6

### Requirement: Each case records what the model saw and produced
For each evaluated case, the run SHALL record:
- the question;
- the generated answer;
- the answer mode;
- the citations;
- every passage given to the model, in rank order, with its chunk ID, text and similarity score;
- the expected answer;
- the expected documents;
- the pipeline latency and the judge's duration.

#### Scenario: Retrieved passages recorded
- **GIVEN** retrieval gives the model `kai_overview_v1#1` (0.82) and `kai_dxc_v1#1` (0.61)
- **WHEN** the case is evaluated
- **THEN** its result lists both passages in that order, with their text and scores

### Requirement: Faithfulness counts unsupported claims as unfaithful
Faithfulness SHALL be the fraction of the answer's claims that the passages given to the model support. A claim the passages neither support nor contradict SHALL count as unfaithful, as a contradicted claim does.

#### Scenario: Invented salary
- **GIVEN** no passage mentions a salary
- **WHEN** the answer states "Kai expects 5,000 USD a month"
- **THEN** that claim counts as unfaithful and lowers the faithfulness score

#### Scenario: Fully supported answer
- **WHEN** every claim in the answer is supported by a passage given to the model
- **THEN** faithfulness is 1

### Requirement: The metric set is configurable and defaults to two metrics
By default, runs SHALL score faithfulness and contextual recall only, which keeps judge requests low on the free tier. Answer relevancy and contextual precision SHALL be available through configuration, without code changes. Faithfulness SHALL always be scored; a configuration without it SHALL be rejected. Each run SHALL record its metric set.

#### Scenario: Default metrics
- **WHEN** a run starts with no metric configuration
- **THEN** each answerable case is scored on faithfulness and contextual recall, and no judge request is made for answer relevancy or contextual precision

#### Scenario: Faithfulness left out
- **GIVEN** the metric configuration lists only `contextual_recall`
- **WHEN** the application or the command loads its settings
- **THEN** loading fails with a message naming the metric setting, and no run can start

### Requirement: Answer relevancy measures whether the question was answered
When enabled, answer relevancy SHALL be the fraction of the answer's statements that are relevant to the question asked.

#### Scenario: Off-topic padding
- **GIVEN** answer relevancy is enabled
- **WHEN** an answer to "Where did Kai work before Orient Software?" spends half its statements on Kai's certifications
- **THEN** answer relevancy is below 1

### Requirement: Contextual precision measures retrieval ranking
When enabled, contextual precision SHALL score from 0 to 1 whether the passages relevant to the expected answer are ranked above irrelevant ones. It SHALL be 1 when every relevant passage is ranked first.

#### Scenario: Relevant passage ranked second
- **GIVEN** contextual precision is enabled, and only the second of four passages given to the model is relevant to the expected answer
- **WHEN** the case is scored
- **THEN** contextual precision is below 1

### Requirement: Contextual recall measures whether retrieval found what the answer needs
Contextual recall SHALL be the fraction of the expected answer's statements that can be attributed to the passages given to the model.

#### Scenario: Missing document
- **GIVEN** the expected answer draws on `kai_dxc_v1` and `kai_current_role_v1`
- **WHEN** retrieval gives the model only `kai_current_role_v1`
- **THEN** contextual recall is below 1

### Requirement: Metrics apply according to whether the case is answerable
Answerable cases SHALL be scored on every enabled metric. Unanswerable cases SHALL be scored only on whichever of faithfulness and answer relevancy are enabled. For unanswerable cases, contextual precision and recall are recorded as not applicable and excluded from averages.

#### Scenario: Unanswerable case
- **WHEN** "What are Kai's rates?" is evaluated with the default metrics
- **THEN** its result has a faithfulness score, contextual recall is marked not applicable, and no judge request is made for contextual recall

### Requirement: Expected-document retrieval is checked without a model
For each answerable case, the run SHALL record whether any expected document is among the passages given to the model. The check uses document IDs only and makes no model request.

#### Scenario: Retrieval miss
- **GIVEN** a case expects `kai_dxc_v1`
- **WHEN** no passage given to the model belongs to `kai_dxc_v1`
- **THEN** its result records an expected-document miss

### Requirement: Thresholds are configurable and decide each case's result
Each metric SHALL have a pass threshold between 0 and 1, configurable without code changes. The defaults are:
- faithfulness 0.8;
- answer relevancy 0.7;
- contextual precision 0.7;
- contextual recall 0.7.

A case SHALL pass only when its answer was generated and every enabled metric that applies to it scored at or above its threshold. A run SHALL record the thresholds it used.

#### Scenario: One metric under threshold
- **GIVEN** the faithfulness threshold is 0.8
- **WHEN** a case scores faithfulness 0.75 and every other metric above its threshold
- **THEN** the case fails, and the failure names faithfulness

#### Scenario: Threshold changed
- **WHEN** the owner sets the contextual recall threshold to 0.9 and starts a run
- **THEN** that run uses 0.9 and records it

### Requirement: Metric reasons are generated only on request
Metric reasons SHALL NOT be generated by default, because each one costs an extra judge request per metric. A run MAY ask for them. The dashboard SHALL offer to re-run a single case with reasons, after showing its estimate.

#### Scenario: Default run
- **WHEN** an answerable case is evaluated with the default settings
- **THEN** the judge receives 4 requests for it (3 for faithfulness, 1 for contextual recall), and its result has scores without reasons

#### Scenario: Explaining a failure
- **WHEN** the admin asks the dashboard to explain a failed case
- **THEN** the page shows that one-case run's estimate, and after confirmation starts it with reasons, as a new run

### Requirement: Answers that weren't generated are not judged
When the pipeline returns an extractive, no-results or error answer for a case, the run SHALL NOT send it to the judge. It SHALL record the case as not evaluated, with the reason, and count it as failed.

#### Scenario: Chat model rate-limited
- **WHEN** a case's answer mode is `extractive`
- **THEN** no judge request is made for it, and it is recorded as not evaluated because the model was unavailable

### Requirement: A run reports summary scores
A finished run SHALL record:
- each enabled metric's mean, over the evaluated cases it applies to;
- the overall score, the unweighted mean of the enabled metrics' means;
- the number of cases selected, evaluated, passed, failed and not evaluated;
- the expected-document hit rate;
- its duration.

#### Scenario: Summary
- **GIVEN** 30 cases are selected, 28 are evaluated and 22 pass
- **WHEN** the run finishes
- **THEN** it records 30 selected, 28 evaluated, 22 passed, 8 failed and 2 not evaluated, along with each metric's mean over the cases it applies to and the overall score

### Requirement: A run has a status
A run SHALL have one of these statuses:
- `running`;
- `completed`: every selected case was evaluated;
- `partial`: it finished or stopped with some cases not evaluated;
- `failed`: it stopped on an unexpected error, recorded by error type only;
- `interrupted`: its process ended before it finished.

#### Scenario: Some cases not evaluated
- **WHEN** a run finishes and two cases were not evaluated
- **THEN** its status is `partial`

### Requirement: Problems that block a run are found before any model request
Before its first model request, a run SHALL check the following. If any check fails, the run SHALL be refused with a message naming the problem, and SHALL make no model request:
- the dataset and selection are valid;
- the evaluation library is available to the process;
- the evaluation storage exists;
- no other run is active;
- the knowledge base holds at least one chunk of every expected document of the selected cases;
- the daily request budgets allow the run.

#### Scenario: Knowledge base replaced
- **GIVEN** the knowledge base no longer holds any chunk of `kai_dxc_v1`
- **WHEN** a run including a case that expects `kai_dxc_v1` is requested
- **THEN** the run is refused, the message names `kai_dxc_v1`, and no model request is made

#### Scenario: Storage not set up
- **GIVEN** the evaluation tables have not been created
- **WHEN** a run is requested
- **THEN** the run is refused with a message saying to run the evaluation SQL script

### Requirement: A run records a knowledge-base fingerprint
Each run SHALL record a fingerprint of the knowledge base's chunk IDs and texts at the start of the run. It SHALL also record whether the knowledge base matches the default documents the dataset was written from.

#### Scenario: Knowledge base edited between runs
- **GIVEN** the owner edits a document's text in the admin editor between two runs
- **WHEN** the two runs are compared
- **THEN** their fingerprints differ, and the later run records that the knowledge base doesn't match the default documents

### Requirement: Only one run is active at a time
At most one run SHALL be active across the dashboard and the CLI. A request to start a run while another is active SHALL be refused. A `running` run whose progress hasn't been updated for 10 minutes SHALL be reported as `interrupted` and SHALL NOT block a new run.

#### Scenario: Second run requested
- **WHEN** the owner starts a run while another run is active
- **THEN** the request is refused, and the active run continues

#### Scenario: Instance restarted mid-run
- **GIVEN** a run stopped updating 12 minutes ago because its process ended
- **WHEN** the owner opens the dashboard or starts a new run
- **THEN** the old run is shown as `interrupted`, and the new run starts

### Requirement: Runs execute in the background
Starting a run from the dashboard SHALL return as soon as the pre-flight checks pass, with the run's ID. The cases are evaluated afterwards. Each case's result SHALL be stored as soon as it is evaluated, so progress and partial results are visible while the run continues.

#### Scenario: Progress
- **GIVEN** a run of 30 cases has evaluated 12
- **WHEN** the owner views the run
- **THEN** 12 results are shown, and progress reads 12 of 30

### Requirement: Runs pace their model requests
A run SHALL wait at least a configurable interval between the starts of its model requests: judge requests, and each case's pipeline step. The default is 6 seconds; 0 turns pacing off.

#### Scenario: Default pacing
- **WHEN** a run makes judge requests with the default interval
- **THEN** no two of its requests start less than 6 seconds apart

### Requirement: Runs stop early when the model is persistently unavailable
A run SHALL stop as soon as either happens:
- three consecutive cases are not evaluated, because the chat model was unavailable or the judge failed;
- the judge is rate-limited twice in a row on the same request, once on the first attempt and again on a single retry made after waiting a minute.

The run records the remaining cases as not evaluated, with the reason "stopped early", and finishes as `partial`.

#### Scenario: Judge daily quota exhausted
- **WHEN** a judge request is rate-limited, and its one retry a minute later is rate-limited too
- **THEN** the run stops at once, makes no further model requests, and finishes as `partial`, with the remaining cases marked "stopped early"

#### Scenario: Chat model unavailable
- **WHEN** three consecutive cases get an extractive answer because the chat model was unavailable
- **THEN** the run stops, makes no further model requests, and finishes as `partial`

### Requirement: Each model a run calls has a daily request budget
Each model that a run calls for chat or judging SHALL have a daily request budget, configurable without code changes. A model without a budget SHALL NOT be called. The quota day SHALL start at midnight Pacific time, when Gemini's daily quotas reset. Each run SHALL record the requests it made per model.

#### Scenario: Model without a budget
- **GIVEN** the configured judge model has no budget
- **WHEN** a run is requested
- **THEN** the run is refused with a message naming the model, and no model request is made

### Requirement: Budgets refuse and stop runs
A run SHALL be refused before any model request if, for any model it calls, the requests recorded by evaluation runs since the quota day began, plus the run's estimate, exceed that model's budget. The refusal message names the model, the requests used and needed, and the budget. A running run SHALL stop when its recorded requests to a model reach that model's budget.

#### Scenario: Over budget
- **GIVEN** the chat model's budget is 10, and evaluation runs have used 8 of its requests today
- **WHEN** a run of 6 cases is requested
- **THEN** the run is refused with a message naming the chat model, 8 used, 6 needed and the budget of 10, and no model request is made

#### Scenario: Budget reached during a run
- **WHEN** a running run's requests to the judge model reach its budget
- **THEN** the run stops, makes no further model requests, and finishes as `partial`, with the remaining cases marked "stopped early: daily budget reached"

### Requirement: Evaluation runs only on free plans
Evaluation SHALL NOT need any paid plan or service. It SHALL run on the existing Render free web service, the Gemini API free tier, and the Supabase and Datadog free plans. It SHALL add no new hosted service, background worker, scheduled job or disk. The judge SHALL default to the lowest-cost Gemini model, `gemini-3.5-flash-lite`.

#### Scenario: Default judge
- **WHEN** a run starts with no judge model configured
- **THEN** every judge request uses `gemini-3.5-flash-lite`

### Requirement: A server without the evaluation library shows results only
When the evaluation library isn't installed on the server, the dashboard SHALL still show results, history and comparisons. The server SHALL refuse to start runs, and the dashboard SHALL point to the command-line tool.

#### Scenario: Library not on the server
- **GIVEN** the server's image doesn't include the evaluation library
- **WHEN** the admin opens the evaluation page
- **THEN** stored runs are shown, the run controls are replaced by a note naming the command-line tool, and a request to start a run answers 503

### Requirement: Runs and results are stored separately from production data
Runs and per-case results SHALL be stored in the knowledge base's database, in their own tables. Neither table SHALL be readable or writable with the public (anon) key. Evaluation runs SHALL NOT add, change or delete knowledge-base chunks.

#### Scenario: Anon key
- **WHEN** a client queries the evaluation tables with the public key
- **THEN** no rows are returned, and writes are refused

#### Scenario: Knowledge base after a run
- **WHEN** a run finishes, whatever its outcome
- **THEN** the knowledge base holds exactly the chunks it held before

### Requirement: Each run records its configuration
Each run SHALL record:
- the chat, embedding and judge models;
- `top_k` and temperature;
- a version of the system prompt;
- the evaluation library's version;
- the commit;
- the dataset's name and a version derived from the selected cases' content;
- the knowledge-base fingerprint;
- the enabled metrics, and whether metric reasons were generated;
- the requests it made per model;
- how it was started (dashboard or CLI) and an optional note.

#### Scenario: Prompt changed
- **WHEN** the system prompt is edited and a new run is made
- **THEN** that run's prompt version differs from the previous run's

### Requirement: The evaluation API is admin-only
Reading runs SHALL require the admin: the admin token as a bearer token, or a valid admin session. Starting a run SHALL also require, for a session, that the request comes from this site, as `/seed` does. When no admin token is configured, the API is open in development. In production, starting a run SHALL be refused.

#### Scenario: Visitor
- **GIVEN** an admin token is configured
- **WHEN** a request without the token or a valid admin session asks for the run list
- **THEN** the response is 401

#### Scenario: Production without a token
- **GIVEN** the environment is production and no admin token is configured
- **WHEN** a run is requested
- **THEN** the response is 403, and no run starts

### Requirement: The API estimates and starts runs
`POST /admin/api/evaluations` SHALL take an optional selection (case IDs, tags, a case limit), an optional `top_k`, an optional flag to generate metric reasons, an optional note and a dry-run flag. A dry run SHALL answer 200 without starting. It returns the selected case IDs, the estimated requests per model and minutes, and each model's budget use for the day. A started run SHALL answer 202 with its ID.

#### Scenario: Dry run
- **WHEN** the admin posts a dry run for the whole dataset
- **THEN** the response is 200, with the selected case count, the estimated requests per model, the minutes and the day's budget use, and no run is created

#### Scenario: Run started
- **WHEN** the admin posts a valid selection and no run is active
- **THEN** the response is 202, with a run ID whose status is `running`

### Requirement: The API refuses runs that can't start
The API SHALL answer:
- 400 for an invalid selection;
- 409 when a run is active, the knowledge base lacks expected documents, or a daily budget would be exceeded;
- 503 when storage is missing or the evaluation library isn't installed on the server.

A refused request SHALL NOT create a run or make a model request.

#### Scenario: Over budget through the API
- **WHEN** the admin posts a run that would exceed the chat model's daily budget
- **THEN** the response is 409 with a message naming the model, and no run is created

#### Scenario: Invalid selection
- **WHEN** the admin posts a run for the tag `nope`
- **THEN** the response is 400, the input isn't echoed back, and no run is created

### Requirement: The API lists runs and returns run details
`GET /admin/api/evaluations` SHALL return:
- runs, newest first, 20 by default and at most 100, each with its status, configuration, thresholds, summary and progress;
- the active run's ID, if any;
- the dataset's name, version, case count and tags;
- whether this server can start runs;
- each budgeted model's requests used today and its budget.

`GET /admin/api/evaluations/{run_id}` SHALL return the run with every stored result, in dataset order, or 404.

#### Scenario: Run detail
- **WHEN** the admin requests a finished run's ID
- **THEN** the response holds the run's configuration, thresholds, summary and every case result, with its scores, reasons and passages

#### Scenario: Unknown run
- **WHEN** the admin requests a run ID that doesn't exist
- **THEN** the response is 404

### Requirement: The admin area has an "AI Evaluation" section
An "AI Evaluation" page SHALL be served to the signed-in admin at `/admin/evaluation`, styled with the shared theme. Without a valid session, it SHALL redirect to the sign-in page, as `/admin` does. The knowledge-base editor and the evaluation page SHALL link to each other.

#### Scenario: Signed-out visitor
- **GIVEN** an admin token is configured
- **WHEN** a visitor without an admin session opens `/admin/evaluation`
- **THEN** they are redirected to `/admin/login`

#### Scenario: Navigation
- **WHEN** the signed-in admin is on the knowledge-base editor
- **THEN** a link labeled "AI Evaluation" opens the evaluation page

### Requirement: The dashboard shows the latest results
The evaluation page SHALL show, for the latest run or a chosen run:
- the overall score;
- each enabled metric's score, with its threshold and whether its mean meets it;
- cases selected, passed, failed and not evaluated;
- the run's status and configuration.

#### Scenario: Latest run
- **WHEN** the admin opens the page after a completed run with the default metrics
- **THEN** it shows that run's overall score, the faithfulness and contextual recall means against their thresholds, and the case counts

### Requirement: The dashboard starts runs after an estimate
When the server can start runs, the page SHALL let the admin choose the `smoke` subset (the default), all cases or one tag, an optional case limit, an optional `top_k`, whether to generate reasons (off by default), and a note. Before starting, it SHALL show the estimated requests per model, each model's remaining budget for the day and the estimated minutes, and ask for confirmation.

#### Scenario: Confirm before spending quota
- **WHEN** the admin clicks "Run evaluation" for the default `smoke` subset
- **THEN** the page shows the estimated requests per model, the day's remaining budgets and the minutes, and starts the run only after the admin confirms

### Requirement: The dashboard shows a run's progress
While a run is active, the page SHALL show its progress, disable starting another run, and say the page should stay open.

#### Scenario: Run in progress
- **WHEN** a run is active
- **THEN** the page shows its progress, updates it while open, and the run button is disabled

### Requirement: The dashboard shows run history
The page SHALL list past runs, newest first, with:
- date, status and note;
- dataset version, chat model, judge model, prompt version and commit;
- the overall score, the enabled metrics' means and the pass count.

Selecting a run SHALL show its details.

#### Scenario: History
- **GIVEN** five runs exist
- **WHEN** the admin opens the page
- **THEN** all five are listed newest first with their scores, and clicking one shows its details

### Requirement: The dashboard compares a run with a baseline
For a chosen run, the page SHALL show differences from a baseline run: metric and overall score deltas, configuration values that differ, and cases whose pass or fail result changed. The default baseline is the previous finished run with the same dataset version; the admin can pick another. When the dataset versions or the metric sets differ, the page SHALL say the runs aren't like-for-like.

#### Scenario: Regression after a prompt change
- **GIVEN** the baseline run passed case `azure-work`, and the new run has a different prompt version
- **WHEN** the new run fails `azure-work`
- **THEN** the comparison shows the prompt version change, the score deltas, and `azure-work` as newly failing

### Requirement: The dashboard shows per-case debugging detail
For each case in a run, the page SHALL show:
- its pass, fail or not-evaluated state, and its metric scores against thresholds;
- the expected answer next to the generated answer;
- each metric's reason, when reasons were generated;
- the expected documents, and whether they were retrieved;
- every passage given to the model, with chunk ID, score and text, marking passages from expected documents.

The page SHALL be able to show only failed or not-evaluated cases.

#### Scenario: Investigating a hallucination
- **WHEN** the admin opens a case that failed faithfulness
- **THEN** the page shows the generated and expected answers side by side, the faithfulness score and reason, and the passages the model was given

### Requirement: The dashboard renders stored text as text
Questions, answers, passages, reasons and notes SHALL be displayed as plain text, never interpreted as HTML.

#### Scenario: Markup in an answer
- **WHEN** a generated answer contains `<img src=x onerror=alert(1)>`
- **THEN** the page shows those characters literally, and no script runs

### Requirement: The owner can run an evaluation from the command line
A command SHALL run an evaluation with the same selection options, pre-flight checks, storage and result rules as the dashboard, recorded as started from the CLI. It SHALL print the estimate and ask for confirmation unless told not to, then print the summary and run ID. It SHALL exit with status 0 when every case passed, 2 when any failed, and 1 when the run couldn't start or failed.

#### Scenario: Local run visible in the dashboard
- **WHEN** the owner runs the command locally against the configured database and it finishes
- **THEN** the run appears in the dashboard's history, marked as started from the CLI

#### Scenario: Refused run
- **WHEN** the command is run while another run is active
- **THEN** it exits with status 1 and makes no model request

### Requirement: Normal chat is unaffected
`/answer` SHALL return the same responses, with the same tracing and live answer checks, as before this change. No judge request SHALL be made while answering a visitor's question.

#### Scenario: Visitor question
- **WHEN** a visitor asks a question
- **THEN** the response has the same fields and values as before this change, and no judge request is made

### Requirement: Evaluation runs are traced through the existing Datadog integration
When tracing is on, each evaluated case SHALL be one trace whose root is an evaluation span tagged with the run and case IDs. The normal pipeline spans sit under it, with one LLM span per judge request. The enabled metric scores that apply are attached as numeric evaluations with a pass or fail assessment. Text in these spans SHALL follow the text-capture setting. When tracing is off, nothing is sent.

#### Scenario: Traced case
- **GIVEN** tracing is on
- **WHEN** a case is evaluated
- **THEN** Datadog has one trace for it, with the pipeline's spans and the judge's LLM spans under its root, and the root carries the metric scores as evaluations

#### Scenario: Text capture off
- **GIVEN** `OBSERVABILITY_CAPTURE_TEXT` is false
- **WHEN** a case is evaluated
- **THEN** no question, answer, passage or judge prompt text appears in its spans, and its scores are still recorded

### Requirement: Credentials stay in the environment and out of results
The judge SHALL use the model endpoint and key already configured for the application. Evaluation SHALL need no new secret. No API key, admin token or provider error message SHALL be stored in results, returned by the API, printed or logged; failures are recorded by error type and HTTP status only.

#### Scenario: Judge request rejected
- **WHEN** the judge's provider rejects a request with an error message
- **THEN** the case records the error type and status only, and the provider's message appears nowhere in storage, API responses or logs

### Requirement: The evaluation library sends nothing to third parties
The evaluation library's telemetry SHALL be off, it SHALL NOT load `.env` files of its own, and runs SHALL NOT upload anything to a hosted evaluation service. Model requests go only to the configured model endpoint. Every metric SHALL use the configured judge. No metric SHALL fall back to the library's default model, which would send the configured key to another provider.

#### Scenario: Run with default settings
- **WHEN** a run is made without any evaluation-library environment variables set
- **THEN** the library's telemetry is disabled, and no request goes to any host other than the model endpoint, the database and, when tracing is on, Datadog

#### Scenario: Metrics use the judge
- **WHEN** a run creates its metrics
- **THEN** every metric uses the configured judge, and none is created with the library's default model

### Requirement: Tests never contact a model, the database or Datadog
The automated tests for evaluation SHALL use test doubles for the judge, the chat and embedding models, the database and Datadog. They SHALL pass with no network access and no credentials.

#### Scenario: Offline test run
- **GIVEN** no network access and no credentials
- **WHEN** the test suite runs
- **THEN** every evaluation test passes, and no request is sent to Gemini, Supabase, Datadog or the evaluation library's servers

### Requirement: Evaluation is documented
The README SHALL explain:
- what each metric measures, which two are on by default, and why;
- how to set up storage and run an evaluation from the dashboard and the CLI;
- the settings, thresholds and their defaults;
- the cost in model requests, the daily budgets, and how to reduce cost;
- the free-tier limits, and keeping billing off;
- how to read the dashboard and compare runs;
- how to add a case.

#### Scenario: First run
- **WHEN** the owner follows the documentation on a deployed instance with a seeded knowledge base
- **THEN** they can create the tables, start a run from the dashboard or the CLI, and read its results, without adding a paid service or a new secret

### Requirement: The deployment guide covers free-plan setup
The deployment guide SHALL cover:
- the one-time SQL script;
- the free-plan constraints: one free Render web service, with no worker, scheduled job, disk or plan upgrade;
- setting the daily budgets from the AI Studio limits;
- what the dashboard does when the evaluation library isn't in the image.

#### Scenario: Deploying evaluation
- **WHEN** the owner follows the deployment guide
- **THEN** evaluation is set up with `render.yaml` unchanged and the service still on the free plan
