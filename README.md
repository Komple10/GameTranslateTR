# GameTranslateTR — Gerçek Zamanlı Tam Ekran PC Oyun Çevirmeni

İngilizce, Japonca ve diğer dillerdeki PC oyunlarını **en düşük gecikmeyle** ve **doğrudan ekran üzerinde** Türkçeye çeviren masaüstü uygulaması. Menü, envanter, eşya açıklaması ve alt yazıların üstüne oyunun kendi rengine ve arka planına uyumlu, tıklama geçirgen (click-through) şeffaf Türkçe katman çizer.

---

## Tek Tıkla Kurulum (Windows 10 / 11)

Hiçbir ek program kurmanıza gerek yoktur — tek dosya her şeyi otomatik halleder:

1. [**Releases**](https://github.com/Komple10/GameTranslateTR/releases/latest) sayfasından güncel **`GameTranslateTR.zip`** dosyasını indirin ve bir klasöre çıkarın.
2. Klasörün içindeki **`TekTikla_Kurulum.bat`** dosyasına çift tıklayın.
   - Bilgisayarda Python 3.12 yoksa resmi **Python 3.12.10** kurucusunu otomatik indirip **`Add Python to PATH`** işaretli şekilde kurar.
   - `.venv` sanal ortamını ve tüm gerekli paketleri otomatik kurar.
   - Ekran kartı destekliyorsa **GPU OCR Hızlandırma (DirectML)** paketini otomatik etkinleştirir.
   - Masaüstüne **`GameTranslateTR`** kısayolu oluşturur ve programı açar.
3. Sonraki kullanımlarda masaüstündeki **`GameTranslateTR`** kısayoluna (veya klasördeki **`baslat.bat`** dosyasına) tıklamanız yeterlidir.

> **Otomatik Güncelleme:** Yeni sürümler çıktığında uygulama açılışta otomatik bildirim gösterir; tek tıkla günceller ve API anahtarlarınız, ayarlarınız ve önbelleğiniz korunur.

---

## Öne Çıkan Özellikler

- **Doğal Oyun Görünümü (Renk & Font Uyumu)**: Eşya açıklamalarındaki orijinal metin renklerini (altın, yeşil, mavi, turuncu, beyaz vb.) otomatik algılar, kenarlıksız şeffaf arka planla oyuna doğal olarak yedirir ve seçilebilir oyun fontları (`Georgia`, `Palatino Linotype`, `Cambria`, `Segoe UI` vb.) sunar.
- **Sıfır Titreme & Tıklama Geçirgen Katman**: Windows 10/11'de `WDA_EXCLUDEFROMCAPTURE` donanım bayrağını kullanır; fare ve klavye girişleri doğrudan oyuna gider, odak çalmaz.
- **Sadece Seçili Alan / Hariç Alan Modları**: İsterseniz tüm ekranı çevirin, isterseniz sadece alt yazı/diyalog kutusunu işaretleyin ya da sohbet penceresini ve gezinen mob isimlerini hariç tutun.
- **GPU Hızlandırmalı Çift OCR Motoru**:
  - **RapidOCR AI (DirectML GPU / ONNX)**: Stilize, gölgeli ve fantezi oyun fontlarında yüksek doğruluk.
  - **Windows OCR (WinRT)**: Yerleşik ultra hızlı motor (Japonca ve Korece oyunlar için ideal).
- **Çoklu Çeviri & Yapay Zeka Motorları**:
  - **DeepL API** (Free/Pro otomatik tanıma + canlı kalan kota çubuğu)
  - **Google Gemini API**, **OpenAI (ChatGPT) API**
  - **Özel OpenAI-Uyumlu API** (Groq, OpenRouter, DeepSeek vb.)
  - **Yerel Yapay Zeka** (Ollama / LM Studio — %100 çevrimdışı ve ücretsiz)
  - **Ücretsiz Yedek Motor** (API anahtarı olmadan veya kota dolduğunda otomatik devreye girer)
- **Çoklu Oyun Dili**: İngilizce (`EN`), Japonca (`JA`), Korece (`KO`), Çince (`ZH`), Almanca (`DE`), Fransızca (`FR`), İspanyolca (`ES`), Rusça (`RU`) ve Otomatik Algılama → Türkçe (`TR`).
- **İki Katmanlı Akıllı Önbellek (0 ms Tekrar Çeviri)**: RAM + SQLite önbellek sayesinde daha önce görülen menüler ve metinler anında 0 ms'de çevrilir, API kotanız korunur.
- **Oyun Terimleri Sözlüğü & Özel İsim Koruma**: Karakter, şehir ve yetenek adları bozulmaz; oyun terimleri tutarlı kalır.

---

## Hızlı Kullanım

1. **Oyunu "Borderless / Çerçevesiz Pencere" moduna alın.**
   > Exclusive Fullscreen (Özel Tam Ekran) modunda Windows güvenlik gereği şeffaf katman çizimine izin vermez; *Borderless Windowed* modu kullanın.
2. Kontrol panelindeki **Genel & Çeviri Motoru** sekmesinden istediğiniz motoru seçin (ör. DeepL API anahtarınızı yapıştırın veya ücretsiz motoru kullanın) ve **Kaydet**'e basın.
3. **Çeviriyi Başlat** butonuna tıklayın veya oyun içindeyken **`F8`** tuşuna basın.

### Japonca Oyunlar İçin Küçük Not
Windows'un yerleşik Japonca OCR motoru için bir kereliğine **Windows Ayarları → Saat ve Dil → Dil ve Bölge → Dil Ekle → Japonca** paketini ekleyip (yalnızca temel dil özellikleri yeterli) programda **Oyun Dili: Japonca** seçmeniz yeterlidir.

---

## Oyun İçi Kısayol Tuşları

| Tuş | İşlev |
|-----|-------|
| **F8** | Gerçek zamanlı çeviriyi Başlat / Durdur |
| **F9** | Beklemeden ekranı şimdi yeniden tara ve çevir |
| **F10** | Türkçe katmanı anlık Gizle / Göster |

---

## Proje Yapısı

- `TekTikla_Kurulum.bat` — Python 3.12 + `.venv` + GPU OCR + masaüstü kısayolu tek tıkla kurulum
- `baslat.bat` — Hızlı, konsolsuz başlatıcı
- `gpu_ocr_hizlandir.bat` — Mevcut kurulumlar için tek tıkla GPU OCR etkinleştirici
- `main.py` — Uygulama giriş noktası (DPI farkındalığı, overlay, pipeline, kısayollar)
- `src/capture.py` — `dxcam` (DXGI) / `mss` ekran yakalama, arka plan ve metin rengi örnekleme
- `src/diff.py` — Kare değişim algılama, daktilo kararlılık ve gezinen mob filtresi
- `src/ocr.py` — GPU hızlandırmalı `RapidOCR AI` ve `Windows WinRT OCR` motorları
- `src/text_merger.py` — Renk/paragraf/ARPG duyarlı satır birleştirici ve HUD filtresi
- `src/translator.py` — DeepL, Gemini, OpenAI, Özel API, Ollama ve Ücretsiz Yedek motorlar
- `src/cache.py` & `src/glossary.py` — L1/L2 önbellek ve oyun terimleri sözlüğü
- `src/overlay.py` & `src/control_panel.py` — Tıklama geçirgen katman ve Türkçe kontrol paneli
- `src/version.py` & `src/updater.py` — GitHub Releases / branch tabanlı otomatik güncelleyici
