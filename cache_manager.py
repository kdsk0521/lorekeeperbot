"""
Lorekeeper TRPG Bot - Cache Manager
Thread-safe 인메모리(RAM) 캐시 — 디스크(state.json · lore/*.txt · rules.txt) 반복 읽기 방지.

설계:
- RLock 기반 동기화
- set_session()은 저장 시 copy.deepcopy()로 새 스냅샷을 통째 교체한다(원본을 제자리 수정하지 않음).
- get_session()은 수정 가능한 전체 사본(deepcopy)을 반환한다.
- peek_session()은 읽기 전용 내부 조회용으로 캐시 참조를 복사 없이 반환한다(호출자는 절대 수정 금지).
"""

import threading
import copy
import logging
from typing import Dict, Any, Optional

logger = logging.getLogger(__name__)


class CacheManager:
    """Thread-safe 인메모리 캐시 매니저."""

    def __init__(self):
        self._lock = threading.RLock()
        self._session_cache: Dict[str, Dict[str, Any]] = {}
        self._lore_cache: Dict[str, str] = {}
        self._lore_original_cache: Dict[str, str] = {}
        self._rules_cache: Dict[str, str] = {}

    # =========================================================
    # Session Cache
    # =========================================================

    def get_session(self, channel_id: str) -> Optional[Dict[str, Any]]:
        """세션 캐시에서 수정 가능한 전체 사본(deepcopy) 조회."""
        with self._lock:
            cached = self._session_cache.get(channel_id)
            if cached is not None:
                return copy.deepcopy(cached)
            return None

    def peek_session(self, channel_id: str) -> Optional[Dict[str, Any]]:
        """세션 캐시 읽기 전용 조회 (복사 0 — 호출자는 반환된 dict를 절대 수정하면 안 됨)."""
        with self._lock:
            return self._session_cache.get(channel_id)

    def set_session(self, channel_id: str, data: Dict[str, Any]) -> None:
        """세션 데이터를 캐시에 저장 (deepcopy 스냅샷으로 통째 교체)."""
        with self._lock:
            self._session_cache[channel_id] = copy.deepcopy(data)
            logger.debug(f"[Cache] 세션 캐시 업데이트: {channel_id}")

    # =========================================================
    # Lore / Lore Original / Rules Cache (불변 str)
    # =========================================================

    def get_lore(self, channel_id: str) -> Optional[str]:
        with self._lock:
            return self._lore_cache.get(channel_id)

    def set_lore(self, channel_id: str, text: str) -> None:
        with self._lock:
            self._lore_cache[channel_id] = text

    def get_lore_original(self, channel_id: str) -> Optional[str]:
        with self._lock:
            return self._lore_original_cache.get(channel_id)

    def set_lore_original(self, channel_id: str, text: str) -> None:
        with self._lock:
            self._lore_original_cache[channel_id] = text

    def get_rules(self, channel_id: str) -> Optional[str]:
        with self._lock:
            return self._rules_cache.get(channel_id)

    def set_rules(self, channel_id: str, text: str) -> None:
        with self._lock:
            self._rules_cache[channel_id] = text

    def invalidate_rules(self, channel_id: str) -> None:
        with self._lock:
            self._rules_cache.pop(channel_id, None)

    # =========================================================
    # Bulk Invalidation
    # =========================================================

    def invalidate_all(self, channel_id: str) -> None:
        """특정 채널의 모든 인메모리 캐시 무효화."""
        with self._lock:
            self._session_cache.pop(channel_id, None)
            self._lore_cache.pop(channel_id, None)
            self._lore_original_cache.pop(channel_id, None)
            self._rules_cache.pop(channel_id, None)
            logger.debug(f"[Cache] 전체 캐시 무효화: {channel_id}")


# 싱글톤 인스턴스
cache = CacheManager()
