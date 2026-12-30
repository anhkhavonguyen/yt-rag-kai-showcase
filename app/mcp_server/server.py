"""
The MCP server with its three tools.

    server = create_server()
    async with mcp.Client(server) as client:          # in the same process
        await client.call_tool("search_knowledge_base", {"query": "What can Kai do?"})

Every call is checked before any work: the SDK alone would ignore an unknown
argument and convert a wrong type. A tool that can't do its work answers with a
fixed message; what went wrong goes to the log, by type only.
"""

import asyncio
import inspect
import logging
from typing import Annotated, Any, Dict, List, Optional, Tuple

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from ..core import observability
from ..services.answer_checks import document_id as document_of
from ..services.embedding import embedding_service
from .reader import DocumentNotFound, KnowledgeReader, title_of

logger = logging.getLogger(__name__)

MAX_RESULT_CHARS = 50_000  # of passage text in one result
MAX_DOCUMENTS = 50
TIME_LIMIT_S = 15.0

UNAVAILABLE = "The knowledge base is unavailable"
NO_SUCH_DOCUMENT = "No document has this ID"

_READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)

# --- Input. Each limit is in the schema a model sees, and enforced before the call. --------------

Query = Annotated[str, Field(min_length=1, max_length=500, description="What to look for, in plain words")]
ResultCount = Annotated[int, Field(ge=1, le=20, description="The most passages to return")]
DocumentId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,200}$",
                                  description="A document's ID, as the other tools return it")]
FirstPassage = Annotated[int, Field(ge=1, le=100_000, description="The number of the first passage to read")]
PassageCount = Annotated[int, Field(ge=1, le=5, description="How many passages to read")]


# --- Output ---------------------------------------------------------------------------------------


class FoundPassage(BaseModel):
    chunk_id: str = Field(description="Cite the passage with this ID")
    document_id: str
    title: str
    source: str
    text: str
    score: float = Field(description="Similarity to the query; higher is closer")


class SearchResult(BaseModel):
    passages: List[FoundPassage]
    incomplete: bool = Field(description="True when passages were left out because the result was too large")


class Document(BaseModel):
    document_id: str
    title: str
    source: str
    passages: int = Field(description="How many passages the document has")
    first_stored: Optional[str]


class DocumentList(BaseModel):
    documents: List[Document]
    incomplete: bool = Field(description=f"True when there are more than {MAX_DOCUMENTS} documents")


class Passage(BaseModel):
    chunk_id: str = Field(description="Cite the passage with this ID")
    text: str


class DocumentPassages(BaseModel):
    document_id: str
    title: str
    source: str
    total: int = Field(description="How many passages the whole document has")
    passages: List[Passage]
    incomplete: bool = Field(description="True when passages were left out because the result was too large")


def _that_fit(passages: List[Any]) -> Tuple[List[Any], bool]:
    """(the first passages that fit in one result, whether any were left out). None is ever cut."""
    size = 0
    for index, passage in enumerate(passages):
        size += len(passage.text)
        if size > MAX_RESULT_CHARS:
            return passages[:index], True
    return passages, False


# --- Server ---------------------------------------------------------------------------------------


def _strict_arguments(tool) -> type[BaseModel]:
    """A model of a tool's parameters that refuses unknown arguments and converts nothing."""
    fields = {name: (parameter.annotation, ... if parameter.default is parameter.empty else parameter.default)
              for name, parameter in inspect.signature(tool).parameters.items()}
    return create_model(tool.__name__, __config__=ConfigDict(extra="forbid", strict=True), **fields)


class KnowledgeServer(MCPServer):
    """An MCP server that checks calls strictly, limits their time, and reveals no error text."""

    def __init__(self):
        super().__init__(
            "meetkai",
            instructions="Looks things up in Kai's profile documents. Read-only.",
            log_level=None,  # the application configures logging
        )
        self._arguments: Dict[str, type[BaseModel]] = {}

    def offer(self, tool) -> None:
        """Add a tool. Its name, description and schemas come from the function."""
        self._arguments[tool.__name__] = _strict_arguments(tool)
        self.add_tool(tool, description=inspect.getdoc(tool), annotations=_READ_ONLY)

    async def call_tool(self, name: str, arguments: Dict[str, Any], context=None):
        if name in self._arguments:
            try:
                self._arguments[name].model_validate(arguments)
            except ValidationError as exc:
                # Names only: a value could be anything, and a name is cut short.
                wrong = sorted({str(error["loc"][0])[:40] for error in exc.errors(include_input=False)})
                raise ToolError(f"Invalid arguments: {', '.join(wrong[:5])}") from None
        try:
            async with asyncio.timeout(TIME_LIMIT_S):
                return await super().call_tool(name, arguments, context)
        except TimeoutError:
            logger.error("Tool %s took longer than %g s", name, TIME_LIMIT_S)
        except UnexpectedToolError as exc:
            if isinstance(exc.__cause__, DocumentNotFound):
                raise ToolError(NO_SUCH_DOCUMENT) from None
            logger.error("Tool %s failed: %s", name, observability.error_label(exc.__cause__ or exc))
        raise ToolError(UNAVAILABLE)


def create_server(reader: Optional[KnowledgeReader] = None, embeddings=embedding_service) -> KnowledgeServer:
    """The MeetKai MCP server. The database must be connected before a tool is called."""
    reader = reader or KnowledgeReader()
    server = KnowledgeServer()

    async def search_knowledge_base(query: Query, top_k: ResultCount = 6) -> SearchResult:
        """Search Kai's profile documents for the passages closest in meaning to a query.

        Returns the best passages first, each with the chunk ID to cite. An empty list
        means that nothing was found.
        """
        vector = await embeddings.embed_query(query)
        with observability.retrieval("vector_search") as span:
            span.record(input=query, metadata={"top_k": top_k})
            passages = [
                FoundPassage(chunk_id=row["chunk_id"], document_id=document_of(row["chunk_id"]),
                             title=title_of(document_of(row["chunk_id"])), source=row["source"],
                             text=row["text"], score=row["similarity"])
                for row in await reader.search(vector, top_k)
            ]
            span.record(output=[{"id": found.chunk_id, "name": found.title, "score": found.score, "text": found.text}
                                for found in passages])
        kept, incomplete = _that_fit(passages)
        return SearchResult(passages=kept, incomplete=incomplete)

    async def get_document_metadata(document_id: Optional[DocumentId] = None) -> DocumentList:
        """List the documents of the knowledge base, or describe one, without their text.

        Use it to see which topics exist and how long a document is.
        """
        documents = await reader.documents(document_id)
        return DocumentList(documents=documents[:MAX_DOCUMENTS], incomplete=len(documents) > MAX_DOCUMENTS)

    async def get_document_chunks(
        document_id: DocumentId, first_passage: FirstPassage = 1, count: PassageCount = 5
    ) -> DocumentPassages:
        """Read a document's passages in order, for example the rest of one that a search found."""
        rows = await reader.passages(document_id)
        wanted = [Passage(chunk_id=row["chunk_id"], text=row["text"])
                  for row in rows[first_passage - 1:first_passage - 1 + count]]
        kept, incomplete = _that_fit(wanted)
        return DocumentPassages(document_id=document_id, title=title_of(document_id), source=rows[0]["source"],
                                total=len(rows), passages=kept, incomplete=incomplete)

    for tool in (search_knowledge_base, get_document_metadata, get_document_chunks):
        server.offer(tool)
    return server
