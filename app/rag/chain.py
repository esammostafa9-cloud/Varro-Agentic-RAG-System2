"""Conversational RAG chain with Groq, per-session memory, source attribution."""
from functools import lru_cache
from typing import Dict, List, Tuple

from langchain.chains import ConversationalRetrievalChain
from langchain.memory import ConversationBufferWindowMemory
from langchain.prompts import PromptTemplate
from langchain_core.documents import Document
from langchain_groq import ChatGroq

from app.config import settings
from app.rag.vectorstore import get_vectorstore


_session_memories: Dict[str, ConversationBufferWindowMemory] = {}


@lru_cache(maxsize=1)
def get_llm() -> ChatGroq:
    """Singleton Groq LLM client."""
    return ChatGroq(
        api_key=settings.groq_api_key,
        model=settings.llm_model,
        temperature=0.2,
        max_tokens=1024,
        timeout=30,
    )


def _get_memory(session_id: str) -> ConversationBufferWindowMemory:
    if session_id not in _session_memories:
        _session_memories[session_id] = ConversationBufferWindowMemory(
            k=5,
            memory_key="chat_history",
            return_messages=True,
            output_key="answer",
        )
    return _session_memories[session_id]


def clear_session(session_id: str) -> None:
    _session_memories.pop(session_id, None)


QA_PROMPT = PromptTemplate(
    template="""You are a careful, factual assistant answering questions strictly from the provided context.

Rules:
- Use ONLY information from the context below. If the context does not contain the answer, say "The provided documents do not contain information to answer this question."
- Be concise and direct.
- Quote specific terms from the context when helpful.
- Do not invent facts, sources, or citations.

Context:
{context}

Question: {question}

Answer:""",
    input_variables=["context", "question"],
)


def answer_query(session_id: str, query: str) -> Tuple[str, List[Document]]:
    """Run a conversational RAG query. Returns (answer_text, source_documents)."""
    vs = get_vectorstore()
    retriever = vs.as_retriever(search_type="similarity", search_kwargs={"k": 4})

    chain = ConversationalRetrievalChain.from_llm(
        llm=get_llm(),
        retriever=retriever,
        memory=_get_memory(session_id),
        return_source_documents=True,
        combine_docs_chain_kwargs={"prompt": QA_PROMPT},
        verbose=False,
    )

    result = chain.invoke({"question": query})
    return result["answer"], result.get("source_documents", [])
