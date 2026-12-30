# Spec Delta

## Purpose

Answers a question about Kai with three cooperating agents: one gathers evidence, one writes the answer, and one reviews it and can ask for a single correction. It exists to find out whether checked answers are better than the single-agent ones, within free daily quotas.

## ADDED Requirements

### Requirement: Three agents answer a question
A multi-agent answer SHALL be produced by a Researcher that gathers evidence, then an Answerer that writes the answer from that evidence, then a Reviewer that approves it or sends it back.

#### Scenario: Approved at once
- **WHEN** a question is asked and the Reviewer approves the first draft
- **THEN** that draft is the answer, its review status is `approved`, and it reports no retry

### Requirement: Evidence comes only through the knowledge tools
The Researcher SHALL retrieve evidence only by calling the MeetKai MCP server's tools through an MCP client.

#### Scenario: Evidence gathering
- **WHEN** a question is answered
- **THEN** every passage given to the Answerer was returned by one of the server's tools

### Requirement: Evidence starts from the single-agent passages
The Researcher SHALL first search with the visitor's exact question and keep the same passages that the single-agent pipeline would give its model with the same settings. It SHALL then decide whether to look for more, with at most 3 further tool calls.

#### Scenario: Nothing more needed
- **WHEN** the Researcher asks for no further tool call
- **THEN** the Answerer gets exactly the passages that the single-agent pipeline would use

#### Scenario: More evidence found
- **GIVEN** the first search kept 4 passages
- **WHEN** a further call returns one of those passages and 2 new ones
- **THEN** the Answerer gets 6 passages: the first 4 in their order, then the 2 new ones

### Requirement: Findings are structured and traceable
The Researcher SHALL hand over its findings as a list of passages, each with its chunk ID, document ID, document title, source, full text, score and the tool that found it. It SHALL NOT replace passages with a summary.

#### Scenario: Findings of two tools
- **WHEN** the first search and a later document lookup each found passages
- **THEN** every passage in the findings names its chunk, its document and the tool that found it

### Requirement: Work isn't repeated needlessly
A tool call with the same arguments as an earlier one for the same question SHALL NOT be made again. A rewrite SHALL reuse the evidence without any retrieval.

#### Scenario: Same search asked again
- **WHEN** the Researcher's model asks for the search that was already made
- **THEN** no tool call is made for it, and the evidence stays as it is

#### Scenario: Rewrite
- **WHEN** the verdict is `rewrite`
- **THEN** the second draft uses the same evidence, and no tool is called

### Requirement: The amount of evidence is limited
The Answerer SHALL be given at most 8 different passages, or as many as the configured context limit when that is higher.

#### Scenario: Too many passages found
- **WHEN** the tools return 14 different passages with a context limit of 4
- **THEN** the Answerer is given the first 8

### Requirement: The answering model can be chosen
The Answerer SHALL use the configured chat model unless another model of the model list is chosen. The Researcher and the Reviewer SHALL use the agents' model, whichever model answers. An unavailable model SHALL be refused before any request.

#### Scenario: Gemma writes the answer
- **WHEN** a question is answered with the free Gemma 4 31B
- **THEN** both drafts, if there are two, are written by Gemma, and the review is made by the agents' model

#### Scenario: Agents' model without tools
- **GIVEN** the agents' model is set to one that doesn't support tools
- **WHEN** a multi-agent question is asked
- **THEN** it is refused with a message naming the setting, and no model request is made

### Requirement: Citations and sources work as in `/answer`
A multi-agent answer SHALL follow the same assistant rules as `/answer`. It SHALL cite passages by chunk ID, list only citations whose passage the Answerer was given, and return the title and text of each cited passage in the same form.

#### Scenario: Cited passage
- **WHEN** the answer cites `kai_expertise_v1#1`, which was in the evidence
- **THEN** the response lists that citation, with the document's title and the passage text

#### Scenario: Citation added by further research
- **WHEN** the answer cites a passage that only a further tool call found
- **THEN** the response lists it like any other citation

### Requirement: The Reviewer gives one of three verdicts
The Reviewer SHALL judge a draft against the question and the evidence, and give one verdict: `approve`; `rewrite`, when the evidence is enough but the draft isn't faithful to it or doesn't answer the question; or `research`, when evidence is missing. A verdict other than `approve` SHALL come with its reasons.

#### Scenario: Unsupported claim
- **WHEN** the draft states something that no passage supports
- **THEN** the verdict isn't `approve`, and the reasons name the claim

#### Scenario: Correct refusal
- **WHEN** the evidence doesn't answer the question, and the draft says that Kai's profile doesn't cover it
- **THEN** the draft can be approved

### Requirement: Rule violations are caught without a model
A draft that cites a passage it wasn't given, or that uses Markdown, SHALL get the verdict `rewrite` from the existing answer checks, without a request to the Reviewer's model.

#### Scenario: Made-up citation
- **WHEN** the draft cites `[kai_hobbies_v1#1]`, which wasn't in the evidence
- **THEN** it is sent back for a rewrite, and no review request is made for that draft

### Requirement: A failed review leads to at most one retry
After a first draft that wasn't approved, the flow SHALL go back once: to the Answerer for `rewrite`, or to the Researcher for `research`. The reasons SHALL be passed along. The second draft SHALL be reviewed and SHALL be final, whatever its verdict.

#### Scenario: Rewrite
- **WHEN** the first verdict is `rewrite` and the second is `approve`
- **THEN** the Answerer ran twice and the Researcher once, and the second draft is returned as `approved`

#### Scenario: More research
- **WHEN** the first verdict is `research`
- **THEN** the Researcher runs again knowing the reasons, earlier evidence is kept, and the Answerer writes a new draft

#### Scenario: Rejected twice
- **WHEN** both drafts are rejected
- **THEN** the second draft is returned with the review status `rejected` and its reasons, and there is no third draft

### Requirement: Work per question is capped
One question SHALL make at most 2 requests to the answering model, 4 to the agents' model and 7 tool calls. Only the answering model's requests MAY be retried after a temporary failure, at most once each, as its entry in the model list allows.

#### Scenario: Longest path
- **WHEN** the first verdict is `research` and the Researcher asks for as many tool calls as it can each time
- **THEN** the question makes 2 answering model requests, 4 agent model requests and 7 tool calls

#### Scenario: Model asks for too many calls
- **WHEN** the Researcher's model asks for 6 further tool calls at once
- **THEN** only the first 3 are made

### Requirement: A retry isn't started late
A retry SHALL NOT start once 45 seconds have passed since the question arrived. The first draft SHALL then be returned with the review status `rejected`.

#### Scenario: Slow provider
- **WHEN** the first review ends with `rewrite` after 50 seconds
- **THEN** the first draft is returned as `rejected`, and no further model request is made

### Requirement: A failing step doesn't lose the answer
When a step fails, the flow SHALL continue with what it already has. The response SHALL say what happened through its answer mode and review status, and SHALL contain no provider error text.

#### Scenario: Researcher's model unavailable
- **WHEN** the request for further research fails
- **THEN** the Answerer uses the passages of the first search

#### Scenario: Further tool call fails
- **WHEN** a further tool call fails or reaches its time limit
- **THEN** the Answerer uses the evidence found so far

#### Scenario: Reviewer unavailable
- **WHEN** the review request fails or returns an unusable reply
- **THEN** the draft is returned with the review status `unreviewed`

#### Scenario: Answerer unavailable for the first draft
- **WHEN** the answering model can't produce the first draft
- **THEN** the response has answer mode `extractive` with the passages found, as in `/answer`, and no review is made

#### Scenario: Answerer unavailable for the second draft
- **WHEN** the answering model can't produce the second draft
- **THEN** the first draft is returned as `rejected`

#### Scenario: Knowledge base unavailable
- **WHEN** the first search fails
- **THEN** the response has answer mode `error` and no model request is made

### Requirement: The response shows how the answer was made
Besides the fields of `/answer`, the response SHALL report the review status (`approved`, `rejected` or `unreviewed`; none when nothing was drafted) and its reasons, whether there was a retry, the steps in order, and the requests made per model. Each step SHALL name its agent and its duration. A Researcher step SHALL also list its tool calls by name, what they asked for and the number of results, and a Reviewer step its verdict and reasons.

#### Scenario: Answer with one retry
- **WHEN** an answer needed a rewrite
- **THEN** the steps read researcher, answerer, reviewer, answerer, reviewer, each with its duration, and the requests per model add up to those made
- **AND** the first reviewer step has the verdict `rewrite` and its reasons, also when the second draft was approved

### Requirement: Only the admin can ask for multi-agent answers
`POST /admin/api/agents/answer` SHALL accept a question of 1 to 500 characters, and optionally a model, from the admin, with the same access rules as starting an evaluation. In production without an admin token it SHALL be refused with 403. An invalid body SHALL be refused with 400, without repeating it.

#### Scenario: Visitor
- **GIVEN** an admin token is configured
- **WHEN** a request arrives without the token or a signed-in session
- **THEN** it is refused with 401, and no model request is made

#### Scenario: Signed-in admin
- **WHEN** the signed-in admin sends a question from the site
- **THEN** the multi-agent answer is returned

### Requirement: The admin can ask the agents on a page
`/admin/agents` SHALL let the signed-in admin ask one question with the multi-agent pipeline, optionally with another available model. It SHALL be linked from the other admin pages, and send anyone who isn't signed in to the sign-in page. Before a question is sent, the page SHALL show the most requests it can make per model. Opening the page SHALL make no model request.

#### Scenario: Question with a retry
- **WHEN** the admin asks a question and the Reviewer sends the first draft back
- **THEN** the page lists the five steps in order with their durations, the tool calls, and the reasons for the retry
- **AND** it shows the answer with its sources, the review status and the requests made per model

#### Scenario: Waiting
- **WHEN** a question is being answered
- **THEN** the page says so, and a second question can't be sent from it

#### Scenario: No answer
- **WHEN** the question is refused, or no answer could be generated
- **THEN** the page says why in plain words, and keeps the question so that it can be sent again

#### Scenario: Text from a model or a document
- **WHEN** an answer, a reason or a passage contains HTML
- **THEN** the page shows it as text and never runs it

#### Scenario: Not signed in
- **GIVEN** an admin token is configured
- **WHEN** a visitor opens `/admin/agents`
- **THEN** they are sent to the sign-in page

### Requirement: The endpoint answers one question at a time
While the endpoint is answering a multi-agent question, a further one SHALL be refused with 409.

#### Scenario: Second question
- **GIVEN** a multi-agent question is being answered
- **WHEN** the admin sends another
- **THEN** it is refused with 409, and the first one finishes normally

### Requirement: Visitors keep the single-agent chat
`/answer` and the chat page SHALL always use the single-agent pipeline. Their responses, prompts and number of model requests SHALL stay as before this change.

#### Scenario: Visitor question
- **WHEN** a visitor asks a question on the chat page
- **THEN** the configured chat model is asked, and a fallback model only if it fails; no agent runs, and the response has the same fields as before

### Requirement: Nothing is remembered between questions
Each multi-agent question SHALL start empty. No question, evidence, draft or review SHALL be stored for later questions or sent to a tracing service other than the configured Datadog account.

#### Scenario: Two questions in a row
- **WHEN** the admin asks "Who is Kai?" and then "What about certifications?"
- **THEN** the second answer is made without any text of the first

### Requirement: The owner can ask from the command line
A command SHALL answer one question with the multi-agent pipeline on the owner's machine, and print the answer, its sources, the review and the steps. It SHALL first show the most requests the question can make per model, and wait for confirmation unless told not to.

#### Scenario: One question
- **WHEN** the owner runs the command with a question and confirms
- **THEN** the answer, sources, review status, steps and requests per model are printed

### Requirement: Tests never contact a model, the database or Datadog
Automated tests of the agents and tools SHALL run without network access or credentials.

#### Scenario: Continuous integration
- **WHEN** the tests run in CI, where no key is configured
- **THEN** they pass, and any attempt to reach a real service fails the test
