"""Trusted backend operations; never exposed as visitor tools."""
import argparse
import asyncio
from pathlib import Path
from docagent.core.config import settings
from docagent.core.db import SessionLocal
from docagent.services.knowledge import KnowledgeService


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("ingest-reference")
    ingest.add_argument("file", type=Path)
    ingest.add_argument("--title", required=True)
    ingest.add_argument("--identity", required=True)
    probe = commands.add_parser("probe-providers")
    commands.add_parser("rebuild-indexes", help="Rebuild FAISS from SQLite; stop API and worker first")
    commands.add_parser("serve", help="Start API using API_HOST and API_PORT")
    commands.add_parser("init-model", help="Download/load E5 once and report vector dimension")
    args = parser.parse_args()
    if args.command == "serve":
        import uvicorn
        uvicorn.run("docagent.main:app", host=settings().api_host, port=settings().api_port)
    elif args.command == "init-model":
        from docagent.integrations.embedding import load_model, MODEL_ID
        print({"embedding_model": MODEL_ID, "embedding_dimension": load_model().get_sentence_embedding_dimension()})
    elif args.command == "ingest-reference":
        with SessionLocal() as db:
            print(KnowledgeService(db, None).ingest_reference(args.title, args.file.read_text(encoding="utf-8"), args.identity))
    elif args.command == "rebuild-indexes":
        from sqlalchemy import select
        from docagent.integrations.vector_store import reset_store
        from docagent.models import Document, Source

        with SessionLocal() as db:
            documents = [(doc.workspace_id, doc.id, doc.current_revision_id) for doc in db.scalars(select(Document))]
            sources = [(source.workspace_id, source.id) for source in db.scalars(select(Source))]
            for document in db.scalars(select(Document)):
                document.indexing_state = "pending"
            db.commit()
        for key in {workspace_id for workspace_id, _, _ in documents} | {workspace_id for workspace_id, _ in sources}:
            reset_store(key)
        for workspace_id, source_id in sources:
            with SessionLocal() as db:
                KnowledgeService(db, workspace_id).index_source(source_id)
        for workspace_id, document_id, revision_id in documents:
            with SessionLocal() as db:
                KnowledgeService(db, workspace_id).index(document_id, revision_id)
        print({"documents_rebuilt": len(documents), "sources_rebuilt": len(sources)})
    else:
        from datetime import timedelta
        from docagent.models.tables import now
        from docagent.ai.tools import Budget
        from docagent.integrations.llm import GroqLLM
        from docagent.schemas.ai import IntentData
        from docagent.integrations.embedding import E5Embedder
        from docagent.integrations.search import TavilySearch

        async def check():
            budget = Budget(settings(), now() + timedelta(seconds=60))
            result = await GroqLLM().call("probe", "Classify this document request.", {"request": "Summarize this text"}, IntentData, budget)
            vectors = await asyncio.to_thread(E5Embedder().encode, ["A non-sensitive test sentence."])
            sources = await TavilySearch().search("site:nasa.gov Apollo 11 Moon landing 1969", max_results=1)
            extracted = await TavilySearch().extract([sources[0]["url"]]) if sources else []
            print({"groq_model": settings().groq_model, "validated_json": result.operation,
                   "embedding_dimension": len(vectors[0]), "search_results": len(sources), "usable_extractions": len(extracted)})
        asyncio.run(check())


if __name__ == "__main__":
    main()
