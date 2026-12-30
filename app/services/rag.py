# Copyright 2024
# Directory: yt-rag/app/services/rag.py

"""
RAG (Retrieval-Augmented Generation) service implementation.
Orchestrates the complete RAG pipeline: chunk → embed → search → generate.
"""

import logging
import time
import re
from dataclasses import dataclass
from functools import partial
from typing import List, Dict, Any, Optional, Tuple
from ..core import observability
from ..core.database import db
from . import answer_checks
from .embedding import embedding_service
from .chat import ChatUnavailableError, chat_service
from .chunker import chunker
from .llm import registry
from .llm.base import count_attempts
from .pipeline_config import DEFAULT_MAX_CONTEXT_BLOCKS, DEFAULT_MODEL, PipelineConfig
from ..data.default_documents import DEFAULT_DOCUMENTS, DOCUMENT_TITLES

logger = logging.getLogger(__name__)

NO_RESULTS_TEXT = (
    "I don't have enough information to answer your question. "
    "Could you please rephrase or provide more context?"
)
EXTRACTIVE_LEAD = "A generated answer isn't available right now. Here are the most relevant passages:"
RETRIEVAL_ERROR_TEXT = "I couldn't search the knowledge base right now. Please try again shortly."


@dataclass(frozen=True)
class SeedResult:
    """What a seed changed: chunks saved, and old chunks deleted."""
    inserted: int
    removed: int


@dataclass(frozen=True)
class AnswerOutcome:
    """An answer, plus the passages the chat model was given.

    `response` is exactly what `answer_query` returns. `passages` lists the
    context blocks given to the model, in rank order, as
    `{chunk_id, text, similarity}`; it is empty for "no_results" and "error".
    Evaluation needs every passage the model saw, while the response carries
    only the cited ones.
    """
    response: Dict[str, Any]
    passages: List[Dict[str, Any]]


@dataclass(frozen=True)
class Written:
    """How the chat models answered: the text, or None when none of them did.

    `model` is the key of the model that answered, else of the last one asked;
    `attempts` are its requests, and `failure` is the kind of the last failure.
    """
    text: Optional[str]
    model: str
    attempts: int
    failure: Optional[str] = None
    fallback: bool = False


class RAGService:
    """Main RAG service orchestrating the complete pipeline."""
    
    def __init__(self):
        """Initialize RAG service."""
        self.db = db
        self.embedding_service = embedding_service
        self.chat_service = chat_service
        self.chunker = chunker
    
    async def seed_documents(self, documents: List[Dict[str, str]] = None) -> SeedResult:
        """
        Replace the knowledge base with these documents.

        The new chunks are embedded and saved first; only then is every other chunk
        deleted. If embedding or saving fails, nothing is deleted. If the documents
        produce no chunks, nothing changes and no embeddings are requested.

        Args:
            documents: Optional list of documents. If None, uses default documents.

        Returns:
            How many chunks were saved and how many old chunks were deleted

        Traced as one workflow span with embedding spans per batch and a task
        span for each database write.
        """
        with observability.workflow("seed_knowledge_base") as span:
            return await self._seed(documents, span)

    async def _seed(self, documents, span) -> SeedResult:
        """The steps behind `seed_documents`; `span` is its workflow span."""
        start_time = time.time()

        # Use default documents if none provided
        if documents is None:
            documents = DEFAULT_DOCUMENTS
            logger.info("Using default documents for seeding")
        span.record(metadata={"documents": len(documents)})

        try:
            # Step 1: Chunk documents
            chunks = self.chunker.chunk_documents(documents)
            logger.info(f"Created {len(chunks)} chunks from {len(documents)} documents")
            span.record(metadata={"chunks": len(chunks)})
            if not chunks:
                logger.info("The documents produced no chunks; the knowledge base is unchanged")
                span.record(metadata={"inserted": 0, "removed": 0})
                return SeedResult(inserted=0, removed=0)

            # Step 2: Generate embeddings for all chunks
            texts = [chunk['text'] for chunk in chunks]
            embeddings = await self.embedding_service.embed_texts(texts)

            # Step 3: Combine chunks with embeddings
            for chunk, embedding in zip(chunks, embeddings):
                chunk['embedding'] = embedding

            # Step 4: Store in database
            with observability.task("save_chunks") as step:
                step.record(metadata={"chunks": len(chunks)})
                inserted_count = await self.db.upsert_chunks(chunks)
                step.record(metadata={"inserted": inserted_count})

            # Step 5: With the new chunks saved, delete every chunk that wasn't seeded
            with observability.task("delete_old_chunks") as step:
                step.record(metadata={"kept": len(chunks)})
                removed_count = await self.db.delete_chunks_except([chunk['chunk_id'] for chunk in chunks])
                step.record(metadata={"removed": removed_count})

            elapsed_ms = int((time.time() - start_time) * 1000)
            logger.info(
                f"Seeding completed in {elapsed_ms}ms: {inserted_count} chunks inserted, {removed_count} removed"
            )
            span.record(metadata={"inserted": inserted_count, "removed": removed_count, "latency_ms": elapsed_ms})

            return SeedResult(inserted=inserted_count, removed=removed_count)

        except Exception as e:
            logger.error(f"Seeding failed: {observability.error_label(e)}")
            raise
    
    async def answer_query(self, query: str, top_k: int = 6) -> Dict[str, Any]:
        """
        Process a query through the complete RAG pipeline.
        
        Args:
            query: User's question
            top_k: Number of chunks to retrieve
            
        Returns:
            Dictionary with answer, citations, sources (the passage and document
            title behind each citation) and debug info. debug.answer_mode
            is "generated", "extractive" (model unavailable, passages returned),
            "no_results" or "error" (failed before the model was called).

        Traced as one workflow span with embedding, retrieval and chat model
        spans under it (see app/core/observability.py). When tracing is on, the
        workflow span also carries live answer checks (`_check_answer`).
        """
        outcome = await self._answer_traced(query, PipelineConfig(top_k=top_k), registry.serving_visitor())
        return outcome.response

    async def answer_with_passages(
        self, query: str, top_k: int = 6, *, config: Optional[PipelineConfig] = None
    ) -> AnswerOutcome:
        """`answer_query`, plus the passages given to the chat model.

        The same pipeline, tracing and live checks as `answer_query`; used by
        evaluation runs (app/evaluation/), never by `/answer`. `config`, set by
        experiments, replaces `top_k` and can also change the context limit and
        the chat model. A model that fails is never replaced by another here.
        """
        return await self._answer_traced(query, config or PipelineConfig(top_k=top_k), True)

    async def _answer_traced(self, query: str, config: PipelineConfig, name_model: bool) -> AnswerOutcome:
        """The traced pipeline shared by `answer_query` and `answer_with_passages`.

        The span names the chat model when `name_model` is set, and whenever a
        model failed or needed a retry.
        """
        with observability.workflow("answer_question") as span:
            span.record(input=query, metadata={"top_k": config.top_k})
            if config.max_context_blocks != DEFAULT_MAX_CONTEXT_BLOCKS:
                span.record(metadata={"max_context_blocks": config.max_context_blocks})
            response, top_score, context_blocks = await self._answer(query, config)
            if span.recording:
                self._check_answer(span, response, top_score)

            debug = response['debug']
            span.record(
                output=response['text'],
                metadata={
                    'answer_mode': debug['answer_mode'],
                    'citations': response['citations'],
                    'latency_ms': debug['latency_ms'],
                },
                tags={'answer_mode': debug['answer_mode']},
            )
            asked = ""
            if 'model' in debug:  # a chat model was asked
                spec = registry.find(debug['model'])
                fallback = "true" if debug['fallback'] else "false"
                asked = f" model={spec.model} fallback={fallback}"
                if name_model or debug['failure'] or debug['attempts'] > 1:
                    span.record(
                        metadata={
                            'model_key': spec.key,
                            'provider': spec.provider,
                            'retries': debug['attempts'] - 1,
                            **({'failure': debug['failure']} if debug['failure'] else {}),
                        },
                        tags={'fallback': fallback},
                    )
            trace_id = observability.current_trace_id()
            logger.info(
                "Answer finished: mode=%s%s latency=%sms citations=%s%s",
                debug['answer_mode'],
                asked,
                debug['latency_ms'],
                len(response['citations']),
                f" trace_id={trace_id}" if trace_id else "",
            )
            return AnswerOutcome(response=response, passages=self._passages(context_blocks))

    @staticmethod
    def _passages(context_blocks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Context blocks as `{chunk_id, text, similarity}`, in rank order."""
        return [
            {
                'chunk_id': block.get('chunk_id', ''),
                'text': block.get('text', ''),
                'similarity': block['similarity'] if isinstance(block.get('similarity'), (int, float)) else None,
            }
            for block in context_blocks
        ]

    @staticmethod
    def _check_answer(span, response: Dict[str, Any], top_score: Optional[float]) -> None:
        """Attach rule-based answer checks to the request's span. No model or database calls.

        generated: retrieval_top_score, cites_sources, citations_valid, plain_text.
        extractive: retrieval_top_score. no_results and error: none.
        Values are numbers and booleans only, never text. A failure here is
        logged and never affects the answer.
        """
        try:
            mode = response['debug']['answer_mode']
            if mode not in ('generated', 'extractive'):
                return
            if top_score is not None:
                span.evaluate('retrieval_top_score', top_score)
            if mode != 'generated':
                return
            text = response['text']
            span.evaluate('cites_sources', bool(response['citations']))
            valid = answer_checks.citations_valid(text, response['debug']['top_doc_ids'])
            span.evaluate('citations_valid', valid, assessment='pass' if valid else 'fail')
            plain = answer_checks.plain_text(text)
            span.evaluate('plain_text', plain, assessment='pass' if plain else 'fail')
        except Exception as e:
            logger.warning("Answer checks failed (%s); the answer is unaffected", type(e).__name__)

    async def _answer(
        self, query: str, config: PipelineConfig
    ) -> Tuple[Dict[str, Any], Optional[float], List[Dict[str, Any]]]:
        """The pipeline behind `answer_query`, without its tracing and summary log line.

        Returns the response; the highest similarity score retrieved (None when
        nothing was retrieved or no score was reported), for answer checks; and
        the context blocks given to the chat model (empty for "no_results" and
        "error"), for evaluation.
        """
        start_time = time.time()
        top_score: Optional[float] = None

        result = partial(self.build_response, start_time)

        try:
            # Step 1: Generate query embedding
            query_embedding = await self.embedding_service.embed_query(query)

            # Step 2: Vector similarity search
            with observability.retrieval("vector_search") as span:
                span.record(input=query, metadata={"top_k": config.top_k})
                search_results = await self.db.vector_search(query_embedding, config.top_k)
                span.record(output=[self._retrieved_document(row) for row in search_results])
            top_score = self._top_score(search_results)

            if not search_results:
                return result(NO_RESULTS_TEXT, [], [], 'no_results'), top_score, []

            # Step 3: Deduplicate and prepare context
            context_blocks = self._prepare_context(search_results, config.max_context_blocks)
            context_ids = [block['chunk_id'] for block in context_blocks]

        except Exception as e:
            # No provider text in the response; the type goes to the server log.
            logger.error(f"Query processing failed before answering: {type(e).__name__}")
            return result(RETRIEVAL_ERROR_TEXT, [], [], 'error'), top_score, []

        # Step 4: Generate answer, or fall back to the retrieved passages
        written = await self._write_answer(query, context_blocks, config.model, start_time)
        if written.text is None:
            logger.warning("No chat model answered; returning retrieved passages instead")
            response = result(
                self._extractive_answer(context_blocks), context_ids, context_ids, 'extractive', context_blocks,
                written,
            )
            return response, top_score, context_blocks

        # Step 5: Extract citations from answer
        citations = self._extract_citations(written.text, context_blocks)
        response = result(written.text, citations, context_ids, 'generated', context_blocks, written)
        return response, top_score, context_blocks

    def build_response(
        self,
        start_time: float,
        text: str,
        citations: List[str],
        top_doc_ids: List[str],
        answer_mode: str,
        context_blocks: List[Dict[str, Any]] = (),
        written: Optional[Written] = None,
    ) -> Dict[str, Any]:
        """The response of `answer_query`; `start_time` is when the question arrived."""
        return {
            'text': text,
            'citations': citations,
            'sources': self._sources(citations, context_blocks),
            'debug': {
                'top_doc_ids': top_doc_ids,
                'latency_ms': int((time.time() - start_time) * 1000),
                'answer_mode': answer_mode,
                **({} if written is None else {
                    'model': written.model,
                    'attempts': written.attempts,
                    'failure': None if written.text else written.failure,
                    'fallback': written.fallback,
                }),
            },
        }

    async def _write_answer(
        self, query: str, context_blocks: List[Dict[str, Any]], model: str, start_time: float
    ) -> Written:
        """Ask the chat model and, only for a visitor's question, the fallback models after it.

        All get the same passages. The first answer is used, and no further model
        is asked once the visitor has waited `registry.VISITOR_WAIT_S`.
        """
        written = None
        for key in (model, *registry.fallback_models()):
            if written is not None and time.time() - start_time >= registry.VISITOR_WAIT_S:
                logger.warning("No further chat model asked: the visitor has waited too long")
                break
            # The configured model is asked exactly as before there was a choice.
            choice = {} if key == DEFAULT_MODEL else {'model': key}
            with count_attempts() as attempts:
                try:
                    text = await self.chat_service.generate_answer(query, context_blocks, **choice)
                    return Written(text, key, max(attempts.sent, 1), fallback=written is not None)
                except ChatUnavailableError as failed:
                    written = Written(None, key, max(attempts.sent, 1), failure=failed.kind)
            logger.warning("Chat model %s failed: %s", registry.find(key).model, written.failure)
        return written

    @staticmethod
    def _top_score(rows: List[Dict[str, Any]]) -> Optional[float]:
        """The highest numeric similarity among search results, or None."""
        scores = [row['similarity'] for row in rows if isinstance(row.get('similarity'), (int, float))]
        return max(scores) if scores else None

    @staticmethod
    def _title(chunk_id: str) -> str:
        """Document title for a chunk: by document ID (before "#"), else the chunk ID."""
        return DOCUMENT_TITLES.get(chunk_id.split('#')[0], chunk_id)

    def _retrieved_document(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """A search result as a traced document: chunk ID, title, score and text."""
        chunk_id = row.get('chunk_id', '')
        document = {'id': chunk_id, 'name': self._title(chunk_id), 'text': row.get('text', '')}
        if isinstance(row.get('similarity'), (int, float)):
            document['score'] = row['similarity']
        return document

    def _sources(self, citations: List[str], context_blocks: List[Dict[str, Any]]) -> List[Dict[str, str]]:
        """The passage behind each citation, in citation order, with its document's title.

        The title comes from the default documents by document ID (the chunk ID
        before "#"); a chunk from any other document gets its chunk ID as title.
        """
        blocks = {block['chunk_id']: block for block in context_blocks}
        return [
            {
                'chunk_id': chunk_id,
                'title': self._title(chunk_id),
                'text': blocks[chunk_id].get('text', ''),
            }
            for chunk_id in citations
            if chunk_id in blocks
        ]

    def _extractive_answer(self, context_blocks: List[Dict[str, Any]]) -> str:
        """Answer text built from the retrieved passages, one per paragraph."""
        passages = [f"[{block['chunk_id']}] {block.get('text', '')}" for block in context_blocks]
        return "\n\n".join([EXTRACTIVE_LEAD, *passages])
    
    def _prepare_context(
        self, search_results: List[Dict[str, Any]], max_blocks: int = DEFAULT_MAX_CONTEXT_BLOCKS
    ) -> List[Dict[str, Any]]:
        """
        Prepare context blocks from search results with simple deduplication.
        
        Args:
            search_results: Raw search results from database
            max_blocks: The most passages to keep
            
        Returns:
            Processed context blocks
        """
        # Simple deduplication by chunk_id prefix (MMR-lite)
        seen_prefixes = set()
        context_blocks = []
        
        for result in search_results:
            chunk_id = result.get('chunk_id', '')
            
            # Extract base chunk ID (before #)
            base_id = chunk_id.split('#')[0] if '#' in chunk_id else chunk_id
            
            if base_id not in seen_prefixes:
                context_blocks.append(result)
                seen_prefixes.add(base_id)
            
            # Limit to reasonable context size
            if len(context_blocks) >= max_blocks:
                break
        
        logger.info(f"Prepared {len(context_blocks)} unique context blocks")
        return context_blocks
    
    def _extract_citations(self, answer_text: str, context_blocks: List[Dict[str, Any]]) -> List[str]:
        """
        Extract citation chunk_ids from the generated answer.
        
        Args:
            answer_text: Generated answer text
            context_blocks: Context blocks that were provided
            
        Returns:
            List of chunk_ids that were cited
        """
        # Find all citations in format [chunk_id]
        citation_pattern = r'\[([^\]]+)\]'
        found_citations = re.findall(citation_pattern, answer_text)
        
        # Filter to only include valid chunk_ids from context
        valid_chunk_ids = {block['chunk_id'] for block in context_blocks}
        valid_citations = [cite for cite in found_citations if cite in valid_chunk_ids]
        
        # Remove duplicates while preserving order
        unique_citations = []
        for cite in valid_citations:
            if cite not in unique_citations:
                unique_citations.append(cite)
        
        return unique_citations

    # For the multi-agent pipeline (app/agents/), which does these steps the same way.
    prepare_context = _prepare_context
    extract_citations = _extract_citations
    extractive_answer = _extractive_answer
    passages_of = _passages
    check_answer = _check_answer


# Global RAG service instance
rag_service = RAGService()
