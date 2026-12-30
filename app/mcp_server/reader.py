"""
Reads the knowledge base for the MCP tools.

Everything goes through Supabase's anon key. The database lets that key read
`rag_chunks` and nothing else, so read-only access doesn't depend on this code.

Unlike `Database.vector_search`, a failed read raises here, and a search that finds
nothing returns nothing.
"""

import asyncio
from typing import Any, Dict, List, Optional, Sequence

from ..core.database import READ_PAGE_SIZE, db
from ..data.default_documents import DOCUMENT_TITLES
from ..services.answer_checks import document_id as document_of


class DocumentNotFound(Exception):
    """No passage in the knowledge base belongs to the requested document."""


def title_of(document_id: str) -> str:
    """A document's title, or its ID when it isn't one of the default documents."""
    return DOCUMENT_TITLES.get(document_id, document_id)


def _passage_number(chunk_id: str) -> int:
    """The number after "#", so that passage 10 comes after passage 9."""
    number = chunk_id.rpartition("#")[2]
    return int(number) if number.isdecimal() else 0


class KnowledgeReader:
    """Searches the knowledge base and reads its documents. Never writes."""

    def __init__(self, database=db):
        self._database = database

    def _client(self):
        return self._database.get_client(admin=False)

    async def search(self, vector: Sequence[float], count: int) -> List[Dict[str, Any]]:
        """The closest passages, best first, ranked by the same SQL function as `/answer`."""
        def call():
            request = {"query_embedding": list(vector), "match_count": count}
            return self._client().rpc("match_chunks", request).execute().data or []

        return await asyncio.to_thread(call)

    async def passages(self, document_id: str) -> List[Dict[str, Any]]:
        """A document's passages in order, with their text. Raises DocumentNotFound."""
        rows = await asyncio.to_thread(self._read, "id, chunk_id, source, text", document_id)
        if not rows:
            raise DocumentNotFound
        return sorted(rows, key=lambda row: _passage_number(row["chunk_id"]))

    async def documents(self, document_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Every document, or the given one, without its text. Raises DocumentNotFound."""
        rows = await asyncio.to_thread(self._read, "id, chunk_id, source, created_at", document_id)
        if document_id and not rows:
            raise DocumentNotFound
        found: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            found.setdefault(document_of(row["chunk_id"]), []).append(row)
        return [
            {
                "document_id": key,
                "title": title_of(key),
                "source": passages[0]["source"],
                "passages": len(passages),
                "first_stored": min((row["created_at"] for row in passages if row.get("created_at")), default=None),
            }
            for key, passages in found.items()
        ]

    def _read(self, columns: str, document_id: Optional[str]) -> List[Dict[str, Any]]:
        """Rows of the table, in pages because a read returns at most 1000. Blocks."""
        rows: List[Dict[str, Any]] = []
        while True:
            query = self._client().table("rag_chunks").select(columns)
            if document_id:
                query = query.like("chunk_id", f"{document_id}%")
            page = query.order("id").range(len(rows), len(rows) + READ_PAGE_SIZE - 1).execute().data or []
            rows.extend(page)
            if len(page) < READ_PAGE_SIZE:
                break
        # "_" stands for any character in LIKE, and a longer ID can start the same way.
        return [row for row in rows if not document_id or document_of(row["chunk_id"]) == document_id]
