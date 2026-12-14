"""Çeviri motorları:
1. DeepL API (Free & Pro otomatik algılama, kalıcı HTTP Keep-Alive, toplu batch istek, XML sözlük koruması)
2. Google Gemini API (Flash — ultra hızlı JSON toplu çeviri)
3. OpenAI / ChatGPT API (gpt-4o-mini vb.)
4. Özel OpenAI-Uyumlu API (Groq, OpenRouter, DeepSeek, Together vb.)
5. Yerel Yapay Zeka — Ollama / LM Studio (%100 çevrimdışı, ücretsiz, sınırsız)
6. Otomatik Ücretsiz Yedek Motor (Google Translate hızlı uç noktası + MyMemory)
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .cache import TranslationCache
from .config import AppConfig
from .glossary import GameGlossary

logger = logging.getLogger(__name__)

try:
    import httpx
except ImportError:  # pragma: no cover - test ortamında httpx yoksa urllib yedeği çalışır
    httpx = None  # type: ignore


class TranslationError(Exception):
    """Genel çeviri sağlayıcı hatası."""


class QuotaExceededError(TranslationError):
    """API kotası doldu (HTTP 456 / 402)."""


class AuthError(TranslationError):
    """API anahtarı geçersiz veya eksik (HTTP 401 / 403)."""


class RateLimitError(TranslationError):
    """Çok sık istek gönderildi (HTTP 429)."""


_LANG_NAMES = {
    "EN": "English",
    "TR": "Turkish",
    "DE": "German",
    "FR": "French",
    "ES": "Spanish",
    "JA": "Japanese",
    "KO": "Korean",
    "ZH": "Chinese",
    "RU": "Russian",
}


def get_deepl_base_url(api_key: str) -> str:
    """DeepL Free anahtarları ':fx' ile biter; Pro anahtarları doğrudan api.deepl.com kullanır."""
    cleaned = api_key.strip()
    if cleaned.endswith(":fx"):
        return "https://api-free.deepl.com/v2"
    return "https://api.deepl.com/v2"


def build_llm_translation_prompt(source_lang: str, target_lang: str) -> str:
    src_code = (source_lang or "EN").upper()
    dst_code = (target_lang or "TR").upper()
    src_name = (
        "the original game language"
        if src_code == "AUTO"
        else _LANG_NAMES.get(src_code, source_lang)
    )
    dst_name = _LANG_NAMES.get(dst_code, target_lang)
    example = ""
    if dst_code == "TR" and src_code == "JA":
        example = (
            '\nExample:\n'
            'Input: ["勇者よ、この剣を受け取れ。", "HPを50回復する"]\n'
            'Output: ["Ey kahraman, bu kılıcı al.", "50 HP yeniler"]'
        )
    elif dst_code == "TR":
        example = (
            '\nExample:\n'
            'Input: ["Plate-reinforced chainmail of a low-ranking knight.", "Restore 50 XGT0ZX"]\n'
            'Output: ["Düşük rütbeli bir şövalyenin plakayla güçlendirilmiş zincir zırhı.", "50 XGT0ZX yeniler"]'
        )
    return (
        f"You are an expert PC RPG/MMORPG/JRPG game localizer. Translate each item in the input JSON array "
        f"from {src_name} into fluent, natural gaming {dst_name}. "
        f"Rules:\n"
        f"1. Output ONLY a valid JSON array of strings with the EXACT same length and order.\n"
        f"2. Mentally fix minor OCR spacing/typos and translate naturally without leaving source words untranslated.\n"
        f"3. Keep placeholder tokens like XGT0ZX, numbers, keybinds, and symbols intact.\n"
        f"4. Do NOT add explanations, markdown fences, or extra text.{example}"
    )


def parse_llm_batch_response(raw_text: str, expected_count: int) -> List[str]:
    """LLM'den dönen JSON dizisini (veya olası kod bloğunu / nesnesini) güvenli biçimde ayıklar."""
    cleaned = raw_text.strip()
    # Bazı yerel modellerin <think>...</think> bloklarını temizle
    cleaned = re.sub(r"<think>.*?</think>", "", cleaned, flags=re.DOTALL | re.IGNORECASE).strip()

    # Markdown ```json ... ``` kod çitini soy
    fence_match = re.search(r"```(?:json)?\s*(.*?)```", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    candidates = [cleaned]
    bracket_start = cleaned.find("[")
    bracket_end = cleaned.rfind("]")
    if bracket_start != -1 and bracket_end > bracket_start:
        candidates.append(cleaned[bracket_start : bracket_end + 1])

    for cand in candidates:
        try:
            parsed = json.loads(cand)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, list) and len(parsed) == expected_count:
            return [str(x).strip() for x in parsed]
        if isinstance(parsed, dict):
            for val in parsed.values():
                if isinstance(val, list) and len(val) == expected_count:
                    return [str(x).strip() for x in val]

    # Tek metin istendiyse ham çıktıyı temizleyip döndür
    if expected_count == 1 and cleaned:
        return [cleaned.strip('"').strip()]

    # Küçük yerel modeller bazen satır satır dönebilir
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    if len(lines) == expected_count:
        return [re.sub(r"^\d+[\).:\-\s]+", "", ln).strip('"').strip() for ln in lines]

    raise TranslationError(
        f"Yapay zeka yanıtı beklenen {expected_count} öğeli dizi formatında değil."
    )


class _BaseHTTPClient:
    """Kalıcı httpx Keep-Alive havuzu + stdlib urllib yedeği."""

    def __init__(self, timeout: float = 10.0) -> None:
        self.timeout = timeout
        self._client = None
        if httpx is not None:
            self._client = httpx.Client(
                timeout=timeout,
                limits=httpx.Limits(max_keepalive_connections=4, max_connections=8),
                headers={"User-Agent": "GameTranslateTR/1.0"},
            )

    def _http_post_json(self, url: str, headers: dict, payload: dict) -> Tuple[int, str]:
        if self._client is not None:
            try:
                resp = self._client.post(url, headers=headers, json=payload)
            except Exception as exc:
                raise TranslationError(f"Bağlantı hatası: {exc}") from exc
            return resp.status_code, resp.text

        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode("utf-8", errors="ignore")
        except Exception as exc:
            raise TranslationError(f"Bağlantı hatası: {exc}") from exc

    def _http_get_text(self, url: str, headers: Optional[dict] = None) -> Tuple[int, str]:
        hdrs = headers or {}
        if self._client is not None:
            try:
                resp = self._client.get(url, headers=hdrs)
            except Exception as exc:
                raise TranslationError(f"Bağlantı hatası: {exc}") from exc
            return resp.status_code, resp.text

        req = urllib.request.Request(url, headers=hdrs, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.status, r.read().decode("utf-8")
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode("utf-8", errors="ignore")
        except Exception as exc:
            raise TranslationError(f"Bağlantı hatası: {exc}") from exc

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None


class DeepLProvider(_BaseHTTPClient):
    """DeepL REST API v2 istemcisi (kalıcı bağlantı havuzu + tek istekte toplu çeviri)."""

    name = "DeepL API"

    def __init__(self, api_key: str, timeout: float = 6.0) -> None:
        super().__init__(timeout=timeout)
        self.api_key = api_key.strip()
        self.base_url = get_deepl_base_url(self.api_key)

    def update_key(self, api_key: str) -> None:
        self.api_key = api_key.strip()
        self.base_url = get_deepl_base_url(self.api_key)

    def _post_json(self, endpoint: str, payload: dict) -> dict:
        if not self.api_key:
            raise AuthError("DeepL API anahtarı girilmedi.")

        url = f"{self.base_url}{endpoint}"
        headers = {
            "Authorization": f"DeepL-Auth-Key {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        status, body = self._http_post_json(url, headers, payload)

        if status == 403:
            raise AuthError("DeepL API anahtarı geçersiz (HTTP 403).")
        if status == 456:
            raise QuotaExceededError("DeepL aylık karakter kotanız doldu (HTTP 456).")
        if status == 429:
            raise RateLimitError("DeepL hız sınırına ulaşıldı (HTTP 429).")
        if status >= 400:
            raise TranslationError(f"DeepL HTTP {status}: {body[:200]}")

        return json.loads(body)

    def _get_json(self, endpoint: str) -> dict:
        if not self.api_key:
            raise AuthError("DeepL API anahtarı girilmedi.")

        url = f"{self.base_url}{endpoint}"
        headers = {
            "Authorization": f"DeepL-Auth-Key {self.api_key}",
            "Accept": "application/json",
        }
        status, body = self._http_get_text(url, headers)
        if status == 403:
            raise AuthError("DeepL API anahtarı geçersiz (HTTP 403).")
        if status >= 400:
            raise TranslationError(f"DeepL HTTP {status}: {body[:200]}")
        return json.loads(body)

    def translate_batch(
        self,
        texts: List[str],
        source_lang: str = "EN",
        target_lang: str = "TR",
        formality: str = "default",
        use_xml_tags: bool = False,
    ) -> List[str]:
        if not texts:
            return []

        payload: dict = {
            "text": texts,
            "target_lang": target_lang.upper(),
        }
        if source_lang and source_lang.upper() != "AUTO":
            payload["source_lang"] = source_lang.upper()
        if use_xml_tags:
            payload["tag_handling"] = "xml"
            payload["ignore_tags"] = ["keep"]
        if formality and formality != "default" and target_lang.upper() != "TR":
            payload["formality"] = formality

        data = self._post_json("/translate", payload)
        translations = data.get("translations", [])
        if len(translations) != len(texts):
            raise TranslationError("DeepL beklenen sayıda çeviri döndürmedi.")
        return [str(item.get("text", "")) for item in translations]

    def get_usage(self) -> Tuple[int, int]:
        data = self._get_json("/usage")
        return int(data.get("character_count", 0)), int(data.get("character_limit", 0))


class GeminiProvider(_BaseHTTPClient):
    """Google Gemini API (Flash — düşük gecikmeli JSON toplu oyun çevirisi)."""

    name = "Gemini API"

    def __init__(
        self, api_key: str, model: str = "gemini-2.5-flash", timeout: float = 10.0
    ) -> None:
        super().__init__(timeout=timeout)
        self.api_key = api_key.strip()
        self.model = model.strip() or "gemini-2.5-flash"

    def configure(self, api_key: str, model: str) -> None:
        self.api_key = api_key.strip()
        self.model = model.strip() or "gemini-2.5-flash"

    def translate_batch(
        self, texts: List[str], source_lang: str = "EN", target_lang: str = "TR"
    ) -> List[str]:
        if not texts:
            return []
        if not self.api_key:
            raise AuthError("Gemini API anahtarı girilmedi.")

        model_name = self.model.removeprefix("models/")
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{urllib.parse.quote(model_name)}:generateContent"
        )
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.api_key,
        }
        payload = {
            "system_instruction": {
                "parts": [{"text": build_llm_translation_prompt(source_lang, target_lang)}]
            },
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": json.dumps(texts, ensure_ascii=False)}],
                }
            ],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }
        status, body = self._http_post_json(url, headers, payload)
        if status in (401, 403):
            raise AuthError(f"Gemini API anahtarı geçersiz (HTTP {status}).")
        if status == 429:
            raise RateLimitError("Gemini API hız veya kota sınırına ulaşıldı (HTTP 429).")
        if status >= 400:
            raise TranslationError(f"Gemini HTTP {status}: {body[:220]}")

        data = json.loads(body)
        candidates = data.get("candidates", [])
        if not candidates:
            raise TranslationError("Gemini boş yanıt döndürdü.")
        parts = candidates[0].get("content", {}).get("parts", [])
        raw_out = "".join(str(p.get("text", "")) for p in parts).strip()
        return parse_llm_batch_response(raw_out, len(texts))


class OpenAICompatibleProvider(_BaseHTTPClient):
    """OpenAI, Groq, OpenRouter, DeepSeek ve Yerel Yapay Zeka (Ollama / LM Studio) istemcisi."""

    def __init__(
        self,
        label: str,
        base_url: str,
        api_key: str,
        model: str,
        require_api_key: bool = True,
        timeout: float = 15.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.name = label
        self.base_url = base_url.strip().rstrip("/")
        self.api_key = api_key.strip()
        self.model = model.strip()
        self.require_api_key = require_api_key

    def configure(self, base_url: str, api_key: str, model: str) -> None:
        self.base_url = base_url.strip().rstrip("/")
        self.api_key = api_key.strip()
        self.model = model.strip()

    def _chat_endpoint(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def list_models(self) -> List[str]:
        """Yerel Ollama / LM Studio veya OpenAI uyumlu sunucudaki yüklü modelleri listeler."""
        if not self.base_url:
            return []
        headers: dict = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        models: List[str] = []
        # 1. Standart /models uç noktası (OpenAI, Ollama /v1/models, LM Studio /v1/models)
        base = self.base_url.rstrip("/")
        models_url = base if base.endswith("/models") else f"{base}/models"
        try:
            status, body = self._http_get_text(models_url, headers)
            if status == 200:
                parsed = json.loads(body)
                for item in parsed.get("data", []):
                    mid = str(item.get("id", "")).strip()
                    if mid:
                        models.append(mid)
        except Exception:
            pass

        # 2. Ollama yerel /api/tags yedeği
        if not models and "11434" in base:
            root = base.removesuffix("/v1")
            try:
                status, body = self._http_get_text(f"{root}/api/tags")
                if status == 200:
                    parsed = json.loads(body)
                    for item in parsed.get("models", []):
                        mid = str(item.get("name", "")).strip()
                        if mid:
                            models.append(mid)
            except Exception:
                pass

        return sorted(set(models))

    def _request_raw(
        self, texts: List[str], source_lang: str, target_lang: str
    ) -> str:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        est_tokens = max(128, min(1024, sum(len(t) for t in texts) * 3 + 96))
        payload = {
            "model": self.model,
            "temperature": 0.1,
            "max_tokens": est_tokens,
            "messages": [
                {
                    "role": "system",
                    "content": build_llm_translation_prompt(source_lang, target_lang),
                },
                {
                    "role": "user",
                    "content": json.dumps(texts, ensure_ascii=False),
                },
            ],
        }
        status, body = self._http_post_json(self._chat_endpoint(), headers, payload)
        if status in (401, 403):
            raise AuthError(f"{self.name}: API anahtarı geçersiz (HTTP {status}).")
        if status == 402:
            raise QuotaExceededError(f"{self.name}: Bakiye/kota tükendi (HTTP 402).")
        if status == 429:
            raise RateLimitError(f"{self.name}: Hız/kota sınırına ulaşıldı (HTTP 429).")
        if status >= 400:
            raise TranslationError(f"{self.name} HTTP {status}: {body[:220]}")

        data = json.loads(body)
        choices = data.get("choices", [])
        if not choices:
            raise TranslationError(f"{self.name} boş yanıt döndürdü.")
        return str(choices[0].get("message", {}).get("content", "")).strip()

    def translate_batch(
        self, texts: List[str], source_lang: str = "EN", target_lang: str = "TR"
    ) -> List[str]:
        if not texts:
            return []
        if not self.base_url:
            raise TranslationError(f"{self.name}: Sunucu adresi (Base URL) boş.")
        if self.require_api_key and not self.api_key:
            raise AuthError(f"{self.name}: API anahtarı girilmedi.")
        if not self.model:
            raise TranslationError(f"{self.name}: Model adı girilmedi.")

        raw_out = self._request_raw(texts, source_lang, target_lang)
        try:
            return parse_llm_batch_response(raw_out, len(texts))
        except TranslationError:
            # Küçük yerel modeller bazen çoklu dizide eleman sayısını kaçırabilir; tekil kurtarma uygula
            if len(texts) == 1:
                raise
            recovered: List[str] = []
            for item in texts:
                single_raw = self._request_raw([item], source_lang, target_lang)
                recovered.append(parse_llm_batch_response(single_raw, 1)[0])
            return recovered


class FreeFallbackProvider(_BaseHTTPClient):
    """Ücretsiz yedek çeviri motoru (Google Translate hızlı GTX uç noktası + MyMemory)."""

    name = "Ücretsiz Motor (Google)"
    _BATCH_SEP = "\n<<<GTSEP99>>>\n"

    def __init__(self, timeout: float = 5.0) -> None:
        super().__init__(timeout=timeout)

    def _http_get(self, url: str) -> str:
        status, body = self._http_get_text(url, {"User-Agent": "Mozilla/5.0"})
        if status >= 400:
            raise TranslationError(f"Ücretsiz motor HTTP {status}")
        return body

    def _translate_google_single(
        self, text: str, source_lang: str, target_lang: str
    ) -> str:
        sl = "auto" if not source_lang or source_lang.upper() == "AUTO" else source_lang.lower()
        tl = target_lang.lower()
        query = urllib.parse.urlencode(
            {
                "client": "gtx",
                "sl": sl,
                "tl": tl,
                "dt": "t",
                "q": text,
            }
        )
        url = f"https://translate.googleapis.com/translate_a/single?{query}"
        raw = self._http_get(url)
        parsed = json.loads(raw)
        segments = parsed[0] if isinstance(parsed, list) and parsed else []
        return "".join(str(seg[0]) for seg in segments if seg and seg[0] is not None).strip()

    def _translate_mymemory_single(
        self, text: str, source_lang: str, target_lang: str
    ) -> str:
        sl = source_lang.lower() if source_lang else "en"
        tl = target_lang.lower()
        query = urllib.parse.urlencode({"q": text, "langpair": f"{sl}|{tl}"})
        url = f"https://api.mymemory.translated.net/get?{query}"
        raw = self._http_get(url)
        parsed = json.loads(raw)
        return str(parsed.get("responseData", {}).get("translatedText", text)).strip()

    def translate_batch(
        self,
        texts: List[str],
        source_lang: str = "EN",
        target_lang: str = "TR",
    ) -> List[str]:
        if not texts:
            return []

        joined = self._BATCH_SEP.join(texts)
        if len(texts) > 1 and len(joined) < 1800:
            try:
                translated_joined = self._translate_google_single(
                    joined, source_lang, target_lang
                )
                parts = [p.strip() for p in translated_joined.split("<<<GTSEP99>>>")]
                if len(parts) == len(texts):
                    return parts
            except Exception as exc:
                logger.debug("Toplu ücretsiz çeviri bölünemedi, tekil moda geçiliyor: %s", exc)

        results: List[str] = []
        for t in texts:
            try:
                results.append(self._translate_google_single(t, source_lang, target_lang))
            except Exception as exc:
                logger.debug("Google yedek başarısız, MyMemory deneniyor: %s", exc)
                try:
                    results.append(
                        self._translate_mymemory_single(t, source_lang, target_lang)
                    )
                except Exception as exc2:
                    raise TranslationError(f"Ücretsiz yedek motor hatası: {exc2}") from exc2
        return results


@dataclass
class BatchTranslationResult:
    translations: List[str]
    from_cache_flags: List[bool]
    provider_used: str
    status_message: str
    chars_sent: int
    cache_hits: int
    cache_misses: int
    error: str = ""


class TranslationService:
    """Sözlük + İki Katmanlı Önbellek + Seçili AI/Çeviri Motoru + Otomatik Ücretsiz Yedek orkestratörü."""

    def __init__(
        self,
        config: AppConfig,
        cache: TranslationCache,
        glossary: GameGlossary,
        deepl_provider: Optional[DeepLProvider] = None,
        free_provider: Optional[FreeFallbackProvider] = None,
        gemini_provider: Optional[GeminiProvider] = None,
        openai_provider: Optional[OpenAICompatibleProvider] = None,
        custom_provider: Optional[OpenAICompatibleProvider] = None,
        local_provider: Optional[OpenAICompatibleProvider] = None,
    ) -> None:
        self.config = config
        self.cache = cache
        self.glossary = glossary

        self.deepl = deepl_provider or DeepLProvider(config.deepl_api_key)
        self.gemini = gemini_provider or GeminiProvider(
            config.gemini_api_key, config.gemini_model
        )
        self.openai = openai_provider or OpenAICompatibleProvider(
            label="OpenAI API",
            base_url="https://api.openai.com/v1",
            api_key=config.openai_api_key,
            model=config.openai_model,
            require_api_key=True,
            timeout=10.0,
        )
        self.custom_api = custom_provider or OpenAICompatibleProvider(
            label="Özel AI API",
            base_url=config.custom_api_base_url,
            api_key=config.custom_api_key,
            model=config.custom_api_model,
            require_api_key=False,
            timeout=12.0,
        )
        self.local_ai = local_provider or OpenAICompatibleProvider(
            label="Yerel AI (Ollama/LM Studio)",
            base_url=config.local_ai_base_url,
            api_key="",
            model=config.local_ai_model,
            require_api_key=False,
            timeout=20.0,
        )
        self.free = free_provider or FreeFallbackProvider()

        self._quota_exhausted: Dict[str, bool] = {}
        self._cooldown_until: Dict[str, float] = {}
        self.active_provider_label: str = "DeepL API"
        self.status_message: str = "Hazır"

    def _effective_engine(self) -> str:
        if self.config.prefer_free_engine:
            return "free"
        return (self.config.translation_engine or "deepl").lower()

    def refresh_config(self, config: AppConfig) -> None:
        old_cfg = self.config
        self.config = config
        self.deepl.update_key(config.deepl_api_key)
        self.gemini.configure(config.gemini_api_key, config.gemini_model)
        self.openai.configure("https://api.openai.com/v1", config.openai_api_key, config.openai_model)
        self.custom_api.configure(
            config.custom_api_base_url, config.custom_api_key, config.custom_api_model
        )
        self.local_ai.configure(config.local_ai_base_url, "", config.local_ai_model)

        # Anahtar, motor veya model değiştiyse bekleme/kota bayraklarını sıfırla
        if (
            config.deepl_api_key != old_cfg.deepl_api_key
            or config.gemini_api_key != old_cfg.gemini_api_key
            or config.openai_api_key != old_cfg.openai_api_key
            or config.custom_api_key != old_cfg.custom_api_key
            or config.custom_api_base_url != old_cfg.custom_api_base_url
            or config.local_ai_base_url != old_cfg.local_ai_base_url
            or config.local_ai_model != old_cfg.local_ai_model
            or config.translation_engine != old_cfg.translation_engine
        ):
            self._quota_exhausted.clear()
            self._cooldown_until.clear()

    def list_local_ai_models(self) -> List[str]:
        """Yerel Ollama / LM Studio sunucusundaki yüklü modelleri getirir."""
        self.local_ai.configure(self.config.local_ai_base_url, "", self.config.local_ai_model)
        return self.local_ai.list_models()

    def test_deepl_connection(self) -> Tuple[bool, str, int, int]:
        """DeepL bağlantısını ve kalan kotayı test eder."""
        if not self.config.deepl_api_key.strip():
            return False, "DeepL API anahtarı boş.", -1, -1
        try:
            used, limit = self.deepl.get_usage()
            self._quota_exhausted["deepl"] = limit > 0 and used >= limit
            plan = "Free" if self.config.deepl_api_key.strip().endswith(":fx") else "Pro"
            return (
                True,
                f"DeepL {plan} bağlantısı başarılı! Kullanım: {used:,} / {limit:,} karakter",
                used,
                limit,
            )
        except Exception as exc:
            return False, str(exc), -1, -1

    def test_active_engine(self) -> Tuple[bool, str, int, int]:
        """Seçili çeviri motorunu canlı test eder. Döndürür: (basarili, mesaj, used, limit)."""
        eng = self._effective_engine()
        if eng == "deepl":
            return self.test_deepl_connection()

        t0 = time.perf_counter()
        sample_map = {
            "JA": ["新しいゲームを始める"],
            "KO": ["새 게임 시작"],
            "ZH": ["开始新游戏"],
            "DE": ["Neues Spiel starten"],
            "FR": ["Nouvelle partie"],
            "ES": ["Nueva partida"],
            "RU": ["Начать новую игру"],
        }
        sample = sample_map.get(
            (self.config.source_lang or "EN").upper(), ["Press any key to continue"]
        )
        try:
            if eng == "gemini":
                out = self.gemini.translate_batch(sample, self.config.source_lang, self.config.target_lang)
                label = f"Gemini ({self.config.gemini_model})"
            elif eng == "openai":
                out = self.openai.translate_batch(sample, self.config.source_lang, self.config.target_lang)
                label = f"OpenAI ({self.config.openai_model})"
            elif eng == "openai_compatible":
                out = self.custom_api.translate_batch(sample, self.config.source_lang, self.config.target_lang)
                label = f"Özel API ({self.config.custom_api_model})"
            elif eng == "ollama":
                out = self.local_ai.translate_batch(sample, self.config.source_lang, self.config.target_lang)
                label = f"Yerel AI ({self.config.local_ai_model})"
            else:
                out = self.free.translate_batch(sample, self.config.source_lang, self.config.target_lang)
                label = "Ücretsiz Motor"

            ms = (time.perf_counter() - t0) * 1000.0
            return True, f"{label} bağlantısı başarılı! ({ms:.0f} ms)\nÖrnek: {sample[0]} → {out[0]}", -1, -1
        except Exception as exc:
            return False, str(exc), -1, -1

    def _can_try_engine(self, eng: str) -> bool:
        if eng == "free":
            return False
        if self._quota_exhausted.get(eng):
            return False
        if time.monotonic() < self._cooldown_until.get(eng, 0.0):
            return False
        if eng == "deepl":
            return bool(self.config.deepl_api_key.strip())
        if eng == "gemini":
            return bool(self.config.gemini_api_key.strip())
        if eng == "openai":
            return bool(self.config.openai_api_key.strip())
        if eng == "openai_compatible":
            return bool(self.config.custom_api_base_url.strip() and self.config.custom_api_model.strip())
        if eng == "ollama":
            return bool(self.config.local_ai_base_url.strip() and self.config.local_ai_model.strip())
        return False

    def _translate_with_plain_glossary(
        self,
        provider_fn,
        missing_texts: List[str],
        src: str,
        dst: str,
    ) -> List[str]:
        if self.config.enable_glossary:
            prepared_plain: List[str] = []
            mappings_plain: List[Dict[str, str]] = []
            for t in missing_texts:
                pp, mp = self.glossary.prepare_for_plain(t)
                prepared_plain.append(pp)
                mappings_plain.append(mp)
            raw_out = provider_fn(prepared_plain, src, dst)
            return [
                self.glossary.restore_from_plain(out, mp)
                for out, mp in zip(raw_out, mappings_plain)
            ]
        return provider_fn(missing_texts, src, dst)

    def translate_batch(self, texts: List[str]) -> BatchTranslationResult:
        if not texts:
            return BatchTranslationResult(
                translations=[],
                from_cache_flags=[],
                provider_used=self.active_provider_label,
                status_message=self.status_message,
                chars_sent=0,
                cache_hits=0,
                cache_misses=0,
            )

        src = self.config.source_lang
        dst = self.config.target_lang
        glossary_sig = self.glossary.signature if self.config.enable_glossary else "off"

        results: List[Optional[str]] = [None] * len(texts)
        from_cache: List[bool] = [False] * len(texts)
        missing_indices: List[int] = []
        missing_texts: List[str] = []
        hits = 0

        # 1. Sözlük tam eşleşmesi (0 ms) ve Önbellek kontrolü (<0.05 ms)
        for idx, text in enumerate(texts):
            if self.config.enable_glossary:
                exact = self.glossary.lookup_exact(text)
                if exact is not None:
                    results[idx] = exact
                    from_cache[idx] = True
                    hits += 1
                    continue

            if self.config.enable_cache:
                cached = self.cache.get(text, src, dst, glossary_sig)
                if cached is not None:
                    results[idx] = cached
                    from_cache[idx] = True
                    hits += 1
                    continue

            missing_indices.append(idx)
            missing_texts.append(text)

        if not missing_texts:
            return BatchTranslationResult(
                translations=[r or "" for r in results],
                from_cache_flags=from_cache,
                provider_used="Önbellek (0 ms)",
                status_message="Tüm metinler önbellekten geldi",
                chars_sent=0,
                cache_hits=hits,
                cache_misses=0,
            )

        chars_sent = sum(len(t) for t in missing_texts)
        translated_missing: Optional[List[str]] = None
        provider_used = ""
        error_msg = ""
        eng = self._effective_engine()

        # 2. Seçili birincil motoru dene
        if self._can_try_engine(eng):
            try:
                if eng == "deepl":
                    if self.config.enable_glossary:
                        prepared_xml: List[str] = []
                        mappings: List[Dict[str, str]] = []
                        for t in missing_texts:
                            px, mp = self.glossary.prepare_for_deepl_xml(t)
                            prepared_xml.append(px)
                            mappings.append(mp)
                        raw_out = self.deepl.translate_batch(
                            prepared_xml,
                            source_lang=src,
                            target_lang=dst,
                            formality=self.config.deepl_formality,
                            use_xml_tags=True,
                        )
                        translated_missing = [
                            self.glossary.restore_from_deepl_xml(out, mp)
                            for out, mp in zip(raw_out, mappings)
                        ]
                    else:
                        translated_missing = self.deepl.translate_batch(
                            missing_texts,
                            source_lang=src,
                            target_lang=dst,
                            formality=self.config.deepl_formality,
                            use_xml_tags=False,
                        )
                    provider_used = "DeepL API"
                    self.status_message = "DeepL aktif"
                elif eng == "gemini":
                    translated_missing = self._translate_with_plain_glossary(
                        self.gemini.translate_batch, missing_texts, src, dst
                    )
                    provider_used = f"Gemini ({self.config.gemini_model})"
                    self.status_message = "Gemini AI aktif"
                elif eng == "openai":
                    translated_missing = self._translate_with_plain_glossary(
                        self.openai.translate_batch, missing_texts, src, dst
                    )
                    provider_used = f"OpenAI ({self.config.openai_model})"
                    self.status_message = "OpenAI aktif"
                elif eng == "openai_compatible":
                    translated_missing = self._translate_with_plain_glossary(
                        self.custom_api.translate_batch, missing_texts, src, dst
                    )
                    provider_used = f"Özel AI ({self.config.custom_api_model})"
                    self.status_message = "Özel AI API aktif"
                elif eng == "ollama":
                    translated_missing = self._translate_with_plain_glossary(
                        self.local_ai.translate_batch, missing_texts, src, dst
                    )
                    provider_used = f"Yerel AI ({self.config.local_ai_model})"
                    self.status_message = "Yerel Yapay Zeka aktif (Çevrimdışı)"
                self.active_provider_label = provider_used
            except QuotaExceededError as exc:
                self._quota_exhausted[eng] = True
                error_msg = str(exc)
                logger.warning("%s kotası doldu, yedek motora geçiliyor: %s", eng, exc)
            except AuthError as exc:
                self._cooldown_until[eng] = time.monotonic() + 30.0
                error_msg = str(exc)
                logger.warning("%s yetkilendirme hatası: %s", eng, exc)
            except RateLimitError as exc:
                self._cooldown_until[eng] = time.monotonic() + 10.0
                error_msg = str(exc)
                logger.warning("%s hız sınırı, geçici yedek motora geçiliyor: %s", eng, exc)
            except Exception as exc:
                self._cooldown_until[eng] = time.monotonic() + 8.0
                error_msg = str(exc)
                logger.warning("%s geçici hatası: %s", eng, exc)

        # 3. Birincil motor yoksa, 'free' seçiliyse veya hata verdiyse Ücretsiz Yedek motoru kullan
        if translated_missing is None:
            if eng == "free" or self.config.enable_free_fallback:
                try:
                    translated_missing = self._translate_with_plain_glossary(
                        self.free.translate_batch, missing_texts, src, dst
                    )
                    provider_used = "Ücretsiz Yedek"
                    self.active_provider_label = provider_used
                    if eng == "free":
                        self.status_message = "Ücretsiz Motor aktif"
                    elif self._quota_exhausted.get(eng):
                        self.status_message = f"{eng.upper()} kotası doldu → Ücretsiz Yedek aktif"
                    elif not self._can_try_engine(eng) and not error_msg:
                        self.status_message = "API anahtarı/model eksik → Ücretsiz Yedek aktif"
                    else:
                        self.status_message = f"{eng.upper()} hata → Ücretsiz Yedek aktif"
                except Exception as exc:
                    error_msg = f"{error_msg} | Yedek motor hatası: {exc}".strip(" |")
                    translated_missing = list(missing_texts)
                    provider_used = "Çeviri Hatası"
                    self.status_message = "Çeviri yapılamadı"
            else:
                translated_missing = list(missing_texts)
                provider_used = "Hata (Yedek Kapalı)"
                self.status_message = error_msg or "Seçili çeviri motoru yapılandırılmadı"

        # 4. Sonuçları birleştir ve önbelleğe yaz
        for idx, orig, trans in zip(missing_indices, missing_texts, translated_missing):
            results[idx] = trans
            if (
                self.config.enable_cache
                and provider_used not in {"Çeviri Hatası", "Hata (Yedek Kapalı)"}
                and trans.strip()
            ):
                self.cache.put(
                    orig,
                    trans,
                    source_lang=src,
                    target_lang=dst,
                    provider=provider_used,
                    glossary_sig=glossary_sig,
                )

        return BatchTranslationResult(
            translations=[r if r is not None else t for r, t in zip(results, texts)],
            from_cache_flags=from_cache,
            provider_used=provider_used,
            status_message=self.status_message,
            chars_sent=chars_sent if provider_used == "DeepL API" else 0,
            cache_hits=hits,
            cache_misses=len(missing_texts),
            error=error_msg,
        )

    def close(self) -> None:
        self.deepl.close()
        self.gemini.close()
        self.openai.close()
        self.custom_api.close()
        self.local_ai.close()
        self.free.close()
