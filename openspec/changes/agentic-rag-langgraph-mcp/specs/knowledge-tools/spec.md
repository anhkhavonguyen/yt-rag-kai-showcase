# Spec Delta

## Purpose

Gives agents one standard, read-only way to look things up in the MeetKai knowledge base: search it, see which documents it holds, and read a document's passages. Agents use these tools instead of touching the database.

## ADDED Requirements

### Requirement: The server offers three read-only tools
The MeetKai MCP server SHALL offer exactly three tools: `search_knowledge_base`, `get_document_metadata` and `get_document_chunks`. Each SHALL be described for a model to choose from, with a schema for its input and output, and marked as read-only.

#### Scenario: Listing tools
- **WHEN** an MCP client lists the server's tools
- **THEN** it receives these three tools, each with an input schema, an output schema and a read-only marker, and no others

### Requirement: Search returns cited passages
`search_knowledge_base` SHALL take a query of 1 to 500 characters and an optional number of results from 1 to 20 (default 6). It SHALL return the closest passages, best first, each with its chunk ID, document ID, document title, source, text and similarity score.

#### Scenario: Matching passages
- **WHEN** a client searches for "What can Kai do?" with 6 results
- **THEN** it receives at most 6 passages, best first, and each chunk ID can be used as a citation

#### Scenario: Same ranking as the current pipeline
- **GIVEN** the knowledge base is unchanged
- **WHEN** the same question is searched through the tool and through `/answer` with the same number of results
- **THEN** both find the same chunk IDs in the same order

### Requirement: Scores are never invented
Similarity scores SHALL come from the vector search. When the vector search returns nothing, the tool SHALL return an empty list, never arbitrary passages with placeholder scores.

#### Scenario: Search finds nothing
- **WHEN** the vector search returns no rows
- **THEN** the result is an empty list, and it isn't marked as an error

### Requirement: Document metadata is available
`get_document_metadata` SHALL take an optional document ID. With one, it SHALL return that document's ID, title, source, number of passages and the time it was first stored. Without one, it SHALL return the same for at most 50 documents.

#### Scenario: One document
- **WHEN** a client asks for `kai_expertise_v1`
- **THEN** it receives the title "Core expertise", its source and its number of passages

#### Scenario: Every document
- **GIVEN** the knowledge base holds the 10 default documents
- **WHEN** a client asks without a document ID
- **THEN** it receives 10 entries and no passage text

### Requirement: A document's passages can be read in order
`get_document_chunks` SHALL take a document ID, an optional first passage number (default 1) and an optional count from 1 to 5 (default 5). It SHALL return those passages in document order, each with its chunk ID and text, and the document's total number of passages.

#### Scenario: Long document
- **GIVEN** a document has 12 passages
- **WHEN** a client asks for it starting at passage 9
- **THEN** it receives passages 9 to 12 in order, and a total of 12

#### Scenario: Similar document IDs
- **GIVEN** documents `kai_ai_v1` and `kaiXaiXv1` both exist
- **WHEN** a client asks for `kai_ai_v1`
- **THEN** it receives only passages of `kai_ai_v1`

### Requirement: Unknown documents are reported plainly
When a requested document doesn't exist, both document tools SHALL answer with an error saying that no document has that ID.

#### Scenario: Unknown document
- **WHEN** a client asks for `kai_hobbies_v1`, which isn't in the knowledge base
- **THEN** it receives an error that no such document exists

### Requirement: Tool input is validated before any work
Each call SHALL be checked before any embedding or database request. A missing, badly typed or out-of-range value, an unknown argument, or a document ID with characters other than letters, digits, `_`, `-` and `.` SHALL be refused. The error SHALL name the argument and SHALL NOT repeat its value.

#### Scenario: Out-of-range value
- **WHEN** a client searches with 500 results
- **THEN** the call is refused with an error naming the argument, and no embedding or database request is made

#### Scenario: Unknown argument
- **WHEN** a client sends a valid query together with `"table": "eval_runs"`
- **THEN** the call is refused with an error, and nothing is searched

### Requirement: Results have a limited size
A tool result SHALL contain at most 20 passages and 50,000 characters of passage text. Beyond that, whole passages SHALL be left out from the end, and the result SHALL say that it is incomplete. A passage SHALL never be cut.

#### Scenario: Long passages
- **WHEN** a search finds 20 passages of 4,000 characters each
- **THEN** the client receives the best 12, each complete, and a note that the result is incomplete

### Requirement: Tool calls have a time limit
A tool call that takes longer than 15 seconds SHALL end with the general error, and the server SHALL stay usable.

#### Scenario: Slow database
- **WHEN** the database doesn't answer a search for 15 seconds
- **THEN** the client receives an error that the knowledge base is unavailable, and its next call is handled normally

### Requirement: Tools can't change data
The tools SHALL read the knowledge base with a database credential that the database itself limits to reading it. The credential that can write SHALL NOT be used by any tool.

#### Scenario: Write attempted with the tools' credential
- **WHEN** an insert, update or delete on the knowledge base is attempted with the credential the tools use
- **THEN** the database changes no row

#### Scenario: Other tables
- **WHEN** evaluation or experiment tables are read with the credential the tools use
- **THEN** no row is returned

### Requirement: Failures differ from empty results and reveal nothing
When a tool can't do its work, it SHALL return an error with a fixed, general message. It SHALL NOT include provider or database error text, addresses, keys or stack traces, and it SHALL NOT return an empty result instead.

#### Scenario: Database unreachable
- **WHEN** the database can't be reached during a search
- **THEN** the client receives an error that the knowledge base is unavailable, not an empty list, and the server log records the error type

### Requirement: The server isn't reachable over the network
The server SHALL be available inside the application and, on the owner's machine, to a local MCP client that starts it as a process. The deployed service SHALL NOT expose it at any URL.

#### Scenario: Deployed service
- **WHEN** a client sends an MCP request to any path of the deployed service
- **THEN** no MCP server answers

#### Scenario: Local MCP client
- **WHEN** the owner configures a desktop MCP client to start the server command
- **THEN** the client lists the three tools and can call them
