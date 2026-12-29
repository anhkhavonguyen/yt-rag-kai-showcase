# Spec Delta

## ADDED Requirements

### Requirement: An experiment can compare models
The published parameters SHALL include the chat model, with the models of the model list as named choices. A configuration that doesn't set it SHALL use the configured chat model. A model that isn't in the list, or isn't available, SHALL be refused.

#### Scenario: Three models
- **WHEN** the admin creates an experiment whose configurations differ only in the model
- **THEN** it is accepted, and each configuration's cases are answered by its own model

#### Scenario: Model without credits
- **WHEN** a configuration chooses Llama 4 Scout while paid models aren't allowed
- **THEN** the experiment is refused with a message naming the configuration and saying that the model needs credits

#### Scenario: Experiment from before this change
- **GIVEN** a stored experiment whose configurations have no model
- **WHEN** its next batch runs
- **THEN** every configuration is answered by the configured chat model, and the batch isn't refused because of this change

### Requirement: Named choices are picked from a list
On the lab's page, a parameter with named choices SHALL be edited by picking from a list that works with the keyboard, and shown by its label wherever configurations are displayed. A choice that can't be used SHALL be shown as disabled, with the reason.

#### Scenario: Choosing a model
- **GIVEN** no OpenRouter key is configured
- **WHEN** the admin edits a configuration
- **THEN** the list offers the configured chat model and Gemini 3.5 Flash-Lite, and shows the OpenRouter models as needing a key

### Requirement: The model comparison is offered as a template
The lab SHALL offer a template that compares the configured chat model, as the baseline, with each other available free model of the list, all with the production retrieval settings and on all four metrics.

#### Scenario: Choosing the template
- **GIVEN** an OpenRouter key is configured
- **WHEN** the admin picks the template
- **THEN** the form has one configuration each for Gemini 3.5 Flash, Gemini 3.5 Flash-Lite, Gemma 4 31B and Nemotron 3.5 Super VL, and nothing starts

#### Scenario: Without an OpenRouter key
- **GIVEN** the Gemini endpoint and no OpenRouter key
- **WHEN** the admin picks the template
- **THEN** the form compares Gemini 3.5 Flash with Gemini 3.5 Flash-Lite, the default fallback for visitors

#### Scenario: Too few models
- **GIVEN** only the configured chat model is available
- **WHEN** the admin looks at the templates
- **THEN** the template says that it needs a second available model

### Requirement: The models are controlled variables
For an experiment that compares models, the first batch SHALL also freeze each configuration's provider, model ID, host and request settings. A change in any of them SHALL refuse further batches. Other experiments SHALL NOT be affected.

#### Scenario: Model entry changed
- **GIVEN** an experiment with Gemma has one finished batch
- **WHEN** the owner changes the model ID or temperature of that entry and continues the experiment
- **THEN** the batch is refused with a message naming the configuration, the old value and the new one

#### Scenario: Retrieval experiment already running
- **GIVEN** an experiment that only varies top_k was started before this change
- **WHEN** the owner adds an OpenRouter key and continues it
- **THEN** the batch isn't refused

### Requirement: Models are checked before a batch
Before any model request, a batch SHALL check that every model it still needs exists at its provider and, when it is meant to be free, still is. Otherwise the batch SHALL be refused with a message naming the model.

#### Scenario: Free model withdrawn
- **GIVEN** OpenRouter no longer lists the free Nemotron model
- **WHEN** the owner continues an experiment that uses it
- **THEN** the batch is refused with a message naming the model, and no chat, judge or embedding request is made

### Requirement: Batches respect every quota they use
A batch SHALL be planned with the requests that each configuration makes on its own quota, and SHALL take only as many cases as the scarcest quota allows. The plan SHALL show each quota with its use, its limit and when it resets.

#### Scenario: Two quotas
- **GIVEN** 10 Gemini Flash requests and 45 free OpenRouter requests are left
- **WHEN** the owner plans a batch with one Flash and two OpenRouter configurations
- **THEN** the batch covers at most 10 cases, with 10 Flash and 20 OpenRouter requests

#### Scenario: Compared model is also the judge
- **WHEN** the owner plans a batch in which Gemini 3.5 Flash-Lite answers one configuration and judges all of them
- **THEN** the plan adds its answers and its judge requests on one quota

#### Scenario: OpenRouter quota used up
- **GIVEN** no free OpenRouter request is left today
- **WHEN** the owner continues an experiment that needs one
- **THEN** the batch is refused with a message naming the quota and the time of the next midnight UTC

### Requirement: Nothing runs without the owner
Creating an experiment, choosing a template or adding a key SHALL NOT start a model request. Each batch SHALL be started by the owner, who sees its requests per quota first.

#### Scenario: New experiment
- **WHEN** the admin creates an experiment with three models
- **THEN** it stays a draft without results until a batch is started

### Requirement: A batch can include reasons for scores
The owner SHALL be able to start a batch with the judge's reasons, which adds one judge request per metric and case. This SHALL be off by default and included in the plan. It SHALL NOT change which results are compared.

#### Scenario: Batch with reasons
- **WHEN** the owner starts a batch of 5 answerable cases and 3 configurations with reasons, on all four metrics
- **THEN** the plan shows 165 judge requests instead of 105, and each score is stored with its reason

### Requirement: Failed cases say why
For each configuration, the experiment SHALL list the cases that failed or weren't evaluated. Each SHALL show the metrics below their threshold with the judge's reason if there is one, or the kind of failure that left it without an answer.

#### Scenario: Low score
- **WHEN** a case scored 0.6 for faithfulness with a threshold of 0.8, in a batch with reasons
- **THEN** it is listed with the metric, both values and the judge's reason

#### Scenario: Model unavailable
- **WHEN** a model was unavailable for a case
- **THEN** the case is listed as not evaluated because the model was unavailable, and stays pending for the next batch

### Requirement: Costs compare list prices
Estimated costs SHALL use the list price of the model, and for a free OpenRouter model the price of its paid version. The page SHALL say that nothing was charged for free requests.

#### Scenario: Free model
- **WHEN** a configuration was answered by the free Gemma 4 31B
- **THEN** its cost per 1,000 answers is estimated from the price of the paid Gemma 4 31B, marked as an estimate

### Requirement: Each configuration shows what produced its results
For each configuration and run, the lab SHALL show the provider, model ID, model reported by the provider, retrieval settings, prompt version, dataset version, tokens and latency. It SHALL warn when one configuration was served by more than one model.

#### Scenario: Provider changes the model behind an ID
- **WHEN** two runs of one configuration report different served models
- **THEN** a warning names both

#### Scenario: Different configurations, different models
- **WHEN** each configuration was served by its own model throughout
- **THEN** there is no such warning
