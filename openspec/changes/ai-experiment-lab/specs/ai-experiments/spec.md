# Spec Delta

## Purpose

Lets the owner compare several configurations of the question-answering pipeline on the same cases, with everything else held constant, and see which one gives better answers and at what latency and cost. Experiments run in small batches that fit free daily quotas and can be continued on later days.

## ADDED Requirements

### Requirement: An experiment groups configurations to compare
An experiment SHALL have a number, a name, an optional hypothesis, a selection of evaluation cases, a set of metrics that includes faithfulness, and 2 to 5 configurations. Each configuration has a unique key, a label and a value for each experiment parameter. Exactly one configuration is the baseline; the others are candidates. Creating an experiment SHALL make no model request.

#### Scenario: Create Experiment 001
- **WHEN** the admin creates an experiment with configurations A, B and C and baseline A
- **THEN** it is stored as a draft with the next experiment number, and no model request is made

#### Scenario: One configuration only
- **WHEN** the admin creates an experiment with a single configuration
- **THEN** it is refused with a message saying that 2 to 5 configurations are needed

### Requirement: Cases come from the evaluation dataset
An experiment SHALL select its cases from the existing evaluation dataset by case ID, by tag, or as the whole dataset, with an optional limit. Unknown IDs or tags, and an empty selection, SHALL be refused.

#### Scenario: Smoke subset
- **WHEN** the admin creates an experiment for the tag `smoke`
- **THEN** its cases are the dataset's `smoke` cases, in dataset order

### Requirement: Configurations set registered parameters
The system SHALL publish the parameters an experiment can vary, each with its label, allowed range and production default. The first are the number of passages retrieved (`top_k`, 1 to 20, default 6) and the context limit, the most passages given to the model (1 to 20, default 4). A configuration with an unknown parameter, or a value out of range, SHALL be refused.

#### Scenario: Unknown parameter
- **WHEN** a configuration sets `chunk_size`, which is not a published parameter
- **THEN** the experiment is refused with a message naming the parameter

#### Scenario: Omitted parameter
- **WHEN** a configuration sets only `top_k` 3
- **THEN** its context limit is recorded as the production default, 4

### Requirement: Identical configurations are refused
Two configurations with the same value for every parameter SHALL be refused, because their scores could differ only by chance.

#### Scenario: Duplicate configuration
- **WHEN** configurations A and B both have `top_k` 4 and context limit 4
- **THEN** the experiment is refused with a message naming A and B

### Requirement: Configurations that can't differ in practice are flagged
When two configurations differ only in `top_k`, have the same context limit, and both retrieve at least that many passages, the system SHALL warn that the model may be given the same passages by both. The experiment can still be created.

#### Scenario: top_k above the context limit
- **WHEN** the admin enters configurations with `top_k` 4, 6 and 8, each with context limit 4
- **THEN** the form warns that they may give the model the same passages, and suggests changing the context limit too

### Requirement: Experiment 001 is offered as a template
The create form SHALL offer a "Retrieval optimization" template with configurations A, B and C, whose `top_k` and context limit are both 4, both 6 and both 8. A is the baseline. The template scores faithfulness, contextual recall, answer relevancy and contextual precision. Choosing a template only fills in the form, and every field stays editable.

#### Scenario: Start from the template
- **WHEN** the admin chooses the "Retrieval optimization" template
- **THEN** the form holds the three configurations and four metrics, and nothing is stored until the admin saves

### Requirement: Production answers are unaffected by experiments
Experiments SHALL NOT change the parameters used to answer visitors, or add, change or delete knowledge-base content. `/answer` SHALL keep giving the model at most 4 passages.

#### Scenario: Visitor asks during an experiment
- **GIVEN** a batch is running configuration C with context limit 8
- **WHEN** a visitor asks a question through `/answer` with `top_k` 6
- **THEN** the model is given at most 4 passages, as before

### Requirement: An experiment is editable until its first batch
While an experiment is a draft, its cases, metrics, configurations and baseline SHALL be editable, and it SHALL be deletable. After its first batch starts, only its name, hypothesis, conclusion and archived state can change, and it can't be deleted. A refused change SHALL leave the experiment as it was.

#### Scenario: Edit after the first batch
- **GIVEN** an experiment has one finished batch
- **WHEN** the admin tries to change configuration B's `top_k`
- **THEN** the change is refused with a message saying the experiment has already started

#### Scenario: Archive
- **WHEN** the admin archives a finished experiment
- **THEN** it leaves the default history view, and its runs and results are kept

### Requirement: Controlled variables are frozen by the first batch
The first batch SHALL record the experiment's controlled variables:
- chat, embedding and judge models;
- temperature and system prompt version;
- evaluation library version;
- dataset version of the experiment's cases;
- knowledge-base fingerprint;
- metrics and thresholds.

Every run of the experiment SHALL use the frozen metrics and thresholds.

#### Scenario: Threshold setting changed later
- **GIVEN** the experiment was frozen with a faithfulness threshold of 0.8
- **WHEN** the owner sets the evaluation default to 0.9 and continues the experiment
- **THEN** the new batch still uses 0.8

### Requirement: A changed controlled variable blocks further batches
Before a batch makes any model request, the system SHALL compare the current controlled variables with the frozen ones. If any differs, the batch SHALL be refused with a message naming each changed variable. Results already stored are kept and stay comparable.

#### Scenario: Knowledge base edited between batches
- **GIVEN** an experiment has one finished batch
- **WHEN** the owner edits a document, re-seeds, and continues the experiment
- **THEN** the batch is refused, the message names the knowledge base, and no model request is made

### Requirement: Uncontrolled changes are reported
The system SHALL show a warning on an experiment when its runs differ in code version, in where they ran (server or command line), or in the model the provider reports having served.

#### Scenario: Provider swaps the model
- **GIVEN** the first batch's answers were served by `gemini-3.6-flash`
- **WHEN** a later batch's answers are served by another model under the same configured name
- **THEN** the experiment shows a warning naming both served models

### Requirement: Each configuration's batches are evaluation runs
A batch SHALL store, for each configuration it covers, one ordinary evaluation run linked to the experiment, the configuration and the batch number. Cases SHALL be answered by the same pipeline as `/answer`, with only the configuration's parameters changed, and scored by the same evaluation as any other run.

#### Scenario: One batch of three configurations
- **WHEN** a batch covers 3 cases under configurations A, B and C
- **THEN** three evaluation runs of 3 cases each are stored, linked to the experiment and to A, B and C

### Requirement: A batch covers the same cases under every configuration
A batch SHALL choose the cases to evaluate and then run every configuration that still lacks a result for them, one configuration after another. Cases that only some configurations have completed SHALL come first; the rest follow in dataset order. The order of configurations SHALL rotate from batch to batch.

#### Scenario: Earlier batch stopped halfway
- **GIVEN** case `who-is-kai` has been evaluated under A but not under B or C
- **WHEN** the owner continues the experiment
- **THEN** the batch includes `who-is-kai` under B and C, before any case that no configuration has completed

### Requirement: A batch fits the day's request budgets
A batch SHALL include only as many cases as the remaining daily budgets of the chat and judge models allow, optionally capped by the owner. If not even one case fits, it SHALL be refused, naming the model, the requests used and the budget, and saying when the quota day resets.

#### Scenario: Ten chat requests left
- **GIVEN** the chat model has 10 requests left today and no case is partly done
- **WHEN** the owner continues a 3-configuration experiment
- **THEN** the batch covers 3 cases, using 9 chat requests

#### Scenario: Budget used up
- **GIVEN** the chat model has 2 requests left today and no case is partly done
- **WHEN** the owner continues a 3-configuration experiment
- **THEN** the batch is refused, and no model request is made

### Requirement: An experiment resumes where it stopped
A case SHALL be evaluated at most once per configuration. A case that was not evaluated, because of a budget, an unavailable model, a failed metric or an interruption, stays pending and is included in a later batch. An experiment with nothing pending is completed, and further batches SHALL be refused.

#### Scenario: Continue the next day
- **GIVEN** a 6-case, 3-configuration experiment completed 3 cases yesterday
- **WHEN** the owner continues it today
- **THEN** only the other 3 cases are evaluated, and the experiment becomes completed

#### Scenario: Interrupted batch
- **GIVEN** the server restarted during a batch after 5 of its 9 case evaluations were stored
- **WHEN** the owner continues the experiment
- **THEN** the 5 stored evaluations are reused, and only pending ones are run

### Requirement: Batches run one at a time in the background
A batch started from the page SHALL return at once and run in the background. At most one batch or evaluation run SHALL be active across the server and the command line. A batch SHALL stop after a run that stopped early, failed or was interrupted, leaving the rest pending.

#### Scenario: Evaluation already running
- **WHEN** the owner continues an experiment while an evaluation run is active
- **THEN** the batch is refused, and the active run continues

#### Scenario: Judge rate-limited
- **WHEN** configuration B's run stops early because the judge is rate-limited
- **THEN** configuration C's run is not started, and the unfinished cases stay pending

### Requirement: A batch is estimated before it starts
Before starting a batch, the system SHALL be able to report, without any model request, the cases and configurations it would cover, the estimated requests per model, each budget's use for the day, the estimated minutes, and how many cases would remain.

#### Scenario: Confirm before spending quota
- **WHEN** the admin clicks "Continue" on an experiment
- **THEN** the page shows the estimate, and starts the batch only after the admin confirms

### Requirement: Configurations are compared on common cases only
Every comparison figure SHALL be computed over the cases that every configuration has completed. The comparison SHALL state how many cases that is, out of how many selected.

#### Scenario: Unequal progress
- **GIVEN** A has completed 6 cases, and B and C have completed 5 of the same cases
- **WHEN** the comparison is shown
- **THEN** every configuration's means cover those 5 cases, and the page says 5 of 6 cases are compared

### Requirement: Metric changes are classified against the baseline
For each candidate and metric, the comparison SHALL show the mean, the difference from the baseline, and whether it improved (at least 0.05 higher), regressed (at least 0.05 lower) or shows no clear change. It SHALL also show the overall score and the expected-document hit rate.

#### Scenario: Small difference
- **WHEN** B's mean faithfulness is 0.92 and the baseline's is 0.90
- **THEN** the change is shown as +0.02, "no clear change"

#### Scenario: Regression
- **WHEN** C's mean contextual precision is 0.71 and the baseline's is 0.83
- **THEN** the change is shown as −0.12, "regressed"

### Requirement: Individual case changes are identified
For each candidate, each compared case SHALL be classified against the baseline:
- improved: some metric rose by at least 0.10 and none fell by that much;
- deteriorated: some metric fell by at least 0.10 and none rose by that much;
- mixed: both happened;
- unchanged: neither.

Cases that newly pass or newly fail SHALL be marked.

#### Scenario: Case deteriorated
- **WHEN** a case's contextual precision falls from 1.0 to 0.6 under C, and its other metrics are the same
- **THEN** the case is listed as deteriorated under C

### Requirement: Each candidate gets a rule-based verdict
Each candidate SHALL get one verdict, with its reasons:
- not enough data: fewer than 15 compared cases;
- no real difference: both gave the model the same passages in every compared case;
- better: a metric improved, none regressed, and no more cases newly fail than newly pass;
- worse: a metric regressed and none improved;
- no clear difference: no metric changed clearly;
- mixed: anything else.

The first that applies is used.

#### Scenario: Smoke experiment
- **WHEN** an experiment on the 6 `smoke` cases is completed
- **THEN** every candidate's verdict is "not enough data", and the metric differences are still shown

#### Scenario: Trade-off
- **GIVEN** 31 compared cases
- **WHEN** C's contextual recall improved and its contextual precision regressed
- **THEN** C's verdict is "mixed", naming both metrics

### Requirement: The leading configuration is identified without applying it
When at least one candidate is "better", the system SHALL name the one with the highest overall score as leading; on equal scores, the one whose answers use fewer tokens. Otherwise it SHALL say that nothing beats the baseline. The owner SHALL be able to record a conclusion. No configuration is applied to production.

#### Scenario: No candidate is better
- **WHEN** B shows no clear difference and C is mixed
- **THEN** the page says no candidate beats the baseline, and production settings are unchanged

### Requirement: The passages given to the model are compared
The comparison SHALL show, for each configuration, the average number of passages given to the model. For each candidate it SHALL show in how many compared cases those passages differed from the baseline's.

#### Scenario: Same passages everywhere
- **GIVEN** two configurations gave the model the same passages in all 20 compared cases
- **WHEN** the comparison is shown
- **THEN** the candidate's verdict is "no real difference", and it says any score difference is chance

### Requirement: Latency and token use are compared
For each configuration, the comparison SHALL show the mean and median response latency, and the mean input and output tokens per answer, with differences from the baseline. Judging time and tokens SHALL be shown separately from answering. Counts the provider didn't report SHALL be shown as not reported, never as zero.

#### Scenario: Larger context
- **GIVEN** A's answers average 1,100 input tokens and C's average 2,000
- **WHEN** the comparison is shown
- **THEN** C's input tokens are shown as 2,000, 900 more than the baseline

### Requirement: Cost is estimated from list prices
The comparison SHALL estimate the cost of answering, per 1,000 answers for each configuration, and the total cost of judging. It uses recorded tokens and configurable list prices, applied equally to every configuration. The page SHALL say these are estimates at list prices, and that the free tier charges nothing. A model without a price SHALL be named, with no cost shown for it.

#### Scenario: Missing price
- **GIVEN** no price is configured for the chat model
- **WHEN** the comparison is shown
- **THEN** answer cost reads "no price set" and names the model, and token counts are still shown

### Requirement: Experiments keep their provenance
Each experiment SHALL show, for every run, its configuration, batch number, status, system prompt version, dataset version, Git commit, configured and served models, start time, duration and requests per model.

#### Scenario: Trace a result
- **WHEN** the admin opens a completed experiment
- **THEN** each of its runs is listed with its configuration, prompt version, dataset version and commit

### Requirement: The experiment API is admin-only
Reading experiments SHALL require the admin, as reading evaluation runs does. Creating, changing or deleting an experiment, and starting a batch, SHALL require the same access as starting an evaluation run. In production without an admin token, all changes SHALL be refused with 403.

#### Scenario: Visitor
- **GIVEN** an admin token is configured
- **WHEN** a request without the token or a valid admin session asks for the experiment list
- **THEN** the response is 401

### Requirement: The experiment API reports refusals clearly
The API SHALL answer 400 for an invalid definition, 404 for an unknown experiment or case, 409 when the experiment's state, a changed controlled variable, an active run or a budget prevents the request, and 503 when experiment storage or the evaluation library is missing. A refused request SHALL change nothing and make no model request.

#### Scenario: Batch on a completed experiment
- **WHEN** the admin starts a batch on an experiment with nothing pending
- **THEN** the response is 409, and no run is created

### Requirement: Experiment storage is optional and private
Experiment data SHALL be stored apart from the knowledge base, and SHALL NOT be readable or writable with the public (anon) key. Until the experiment storage has been set up, the lab SHALL say which script to run, and chat, `/answer`, seeding and AI Evaluation SHALL work as before.

#### Scenario: Script not run yet
- **GIVEN** the new version is deployed and the experiment script has not been run
- **WHEN** the admin starts an ordinary evaluation run
- **THEN** it runs and is stored as before, and the lab page says to run the experiment script

### Requirement: The admin area has an "AI Experiment Lab" section
An "AI Experiment Lab" page SHALL be served to the signed-in admin at `/admin/experiments`, in the shared green theme, and SHALL redirect to the sign-in page without a valid session. The knowledge-base editor, the evaluation page and the lab SHALL link to one another. Text from the server SHALL be displayed as text, never as markup.

#### Scenario: Signed-out visitor
- **GIVEN** an admin token is configured
- **WHEN** a visitor without an admin session opens `/admin/experiments`
- **THEN** they are redirected to `/admin/login`

### Requirement: The lab shows history and a selected experiment
The page SHALL list experiments, newest first, with number, name, status, configurations and conclusion. For the selected experiment it SHALL show progress per configuration, controlled variables, warnings, the comparison, performance and cost, and the runs. Improvement and regression SHALL never be shown by color alone.

#### Scenario: Open an experiment
- **WHEN** the admin selects an experiment in the history
- **THEN** the page shows its progress, metric comparison, performance and cost, cases and runs

#### Scenario: Batch in progress
- **WHEN** a batch is running
- **THEN** the page shows its progress, updates as results arrive, disables starting another, and says to keep the page open

### Requirement: The lab shows each case across configurations
The page SHALL list the compared cases with their classification, filterable by classification and candidate. Opening a case SHALL show the question, the expected answer, and side by side for each configuration: the answer, scores, passages given, latency and tokens.

#### Scenario: Inspect a deteriorated case
- **WHEN** the admin filters by "deteriorated" for C and opens a case
- **THEN** the answers, scores and passages of A, B and C for that case are shown side by side

### Requirement: Experiments can be run from the command line
A command SHALL list experiments, show an experiment's comparison, and run its next batch after showing the estimate and asking for confirmation, which an option skips. It SHALL exit with 0 when every case of the batch was evaluated, 2 when some were not, and 1 when the batch couldn't start, failed or was interrupted.

#### Scenario: Server can't run evaluations
- **GIVEN** the server doesn't include the evaluation library
- **WHEN** the owner runs the next batch from the command line
- **THEN** its results appear on the lab page, which shows the command instead of the "Continue" button

### Requirement: Experiments run only on free plans
Experiments SHALL need no paid plan and no new hosted service, worker, scheduled job or queue. They SHALL use the same daily request budgets and pacing as evaluation runs.

#### Scenario: Shared budget
- **GIVEN** an evaluation run used 6 of the chat model's 10 daily requests
- **WHEN** the owner continues a 3-configuration experiment on the same day
- **THEN** the batch covers 1 case, using 3 of the remaining 4 requests
