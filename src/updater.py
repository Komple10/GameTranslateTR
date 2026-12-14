"""GitHub tabanlı otomatik güncelleme denetleyici ve güvenli uygulayıcı.

Özellikler:
- Hem GitHub Releases (v2.5.0 + ekli .zip / otomatik zipball) hem de doğrudan 'main' dalındaki
  src/version.py dosyasını destekler (yeni başlayanlar için sıfır sürtünme!).
- Güncelleme uygularken kullanıcının kişisel dosyalarını ASLA silmez veya ezmez:
  config.json (API anahtarları), glossary.json, translation_cache.db, .venv/, models/.
- Zip-Slip yol güvenliği kontrolü yapar ve requirements.txt değiştiyse bağımlılıkları
  (mevcut GPU DirectML paketini koruyarak) otomatik günceller.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Tuple

from .version import APP_VERSION, is_newer_version

logger = logging.getLogger(__name__)

# Kullanıcının kişisel ayar, önbellek ve sanal ortam dosyaları güncellemede ASLA ezilmez
PROTECTED_TOP_NAMES = {
    ".venv",
    ".git",
    "__pycache__",
    "models",
    "config.json",
    "glossary.json",
    "translation_cache.db",
    "translation_cache.db-shm",
    "translation_cache.db-wal",
    "crash_log.txt",
}

_RE_VERSION_ASSIGN = re.compile(r'APP_VERSION\s*=\s*["\']([^"\']+)["\']')


@dataclass
class UpdateInfo:
    available: bool
    current_version: str
    latest_version: str
    download_url: str = ""
    release_notes: str = ""
    html_url: str = ""
    source: str = ""
    error: str = ""


def normalize_repo_slug(repo_input: str) -> str:
    """'user/repo', 'https://github.com/user/repo' veya '.git' URL'lerini 'user/repo' biçimine getirir."""
    raw = (repo_input or "").strip()
    if not raw:
        return ""
    raw = re.sub(r"^https?://(?:www\.)?github\.com/", "", raw, flags=re.IGNORECASE)
    raw = raw.strip("/")
    if raw.endswith(".git"):
        raw = raw[:-4]
    parts = [p for p in raw.split("/") if p]
    if len(parts) < 2:
        return ""
    owner, repo = parts[0], parts[1]
    if not re.match(r"^[A-Za-z0-9_.\-]+$", owner) or not re.match(r"^[A-Za-z0-9_.\-]+$", repo):
        return ""
    return f"{owner}/{repo}"


def _http_get_bytes(url: str, timeout: float = 10.0) -> Tuple[int, bytes]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"GameTranslateTR/{APP_VERSION}",
            "Accept": "application/vnd.github+json, */*",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()
    except Exception as exc:
        raise RuntimeError(f"Bağlantı hatası: {exc}") from exc


def check_for_updates(
    github_repo: str,
    current_version: str = APP_VERSION,
    timeout: float = 7.0,
) -> UpdateInfo:
    """GitHub Releases veya main dalı üzerinden daha yeni bir sürüm olup olmadığını denetler."""
    slug = normalize_repo_slug(github_repo)
    if not slug:
        return UpdateInfo(
            available=False,
            current_version=current_version,
            latest_version=current_version,
            error="GitHub depo adresi geçersiz (örn: kullaniciadi/GameTranslateTR).",
        )

    # 1. Yöntem: GitHub Releases (/releases/latest)
    rel_url = f"https://api.github.com/repos/{slug}/releases/latest"
    try:
        status, body = _http_get_bytes(rel_url, timeout=timeout)
    except Exception as exc:
        return UpdateInfo(
            available=False,
            current_version=current_version,
            latest_version=current_version,
            error=str(exc),
        )

    if status == 200:
        try:
            data = json.loads(body.decode("utf-8"))
        except Exception as exc:
            return UpdateInfo(
                available=False,
                current_version=current_version,
                latest_version=current_version,
                error=f"GitHub yanıtı çözümlenemedi: {exc}",
            )

        tag = str(data.get("tag_name") or data.get("name") or "").strip()
        latest = tag.lstrip("vV") or current_version
        notes = str(data.get("body") or "").strip()
        html_url = str(data.get("html_url") or f"https://github.com/{slug}/releases").strip()

        # Önce Release'e eklenmiş .zip dosyasını tercih et; yoksa otomatik kaynak zipball'ını kullan
        download_url = ""
        for asset in data.get("assets", []) or []:
            aname = str(asset.get("name") or "").lower()
            aurl = str(asset.get("browser_download_url") or "").strip()
            if aname.endswith(".zip") and aurl:
                download_url = aurl
                break
        if not download_url:
            download_url = str(data.get("zipball_url") or "").strip()

        avail = is_newer_version(latest, current_version) and bool(download_url)
        return UpdateInfo(
            available=avail,
            current_version=current_version,
            latest_version=latest,
            download_url=download_url,
            release_notes=notes,
            html_url=html_url,
            source="GitHub Release",
        )

    # 2. Yöntem: Henüz Release açılmadıysa (HTTP 404), doğrudan main/master dalındaki src/version.py dosyasını kontrol et
    if status == 404:
        for branch in ("main", "master"):
            for rel_path in ("src/version.py", "GameTranslateTR/src/version.py"):
                raw_url = f"https://raw.githubusercontent.com/{slug}/{branch}/{rel_path}"
                try:
                    st2, b2 = _http_get_bytes(raw_url, timeout=timeout)
                except Exception:
                    continue
                if st2 == 200:
                    m = _RE_VERSION_ASSIGN.search(b2.decode("utf-8", errors="ignore"))
                    if m:
                        latest = m.group(1).strip().lstrip("vV")
                        zip_url = f"https://github.com/{slug}/archive/refs/heads/{branch}.zip"
                        return UpdateInfo(
                            available=is_newer_version(latest, current_version),
                            current_version=current_version,
                            latest_version=latest,
                            download_url=zip_url,
                            release_notes=f"GitHub '{branch}' dalında v{latest} sürümü hazır.",
                            html_url=f"https://github.com/{slug}",
                            source=f"GitHub ({branch})",
                        )
        return UpdateInfo(
            available=False,
            current_version=current_version,
            latest_version=current_version,
            error=f"'{slug}' deposu bulunamadı veya herkese açık (Public) değil.",
        )

    if status == 403:
        return UpdateInfo(
            available=False,
            current_version=current_version,
            latest_version=current_version,
            error="GitHub API hız sınırına ulaşıldı; birkaç dakika sonra tekrar deneyin.",
        )

    return UpdateInfo(
        available=False,
        current_version=current_version,
        latest_version=current_version,
        error=f"GitHub güncelleme kontrolü başarısız (HTTP {status}).",
    )


def _detect_zip_root_prefix(names: list[str]) -> str:
    """ZIP içindeki gerçek uygulama kök önekini ('main.py' bulunan dizini) otomatik algılar.

    Desteklenen ZIP yapıları:
    - main.py (düz kök)
    - GameTranslateTR/main.py
    - kullanici-GameTranslateTR-a1b2c3/main.py (GitHub zipball)
    - kullanici-GameTranslateTR-a1b2c3/GameTranslateTR/main.py
    """
    candidates = []
    for n in names:
        norm = n.replace("\\", "/").lstrip("/")
        if norm == "main.py" or norm.endswith("/main.py"):
            prefix = norm[: -len("main.py")]
            candidates.append(prefix)
    if not candidates:
        raise ValueError("İndirilen güncelleme paketi geçerli bir GameTranslateTR arşivi değil (main.py yok).")
    # En sığ (kısa) yolu seç
    candidates.sort(key=len)
    return candidates[0]


def _sha256_file(path: Path) -> str:
    if not path.exists():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def apply_update_from_zip(
    zip_bytes: bytes,
    install_dir: Path,
) -> Tuple[int, bool]:
    """İndirilen ZIP içindeki kod dosyalarını kişisel ayarlara dokunmadan kurulum klasörüne uygular.

    Döndürür: (guncellenen_dosya_sayisi, requirements_degisti_mi)
    """
    install_root = install_dir.resolve()
    req_file = install_root / "requirements.txt"
    old_req_hash = _sha256_file(req_file)

    updated_count = 0
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        prefix = _detect_zip_root_prefix(zf.namelist())

        for info in zf.infolist():
            if info.is_dir():
                continue
            raw_name = info.filename.replace("\\", "/").lstrip("/")
            if prefix and not raw_name.startswith(prefix):
                continue
            rel_str = raw_name[len(prefix) :].lstrip("/")
            if not rel_str:
                continue

            rel_parts = Path(rel_str).parts
            if not rel_parts or ".." in rel_parts:
                continue
            top_name = rel_parts[0]
            if top_name in PROTECTED_TOP_NAMES or rel_str.endswith((".pyc", ".pyo", ".db", ".log")):
                continue

            dest = (install_root / Path(*rel_parts)).resolve()
            # Zip-Slip koruması: hedef mutlaka install_root içinde kalmalı
            try:
                dest.relative_to(install_root)
            except ValueError:
                continue

            dest.parent.mkdir(parents=True, exist_ok=True)
            data = zf.read(info)
            dest.write_bytes(data)
            updated_count += 1

    new_req_hash = _sha256_file(req_file)
    reqs_changed = bool(new_req_hash and new_req_hash != old_req_hash)
    return updated_count, reqs_changed


def sync_requirements_after_update(install_dir: Path) -> None:
    """requirements.txt değiştiyse mevcut .venv bağımlılıklarını (GPU DirectML'i bozmadan) günceller."""
    req_file = install_dir / "requirements.txt"
    if not req_file.exists():
        return
    py_exe = install_dir / ".venv" / "Scripts" / "python.exe"
    if not py_exe.exists():
        py_exe = Path(sys.executable)

    # Kullanıcıda onnxruntime-directml kuruluysa pip'in bunu düz CPU sürümüne döndürmemesi için kontrol et
    has_dml = False
    try:
        chk = subprocess.run(
            [str(py_exe), "-c", "import onnxruntime as o; assert 'DmlExecutionProvider' in o.get_available_providers()"],
            capture_output=True,
            timeout=15,
        )
        has_dml = chk.returncode == 0
    except Exception:
        has_dml = False

    try:
        subprocess.run(
            [str(py_exe), "-m", "pip", "install", "-q", "-r", str(req_file)],
            cwd=str(install_dir),
            capture_output=True,
            timeout=180,
        )
        if has_dml:
            subprocess.run(
                [str(py_exe), "-m", "pip", "uninstall", "-y", "onnxruntime"],
                capture_output=True,
                timeout=60,
            )
            subprocess.run(
                [str(py_exe), "-m", "pip", "install", "-q", "onnxruntime-directml"],
                capture_output=True,
                timeout=180,
            )
    except Exception as exc:
        logger.warning("Güncelleme sonrası bağımlılık senkronizasyonu atlandı: %s", exc)


def download_and_apply_update(
    download_url: str,
    install_dir: Path,
    timeout: float = 45.0,
) -> Tuple[int, bool]:
    """Uzak ZIP paketini indirir, uygular ve gerekiyorsa bağımlılıkları senkronize eder."""
    status, zip_bytes = _http_get_bytes(download_url, timeout=timeout)
    if status != 200 or not zip_bytes:
        raise RuntimeError(f"Güncelleme paketi indirilemedi (HTTP {status}).")

    updated_count, reqs_changed = apply_update_from_zip(zip_bytes, install_dir)
    if updated_count == 0:
        raise RuntimeError("Güncelleme paketinde uygulanacak dosya bulunamadı.")
    if reqs_changed:
        sync_requirements_after_update(install_dir)
    return updated_count, reqs_changed
