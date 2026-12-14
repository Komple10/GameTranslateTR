"""İki katmanlı akıllı çeviri önbelleği:
- L1: Bellek içi LRU önbellek (<0.05 ms — anında menü/UI çevirisi)
- L2: Kalıcı SQLite veritabanı (oyunu kapatıp açtığınızda bile kotadan tekrar yemez)
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from collections import OrderedDict
from difflib import SequenceMatcher
from pathlib import Path
from typing import Optional

_RE_WHITESPACE = re.compile(r"\s+")
_RE_EDGE_NOISE = re.compile(r"^[\s•·|_\-–—]+|[\s•·|_\-–—]+$")
# Unicode harf ve rakamları (İngilizce, Japonca Hiragana/Katakana/Kanji, Korece, Çince, Türkçe) koru
_RE_ALNUM_ONLY = re.compile(r"[\W_]+", re.UNICODE)


def normalize_cache_key(text: str) -> str:
    """Küçük OCR titreşimlerini (ekstra boşluk, kenar noktası, noktalama aralığı) normalize eder."""
    cleaned = _RE_EDGE_NOISE.sub("", text.strip())
    cleaned = _RE_WHITESPACE.sub(" ", cleaned)
    return cleaned.lower()


def fuzzy_text_similarity(a: str, b: str) -> float:
    """İki OCR metni arasındaki harf/rakam benzerliğini (0.0 - 1.0) hesaplar."""
    ca = _RE_ALNUM_ONLY.sub("", a.lower())
    cb = _RE_ALNUM_ONLY.sub("", b.lower())
    if not ca or not cb:
        return 0.0
    if ca == cb:
        return 1.0
    # Uzunluk farkı çok büyükse hızlıca reddet
    if min(len(ca), len(cb)) / max(len(ca), len(cb)) < 0.72:
        return 0.0
    return SequenceMatcher(None, ca, cb).ratio()


class TranslationCache:
    """Thread-safe L1 (RAM) + L2 (SQLite) çeviri önbelleği."""

    def __init__(
        self,
        db_path: str | Path = "translation_cache.db",
        max_memory_items: int = 8000,
    ) -> None:
        self.db_path = Path(db_path)
        self.max_memory_items = max(100, max_memory_items)
        self._lock = threading.RLock()
        self._l1: OrderedDict[str, str] = OrderedDict()
        self._conn: Optional[sqlite3.Connection] = None
        self._init_db()

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(self.db_path), check_same_thread=False, timeout=5.0
        )
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS translations (
                    cache_key TEXT PRIMARY KEY,
                    source_text TEXT NOT NULL,
                    translated_text TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._conn.commit()

    @staticmethod
    def _make_prefix(source_lang: str, target_lang: str, glossary_sig: str = "") -> str:
        return f"{source_lang.upper()}:{target_lang.upper()}:{glossary_sig}:"

    @staticmethod
    def _make_key(
        text: str, source_lang: str, target_lang: str, glossary_sig: str = ""
    ) -> str:
        norm = normalize_cache_key(text)
        return f"{source_lang.upper()}:{target_lang.upper()}:{glossary_sig}:{norm}"

    def get(
        self,
        text: str,
        source_lang: str = "EN",
        target_lang: str = "TR",
        glossary_sig: str = "",
    ) -> Optional[str]:
        prefix = self._make_prefix(source_lang, target_lang, glossary_sig)
        norm = normalize_cache_key(text)
        key = prefix + norm
        with self._lock:
            # 1. L1 Bellek içi tam arama (<0.05 ms)
            val = self._l1.get(key)
            if val is not None:
                self._l1.move_to_end(key)
                return val

            # 2. L2 SQLite tam arama
            if self._conn is not None:
                row = self._conn.execute(
                    "SELECT translated_text FROM translations WHERE cache_key = ?",
                    (key,),
                ).fetchone()
                if row is not None:
                    translated = str(row[0])
                    self._put_l1(key, translated)
                    return translated

            # 3. Yakın eşleşme (1-2 harf OCR titreşimi için son 120 aktif L1 kaydında hızlı kontrol)
            if len(norm) >= 10 and self._l1:
                checked = 0
                for existing_key, existing_val in reversed(self._l1.items()):
                    if not existing_key.startswith(prefix):
                        continue
                    existing_norm = existing_key[len(prefix):]
                    if abs(len(existing_norm) - len(norm)) <= max(3, int(len(norm) * 0.2)):
                        if fuzzy_text_similarity(norm, existing_norm) >= 0.88:
                            self._l1.move_to_end(existing_key)
                            return existing_val
                    checked += 1
                    if checked >= 120:
                        break
        return None

    def put(
        self,
        text: str,
        translated_text: str,
        source_lang: str = "EN",
        target_lang: str = "TR",
        provider: str = "deepl",
        glossary_sig: str = "",
    ) -> None:
        if not text.strip() or not translated_text.strip():
            return
        key = self._make_key(text, source_lang, target_lang, glossary_sig)
        with self._lock:
            self._put_l1(key, translated_text)
            if self._conn is not None:
                self._conn.execute(
                    """
                    INSERT INTO translations (cache_key, source_text, translated_text, provider, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(cache_key) DO UPDATE SET
                        translated_text = excluded.translated_text,
                        provider = excluded.provider,
                        updated_at = excluded.updated_at
                    """,
                    (key, text, translated_text, provider, time.time()),
                )
                self._conn.commit()

    def _put_l1(self, key: str, value: str) -> None:
        self._l1[key] = value
        self._l1.move_to_end(key)
        while len(self._l1) > self.max_memory_items:
            self._l1.popitem(last=False)

    def count(self) -> int:
        with self._lock:
            if self._conn is None:
                return len(self._l1)
            row = self._conn.execute("SELECT COUNT(*) FROM translations").fetchone()
            return int(row[0]) if row else 0

    def clear(self) -> None:
        with self._lock:
            self._l1.clear()
            if self._conn is not None:
                self._conn.execute("DELETE FROM translations")
                self._conn.commit()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None
