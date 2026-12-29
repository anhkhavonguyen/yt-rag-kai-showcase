# Spec Delta

## ADDED Requirements

### Requirement: The configured chat model is the default
The chat model named by the settings SHALL be asked first for every request that doesn't choose another model. Only an experiment's configuration, the admin's agent requests and the owner's commands SHALL be able to choose one. When the configured model fails for a visitor's question, a fallback model from the owner's list MAY answer instead; nowhere else SHALL a model be replaced.

#### Scenario: Request without a choice
- **GIVEN** `OPENAI_CHAT_MODEL=gemini-3.5-flash`
- **WHEN** a visitor's question or an ordinary evaluation run is answered
- **THEN** the first chat request names `gemini-3.5-flash`

#### Scenario: Configuration with another model
- **WHEN** an experiment's configuration chooses another model from the list
- **THEN** only the answers of that configuration use it, while embeddings and the judge keep their configured models

### Requirement: Embeddings stay on the configured provider
Text embeddings SHALL come from the configured embedding model, whichever chat model answers.

#### Scenario: OpenRouter model answers
- **WHEN** a question is answered with an OpenRouter model
- **THEN** it is embedded by the same model as the stored passages, and OpenRouter receives no embedding request
