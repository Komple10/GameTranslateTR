"""GameTranslateTR sürüm bilgisi ve varsayılan GitHub güncelleme deposu."""

from __future__ import annotations

import re
from typing import Tuple

APP_VERSION = "0.4.0"

# Kendi GitHub deponuzu açtıktan sonra buraya "kullaniciadi/GameTranslateTR" yazarsanız
# uygulamayı kuran herkes hiçbir ayar yapmadan güncellemeleri otomatik alır.
DEFAULT_GITHUB_REPO = "Komple10/GameTranslateTR"


def parse_version(version_str: str) -> Tuple[int, ...]:
    """'v2.4.0', '2.4', '2.10.1-beta' gibi sürüm metinlerini karşılaştırılabilir sayı demetine çevirir."""
    cleaned = (version_str or "").strip().lstrip("vV")
    nums = [int(x) for x in re.findall(r"\d+", cleaned)]
    return tuple(nums) if nums else (0,)


def is_newer_version(remote_version: str, current_version: str = APP_VERSION) -> bool:
    """Uzak sürüm mevcut sürümden daha yeniyse True döndürür."""
    r = parse_version(remote_version)
    c = parse_version(current_version)
    max_len = max(len(r), len(c))
    r_pad = r + (0,) * (max_len - len(r))
    c_pad = c + (0,) * (max_len - len(c))
    return r_pad > c_pad
