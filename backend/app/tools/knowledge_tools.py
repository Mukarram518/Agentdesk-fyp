"""Knowledge base semantic search tool.

Integrates with Phase 5 KnowledgeService to provide controlled, tenant-isolated
RAG vector search capabilities for conversational agents.
"""

from typing import Any, Dict, List, Optional, Tuple
from pydantic import BaseModel, ConfigDict, Field

from app.models.knowledge import KnowledgeBaseEntry
from app.services.knowledge_service import (
    KnowledgeService,
    knowledge_service as default_knowledge_service,
)
from app.tools.base import BaseTool, ToolExecutionContext, ToolResult


class SearchKnowledgeArgs(BaseModel):
    """Arguments for knowledge base semantic search.

    Guarantees:
    - extra='forbid': strictly rejects unexpected or injected arguments.
    - No business_id field exists: tenant identity cannot be supplied or overridden by the LLM.
    - Query length is constrained to prevent buffer or memory abuse.
    """

    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="The natural language question or keywords to search in the business knowledge base.",
    )
    limit: Optional[int] = Field(
        default=5,
        ge=1,
        le=10,
        description="Maximum number of relevant knowledge passages to retrieve (1 to 10).",
    )


class SearchKnowledgeTool(BaseTool):
    """Controlled tool allowing agents to query verified business knowledge.

    Security & Architectural Guarantees:
    - Enforces tenant isolation: business_id is extracted exclusively from ToolExecutionContext.
    - Reuses Phase 5 KnowledgeService semantic vector search (pgvector cosine distance).
    - Returns safe scalar projections: zero SQLAlchemy model objects reach tool output.
    - Provides human-readable formatted_text alongside structured result entries.
    """

    name = "search_knowledge"
    description = (
        "Search the verified business knowledge base, FAQs, policies, services, and documents. "
        "Use this tool when answering customer questions about business offerings, hours, pricing, or procedures."
    )
    args_schema = SearchKnowledgeArgs

    def __init__(self, service: Optional[KnowledgeService] = None) -> None:
        self.service = service or default_knowledge_service

    async def execute(
        self,
        args: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolResult:
        """Executes tenant-scoped semantic vector search against the knowledge base."""
        if not isinstance(args, SearchKnowledgeArgs):
            args = SearchKnowledgeArgs.model_validate(args)

        # Enforce tenant identity exclusively from trusted context
        business_id = context.business_id

        # Invoke Phase 5 KnowledgeService
        top_k = args.limit if args.limit is not None else 5
        entries_with_scores: List[Tuple[KnowledgeBaseEntry, float]] = await self.service.search_knowledge(
            db=context.db,
            business_id=business_id,
            query=args.query,
            top_k=top_k,
        )

        if not entries_with_scores:
            return ToolResult(
                success=True,
                data={"results": [], "count": 0},
                formatted_text="No relevant information found in the knowledge base for this query.",
                metadata={"query": args.query, "source_ids": []},
            )

        results: List[Dict[str, Any]] = []
        source_ids: List[str] = []
        snippets: List[str] = []

        for entry, distance in entries_with_scores:
            entry_id_str = str(entry.id)
            source_ids.append(entry_id_str)

            # Format human-readable snippet representation
            if entry.question:
                text_repr = f"Q: {entry.question}\nA: {entry.answer}"
            else:
                title = entry.section_title or "Documentation"
                text_repr = f"[{title}]: {entry.answer}"

            snippets.append(text_repr)

            # Explicit scalar projection — zero SQLAlchemy model objects or internal ORM state
            results.append({
                "id": entry_id_str,
                "question": entry.question,
                "answer": entry.answer,
                "source_type": entry.source_type,
                "section_title": entry.section_title,
                "relevance_distance": round(float(distance), 4),
            })

        return ToolResult(
            success=True,
            data={"results": results, "count": len(results)},
            formatted_text="\n\n".join(snippets),
            metadata={"source_ids": source_ids, "query": args.query},
        )
