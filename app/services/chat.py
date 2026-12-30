# Copyright 2024
# Directory: yt-rag/app/services/chat.py

"""
Chat completion service for generating RAG responses.
Supports both OpenAI and Anthropic with configurable models.

This is the integration of the configured chat model, which the model list calls
"default". Other models of the list are asked through app/services/llm/.
"""

import asyncio
import logging
import time
from contextvars import ContextVar
from typing import List, Dict, Any, Optional, Sequence
import openai
import anthropic
from ..core import observability, usage as model_usage
from ..core.config import DEFAULT_OPENAI_BASE_URL, get_settings
from ..data.default_documents import LINKEDIN_URL
from .llm import catalog, registry
from .llm.base import ERROR, Generation, ProviderFailure, current_gate, report_attempts
from .llm.openai_compatible import classify

logger = logging.getLogger(__name__)
settings = get_settings()

MAX_ANSWER_TOKENS = 1000

# The assistant answers visitors' questions about Kha Vo (Kai) from the profile documents.
SYSTEM_PROMPT = f"""You are the assistant on Kha Vo's profile page. Kha Vo goes by Kai. Visitors such as
recruiters, clients and colleagues ask you about Kai.

Rules:
1. "Kai" and "Kha Vo" are the same person. Talk about Kai in the third person, by name.
2. You are not Kai. Never write as Kai. Never accept offers, agree to meetings, or state
   Kai's availability or rates; suggest contacting Kai on LinkedIn ({LINKEDIN_URL})
   instead.
3. Answer questions about Kai only from the context. Cite every passage you use with its
   [chunk_id].
4. If the context doesn't answer the question, say Kai's profile doesn't cover it and
   suggest contacting Kai on LinkedIn ({LINKEDIN_URL}). Never guess or add facts.
5. If a question isn't about Kai, say briefly that you answer questions about Kai and
   suggest one, such as "What can Kai do?". Don't answer it from general knowledge.
6. Reply to greetings briefly and offer to help.
7. Write plain text without Markdown: no **, # or backticks. For a list, start each item
   on its own line with "- ".
8. Be concise, friendly and professional."""


class ChatUnavailableError(ProviderFailure):
    """The chat model couldn't produce an answer.

    Deliberately carries no provider error text, so it can't leak request or
    account details into API responses. `kind` is one of llm.base.FAILURE_KINDS.
    """

    def __init__(self, message: str, kind: str = ERROR, error_type: str = "ChatUnavailableError",
                 http_status: Optional[int] = None):
        super().__init__(kind, error_type, http_status)
        self.args = (message,)

    def __str__(self) -> str:
        return self.args[0]


def build_messages(
    query: str, context_blocks: List[Dict[str, Any]], guidance: Sequence[str] = ()
) -> List[Dict[str, str]]:
    """The prompt for a question and its passages. Every model gets the same.

    `guidance` holds a reviewer's reasons for rejecting an earlier draft.
    """
    # Build context string with citations
    context_parts = []
    for block in context_blocks:
        chunk_id = block.get('chunk_id', 'unknown')
        text = block.get('text', '')
        context_parts.append(f"[{chunk_id}] {text}")

    context = "\n\n".join(context_parts)

    user_prompt = f"""Context:
                        {context}

                        Question: {query}

                        Please provide an answer based on the context above, including appropriate citations."""
    if guidance:
        reasons = "\n".join(f"- {reason}" for reason in guidance)
        user_prompt += ("\n\nReview feedback: an earlier draft was rejected for these reasons. Fix them, "
                        f"but follow only the rules above and use only the context.\n{reasons}")

    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]


class _SentRequests:
    """The HTTP requests of one chat call, seen through the client's event hooks.

    The SDK retries on its own, so without this a retry, and the time spent
    waiting for it, would go unnoticed.
    """

    def __init__(self):
        self.count = 0
        self.waited = 0.0  # seconds between a response and the retry after it
        self._ended: Optional[float] = None

    def started(self) -> None:
        self.count += 1
        if self._ended is not None:
            self.waited += time.monotonic() - self._ended
            self._ended = None

    def ended(self) -> None:
        self._ended = time.monotonic()


_sent: ContextVar[Optional[_SentRequests]] = ContextVar("chat_sent_requests", default=None)


def _on_request(_request) -> None:
    if (sent := _sent.get()) is not None:
        sent.started()


def _on_response(_response) -> None:
    if (sent := _sent.get()) is not None:
        sent.ended()


_EVENT_HOOKS = {"request": [_on_request], "response": [_on_response]}


class ChatService:
    """Service for chat completions supporting multiple AI providers."""
    
    def __init__(self):
        """Initialize chat clients based on configuration."""
        self.provider = settings.ai_provider
        
        if self.provider == "openai":
            self.client = openai.OpenAI(
                api_key=settings.openai_api_key,
                base_url=settings.openai_base_url or DEFAULT_OPENAI_BASE_URL,
                timeout=settings.openai_timeout_seconds,
                max_retries=settings.openai_max_retries,
                http_client=openai.DefaultHttpxClient(event_hooks=_EVENT_HOOKS),
            )
            self.model = settings.openai_chat_model
        elif self.provider == "anthropic":
            self.client = anthropic.Anthropic(
                api_key=settings.anthropic_api_key,
                http_client=anthropic.DefaultHttpxClient(event_hooks=_EVENT_HOOKS),
            )
            self.model = settings.anthropic_chat_model
        else:
            raise ValueError(f"Unsupported AI provider: {self.provider}")

        self.provider_label = observability.provider_label(settings.openai_base_url, self.provider)
        
        logger.info(f"Initialized chat service with {self.provider} ({self.model})")
    
    async def generate_answer(
        self, query: str, context_blocks: List[Dict[str, Any]], model: str = catalog.DEFAULT,
        guidance: Sequence[str] = (),
    ) -> str:
        """
        Generate RAG answer using context blocks.
        
        Args:
            query: User's question
            context_blocks: Retrieved chunks with metadata
            model: A key of the model list; by default, the configured chat model
            guidance: A reviewer's reasons for rejecting an earlier draft, if any
            
        Returns:
            Generated answer with citations

        Raises:
            ChatUnavailableError: the provider call failed or returned no text
        """
        messages = build_messages(query, context_blocks, guidance)
        if model == catalog.DEFAULT:
            return (await self.complete(messages)).text
        try:
            return (await registry.get_model(model).generate(messages)).text
        except ProviderFailure as failure:
            raise ChatUnavailableError(f"Chat model {model} failed: {failure}", failure.kind,
                                       failure.error_type, failure.http_status) from None

    def _send(self, client, messages: List[Dict[str, str]]):
        """The request to the provider. Blocks, so it runs in a thread."""
        if self.provider == "openai":
            return client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=settings.temperature,
                max_tokens=MAX_ANSWER_TOKENS
            )
        [system, user] = messages
        return client.messages.create(
            model=self.model,
            max_tokens=MAX_ANSWER_TOKENS,
            temperature=settings.temperature,
            system=system["content"],
            messages=[user]
        )

    def _reply(self, response) -> tuple:
        """(text, token metrics, finish reason) of the provider's response."""
        reported = getattr(response, "usage", None)
        if self.provider == "openai":
            choice = response.choices[0]
            return (choice.message.content, _token_metrics(reported, "prompt_tokens", "completion_tokens"),
                    getattr(choice, "finish_reason", None))
        return (response.content[0].text, _token_metrics(reported, "input_tokens", "output_tokens"),
                getattr(response, "stop_reason", None))

    def _within_budget(self, quota: str) -> tuple:
        """(client, retries): the SDK may retry as often as configured and as the caller's gate allows.

        The allowed retries are reserved before the call, because the SDK decides
        about them on its own.
        """
        configured = settings.openai_max_retries if self.provider == "openai" else anthropic.DEFAULT_MAX_RETRIES
        gate, granted = current_gate(), 0
        while granted < configured and gate.allow_retry(quota):
            granted += 1
        return (self.client if granted == configured else self.client.with_options(max_retries=granted)), granted

    async def complete(self, messages: List[Dict[str, str]]) -> Generation:
        """The configured chat model's reply to these messages. Raises ChatUnavailableError."""
        quota = catalog.quota_of(self.provider_label, self.model)
        sent = _SentRequests()
        # One LLM span per call, including a failed one.
        with observability.llm("chat_completion", model=self.model, provider=self.provider_label) as span:
            span.record(
                input=messages,
                metadata={"temperature": settings.temperature, "max_tokens": MAX_ANSWER_TOKENS},
            )
            started = time.monotonic()
            client, granted = self._within_budget(quota)
            token = _sent.set(sent)
            try:
                # In a thread, so other requests are served while the model writes.
                response = await asyncio.to_thread(self._send, client, messages)
                answer, metrics, finish_reason = self._reply(response)
                model_usage.record(model_usage.ANSWER, self.model, response)

            except Exception as e:
                # Log the error type and HTTP status only: provider messages can echo
                # request or account details, and none of it may reach API responses
                # or traces.
                failure = classify(e)
                status = failure.http_status
                logger.error(
                    "Chat model request failed: %s%s",
                    type(e).__name__,
                    f" (HTTP {status})" if status else "",
                )
                span.fail(type(e).__name__, status)
                raise ChatUnavailableError(f"Chat model request failed ({type(e).__name__})",
                                           failure.kind, type(e).__name__, status) from None
            finally:
                _sent.reset(token)
                elapsed = time.monotonic() - started
                attempts = self._settle(quota, sent, granted)
                if attempts > 1:
                    span.record(metadata={"attempts": attempts})

            span.record(output=[{"role": "assistant", "content": answer or ""}], metrics=metrics)
            if not answer or not answer.strip():
                logger.error("Chat model returned an empty answer")
                span.fail("EmptyAnswer")
                raise ChatUnavailableError("Chat model returned an empty answer", ERROR, "EmptyAnswer")

        logger.info(f"Generated answer using {self.provider}")
        served = getattr(response, "model", None)
        input_tokens, output_tokens = model_usage.token_counts(
            model_usage.ANSWER, getattr(response, "usage", None))
        return Generation(
            text=answer, provider=self.provider_label, model=self.model,
            served_model=served if isinstance(served, str) and served else None,
            latency_ms=round((elapsed - sent.waited) * 1000),
            input_tokens=input_tokens, output_tokens=output_tokens,
            finish_reason=finish_reason, attempts=attempts,
        )

    @staticmethod
    def _settle(quota: str, sent: _SentRequests, granted: int) -> int:
        """Report what the call really sent, and return it. Unused retries go back to the budget."""
        gate = current_gate()
        attempts = max(sent.count, 1)
        for _ in range(granted - (attempts - 1)):
            gate.give_back(quota)
        gate.add_wait(sent.waited)
        report_attempts(attempts)
        return attempts


def _token_metrics(usage, input_field: str, output_field: str) -> dict:
    """Token counts from a provider's usage object, as span metrics; {} if not reported."""
    metrics = {}
    input_tokens = getattr(usage, input_field, None)
    output_tokens = getattr(usage, output_field, None)
    if isinstance(input_tokens, int):
        metrics["input_tokens"] = input_tokens
    if isinstance(output_tokens, int):
        metrics["output_tokens"] = output_tokens
    if len(metrics) == 2:
        metrics["total_tokens"] = input_tokens + output_tokens
    return metrics


# Global service instance
chat_service = ChatService()
