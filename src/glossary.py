"""Oyun Terimleri Sözlüğü ve Özel İsim Koruma motoru.

İki temel koruma sağlar:
1. `protected_terms`: Çevrilmemesi gereken karakter, şehir, yetenek ve oyun mekaniği adları
   (Örn. Geralt, Novigrad, Mana, Stamina, XP, HP).
   - DeepL için yerleşik XML etiketi (`<keep>...</keep>`) kullanılır.
   - Ücretsiz yedek motorlar için güvenli yer tutucu (placeholder) kullanılır.
2. `custom_translations`: Oyunlara özel sabit çeviriler
   (Örn. "Save Game" -> "Oyunu Kaydet", "Critical Hit" -> "Kritik Vuruş").
   - Tüm metin birebir eşleşirse API çağırmadan 0 ms'de döndürülür!
   - Cümle içinde geçerse çeviri sırasında korunup Türkçe karşılığıyla değiştirilir.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple


class GameGlossary:
    def __init__(
        self,
        protected_terms: Optional[List[str]] = None,
        custom_translations: Optional[Dict[str, str]] = None,
    ) -> None:
        self.protected_terms: List[str] = []
        self.custom_translations: Dict[str, str] = {}
        self._exact_lookup: Dict[str, str] = {}
        self._signature: str = "empty"
        self.update(protected_terms or [], custom_translations or {})

    def update(
        self,
        protected_terms: List[str],
        custom_translations: Dict[str, str],
    ) -> None:
        # Uzun terimleri önce eşleştir ki "Save Game" ifadesi "Save" tarafından bölünmesin
        seen_prot = {}
        for term in protected_terms:
            t = term.strip()
            if t and t.lower() not in seen_prot:
                seen_prot[t.lower()] = t
        self.protected_terms = sorted(seen_prot.values(), key=len, reverse=True)

        cleaned_custom: Dict[str, str] = {}
        for src, dst in custom_translations.items():
            s = src.strip()
            d = dst.strip()
            if s and d:
                cleaned_custom[s] = d
        # Uzun anahtarlar önce
        self.custom_translations = dict(
            sorted(cleaned_custom.items(), key=lambda kv: len(kv[0]), reverse=True)
        )
        self._exact_lookup = {
            k.lower(): v for k, v in self.custom_translations.items()
        }
        self._recompute_signature()

    def _recompute_signature(self) -> None:
        payload = json.dumps(
            {
                "p": self.protected_terms,
                "c": self.custom_translations,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        self._signature = hashlib.md5(payload.encode("utf-8")).hexdigest()[:10]

    @property
    def signature(self) -> str:
        """Sözlük değiştiğinde önbelleğin otomatik yenilenmesi için kısa parmak izi."""
        return self._signature

    def lookup_exact(self, text: str) -> Optional[str]:
        """Metnin tamamı özel çeviri listesinde varsa 0 ms'de doğrudan döndürür."""
        key = re.sub(r"\s+", " ", text.strip()).lower()
        return self._exact_lookup.get(key)

    def _build_replacement_plan(self, text: str) -> List[Tuple[int, int, str]]:
        """Metin içindeki özel çeviri ve korunan terimlerin çakışmayan aralıklarını bulur."""
        candidates: List[Tuple[str, str]] = []
        for src, dst in self.custom_translations.items():
            candidates.append((src, dst))
        for term in self.protected_terms:
            candidates.append((term, term))

        if not candidates:
            return []

        # En uzun kalıp önce eşleşir; kelime sınırı kontrolüyle yanlış eşleşmeleri önle
        candidates.sort(key=lambda item: len(item[0]), reverse=True)
        occupied = [False] * len(text)
        matches: List[Tuple[int, int, str]] = []

        for src, replacement in candidates:
            pattern = re.compile(
                rf"(?<![A-Za-z0-9_]){re.escape(src)}(?![A-Za-z0-9_])",
                re.IGNORECASE,
            )
            for m in pattern.finditer(text):
                start, end = m.span()
                if any(occupied[start:end]):
                    continue
                for i in range(start, end):
                    occupied[i] = True
                # Korunan terimde orijinal büyük/küçük harfi koru; özel çeviride hedefi kullan
                final_rep = m.group(0) if replacement == src else replacement
                matches.append((start, end, final_rep))

        matches.sort(key=lambda item: item[0])
        return matches

    def prepare_for_deepl_xml(self, text: str) -> Tuple[str, Dict[str, str]]:
        """DeepL XML modu için metni hazırlar:
        - Özel XML karakterlerini kaçırır
        - Korunan / özel çeviri terimlerini <keep>GTTERM_i</keep> içine alır
        """
        matches = self._build_replacement_plan(text)
        if not matches:
            return html.escape(text, quote=False), {}

        parts: List[str] = []
        mapping: Dict[str, str] = {}
        cursor = 0
        for idx, (start, end, replacement) in enumerate(matches):
            if start > cursor:
                parts.append(html.escape(text[cursor:start], quote=False))
            token = f"GTTERM{idx}X"
            mapping[token] = replacement
            parts.append(f"<keep>{token}</keep>")
            cursor = end
        if cursor < len(text):
            parts.append(html.escape(text[cursor:], quote=False))

        return "".join(parts), mapping

    def restore_from_deepl_xml(
        self, translated_xml: str, mapping: Dict[str, str]
    ) -> str:
        """DeepL XML yanıtından <keep> etiketlerini temizler ve gerçek terimleri geri koyar."""
        result = re.sub(r"</?keep>", "", translated_xml)
        for token, replacement in mapping.items():
            result = result.replace(token, replacement)
        return html.unescape(result).strip()

    def prepare_for_plain(self, text: str) -> Tuple[str, Dict[str, str]]:
        """XML desteklemeyen ücretsiz çeviri motorları için güvenli yer tutucular ekler."""
        matches = self._build_replacement_plan(text)
        if not matches:
            return text, {}

        parts: List[str] = []
        mapping: Dict[str, str] = {}
        cursor = 0
        for idx, (start, end, replacement) in enumerate(matches):
            if start > cursor:
                parts.append(text[cursor:start])
            token = f"XGT{idx}ZX"
            mapping[token] = replacement
            parts.append(token)
            cursor = end
        if cursor < len(text):
            parts.append(text[cursor:])

        return "".join(parts), mapping

    def restore_from_plain(self, translated: str, mapping: Dict[str, str]) -> str:
        """Düz metin çeviri motorundan dönen yer tutucuları geri yerine koyar."""
        result = translated
        for token, replacement in mapping.items():
            # Bazı ücretsiz motorlar harf boyutunu değiştirebilir veya boşluk ekleyebilir
            pattern = re.compile(re.escape(token), re.IGNORECASE)
            result = pattern.sub(lambda _: replacement, result)
        return result.strip()

    @classmethod
    def load(
        cls,
        path: str | Path = "glossary.json",
        fallback_default_path: Optional[str | Path] = "default_glossary.json",
    ) -> "GameGlossary":
        target = Path(path)
        if not target.exists() and fallback_default_path:
            default_src = Path(fallback_default_path)
            if default_src.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(
                    default_src.read_text(encoding="utf-8"), encoding="utf-8"
                )
        if not target.exists():
            glossary = cls()
            glossary.save(target)
            return glossary

        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()

        return cls(
            protected_terms=list(data.get("protected_terms", [])),
            custom_translations=dict(data.get("custom_translations", {})),
        )

    def save(self, path: str | Path = "glossary.json") -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "protected_terms": self.protected_terms,
            "custom_translations": self.custom_translations,
        }
        target.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
