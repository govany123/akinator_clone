"""Turso/Hrana UnitOfWork adapter reusing storage-independent SQL repositories."""
from __future__ import annotations

from contextlib import contextmanager
import ssl
from typing import Any, Iterator, Sequence

from db import SqlClient
from hrana_sql_client import HranaSqlClient
from sqlite_repositories import (
    SQLiteGameSessionRepository,
    SQLiteKnowledgeBaseRepository,
    SQLiteProposalRepository,
    SQLiteReviewAuditRepository,
)


class HranaUnitOfWork:
    """UnitOfWork coordinating all repositories over one HranaSqlClient stream."""

    def __init__(
        self,
        url_or_client: str | HranaSqlClient,
        auth_token: str | None = None,
        *,
        op_timeout: float = 5.0,
        total_timeout: float = 10.0,
        max_response_bytes: int = 8 * 1024 * 1024,
        allowed_base_hosts: Sequence[str] | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        if isinstance(url_or_client, SqlClient):
            self._client: SqlClient = url_or_client
            self._owns_client = False
        else:
            self._client = HranaSqlClient(
                url_or_client,
                auth_token or "",
                op_timeout=op_timeout,
                total_timeout=total_timeout,
                max_response_bytes=max_response_bytes,
                allowed_base_hosts=allowed_base_hosts,
                ssl_context=ssl_context,
            )
            self._owns_client = True

        self._kb = SQLiteKnowledgeBaseRepository(self._client)
        self._sessions = SQLiteGameSessionRepository(self._client)
        self._proposals = SQLiteProposalRepository(self._client)
        self._review = SQLiteReviewAuditRepository(self._client)

    @property
    def kb(self) -> SQLiteKnowledgeBaseRepository:
        return self._kb

    @property
    def sessions(self) -> SQLiteGameSessionRepository:
        return self._sessions

    @property
    def proposals(self) -> SQLiteProposalRepository:
        return self._proposals

    @property
    def review(self) -> SQLiteReviewAuditRepository:
        return self._review

    @property
    def cache_key(self) -> str:
        return self._client.cache_key

    @property
    def in_transaction(self) -> bool:
        return self._client.in_transaction

    @contextmanager
    def transaction(self, mode: str = "IMMEDIATE") -> Iterator["HranaUnitOfWork"]:
        if self._client.in_transaction:
            raise RuntimeError("Nested UnitOfWork transactions are not supported")
        with self._client.transaction(mode):
            yield self

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "HranaUnitOfWork":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()


TursoUnitOfWork = HranaUnitOfWork
