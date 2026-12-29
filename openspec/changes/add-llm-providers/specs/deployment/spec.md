# Spec Delta

## ADDED Requirements

### Requirement: Additional providers are optional
The Blueprint SHALL declare the OpenRouter key as an optional secret without a value. Without it, the service SHALL start and answer visitors with the Gemini models. No other new service, plan or secret SHALL be needed.

#### Scenario: Deploy without a key
- **WHEN** this change is deployed and no OpenRouter key is set
- **THEN** the service is healthy, visitors get answers from the configured chat model or its default fallback, and nothing is sent to OpenRouter

### Requirement: The visitor fallback needs no setup
With the Blueprint's Gemini settings, the default fallback SHALL be active after a deployment without any new setting. The deployment guide SHALL explain how to change the list and how to turn it off, that the default fallback shares its daily quota with the judge, and that listing an OpenRouter model sends visitors' questions to that model's host.

#### Scenario: First deployment
- **WHEN** this change is deployed and no setting is added
- **THEN** Gemini 3.5 Flash-Lite answers visitors whenever Gemini 3.5 Flash can't

#### Scenario: Turning it off
- **WHEN** the owner sets the fallback list to `off` in Render's Environment tab
- **THEN** visitors are served as before this change, and a later Blueprint sync doesn't overwrite the choice

### Requirement: Provider keys are kept secret
Provider keys SHALL be read from environment variables only. They SHALL NOT appear in the repository, API responses, pages, traces or logs.

#### Scenario: Looking at the lab
- **WHEN** the admin opens the lab with an OpenRouter key configured
- **THEN** the page and its data show that the models are available, but no part of the key

### Requirement: Setting up OpenRouter safely is documented
The deployment guide SHALL explain how to create a key that can't spend money, which account privacy setting the free models may need and what it allows, the daily and per-minute limits, and how to check a model before an experiment.

#### Scenario: Owner sets up OpenRouter
- **WHEN** the owner follows the guide
- **THEN** they have a key with a spending limit, know that free hosts may keep or train on what is sent, and can list the models and today's remaining requests
