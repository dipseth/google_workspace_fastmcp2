"""One user's stored tool history.

The search manager can read every record in the collection. Nothing that answers
a request should hold it directly: ``search_manager.for_user(email)`` gives a
:class:`HistoryReader`, which cannot be built without a user and has no way to
read anyone else's records.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional

from config.enhanced_logging import setup_logger

from .tenant import merge_tenant_filter, require_tenant, verify_point_ownership

if TYPE_CHECKING:
    from .search import QdrantSearchManager

logger = setup_logger()


class HistoryReader:
    """Reads the stored history of ``user_email`` and of nobody else."""

    def __init__(self, manager: QdrantSearchManager, user_email: Optional[str]):
        """Raises TenantRequiredError when there is no user to read for."""
        self.user_email = require_tenant(user_email)
        self._manager = manager

    @property
    def filter(self) -> Any:
        """Qdrant filter matching this user's points, for a direct scroll."""
        return merge_tenant_filter(None, self.user_email)

    def owns(self, payload: Optional[Dict[str, Any]]) -> bool:
        """Whether a point read by ID belongs to this user."""
        return verify_point_ownership(payload or {}, self.user_email)

    async def search(
        self,
        query: str,
        limit: Optional[int] = None,
        score_threshold: Optional[float] = None,
        **options: Any,
    ) -> List[Dict]:
        """Search; ``options`` are those of ``QdrantSearchManager._search``."""
        return await self._manager._search(
            query, limit, score_threshold, user_email=self.user_email, **options
        )

    async def search_responses(
        self, query: str, filters: Optional[Dict] = None, limit: int = 10
    ) -> List[Dict]:
        """Search, keeping results whose fields equal ``filters``.

        A failed search is logged and returns no results.
        """
        try:
            results = await self.search(query, limit)
        except Exception as e:
            logger.error(f"❌ Search responses failed: {e}")
            return []
        return [
            r for r in results if all(r.get(k) == v for k, v in (filters or {}).items())
        ]

    async def analytics(
        self, start_date=None, end_date=None, group_by: str = "tool_name"
    ) -> Dict:
        """Counts, errors and timings of this user's calls."""
        return await self._manager._get_analytics(
            start_date, end_date, group_by, user_email=self.user_email
        )

    async def get(self, response_id: str) -> Optional[Dict]:
        """One record, or None when it is missing or someone else's."""
        return await self._manager._get_response_by_id(
            response_id, user_email=self.user_email
        )

    async def get_many(self, response_ids: List[str]) -> Dict[str, Dict]:
        """The records that exist and belong to this user, by ID."""
        found = {rid: await self.get(rid) for rid in response_ids}
        return {rid: record for rid, record in found.items() if record is not None}
