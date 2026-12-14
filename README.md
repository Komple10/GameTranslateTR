# GameTranslateTR — Gerçek Zamanlı Tam Ekran PC Oyun Çevirmeni

İngilizce PC oyunlarını **en düşük gecikmeyle** ve **tüm ekranı anlık olarak** Türkçeye çeviren masaüstü uygulaması. Ekrandaki menü, envanter, ipucu ve alt yazıların doğrudan üstüne tıklama geçirgen (click-through) şeffaf Türkçe katman çizer.

## Öne Çıkan Özellikler

- **Sürekli Tam Ekran Yerinde Çeviri**: Ekrandaki tüm İngilizce metinleri sürekli izler ve doğrudan yerlerinde Türkçe olarak gösterir.
- **Sıfır Titreme & Kendi Kendini Okuma Koruması**: Windows 10 (2004+) ve Windows 11'de `WDA_EXCLUDEFROMCAPTURE` donanım bayrağını kullanır; siz Türkçe çeviriyi görürken ekran yakalama motoru yalnızca alttaki orijinal İngilizce oyunu görür.
- **Tıklama Geçirgen (Click-Through)**: Fare tıklamaları ve klavye girişleri doğrudan oyuna gider, odak çalmaz.
- **Ultra Düşük Gecikme Mimarisi**:
  - **Ekran Yakalama**: Windows'ta GPU hızlandırmalı `dxcam` (DXGI, ~2–5 ms), yedek olarak `mss`.
  - **Hızlı Kare Değişim Algılama (<1 ms)**: Ekranda piksel değişimi yoksa OCR ve API çağrısı yapılmaz.
  - **Çift Yerel AI OCR Motoru**:
    - **RapidOCR AI (ONNX / PP-OCRv4)**: Stilize oyun fontlarında yüksek doğruluk (~50–100 ms).
    - **Windows OCR (WinRT)**: Windows yerleşik motoruyla en düşük gecikme (~25–45 ms).
  - **Akıllı Paragraf/Alt Yazı Birleştirici**: Çok satırlı alt yazıları DeepL'e göndermeden önce tek cümle olarak birleştirir; böylece Türkçe söz dizimi bozulmaz.
- **DeepL API (Free & Pro Otomatik Algılama)**:
  - Kalıcı HTTP Keep-Alive bağlantı havuzu ve tek istekte toplu (batch) çeviri.
  - `:fx` ile biten ücretsiz DeepL anahtarlarını otomatik tanır, canlı kalan kota çubuğu sunar.
- **Otomatik Ücretsiz Yedek Çeviri**: DeepL aylık kotanız dolduğunda (HTTP 456), anahtar girilmediğinde veya geçici hata olduğunda oyun kesilmeden otomatik olarak ücretsiz yedek motora geçer.
- **İki Katmanlı Akıllı Önbellek (0 ms Tekrar Çeviri)**: RAM (L1) + kalıcı SQLite (L2) önbellek sayesinde menüler, eşya açıklamaları ve tekrar eden HUD yazıları bir daha API'ye gitmez ve 0 ms'de çevrilir.
- **Oyun Terimleri Sözlüğü & Özel İsim Koruma**: Karakter, şehir, yetenek adları (ör. `Geralt`, `Mana`, `Stamina`) bozulmaz; `Crafting → Zanaat`, `Inventory → Envanter` gibi oyun terimleri tutarlı kalır.

## Kurulum (Windows 10 / 11)

1. Bilgisayarınızda **Python 3.10, 3.11 veya 3.12** kurulu olduğundan emin olun ([python.org](https://www.python.org/downloads/) — kurulumda *"Add Python to PATH"* kutusunu işaretleyin).
2. `GameTranslateTR` klasöründeki **`kurulum_ve_baslat.bat`** dosyasına çift tıklayın.
   - İlk çalıştırmada `.venv` sanal ortamını kurar, gerekli paketleri ve yerel AI OCR modelini indirir ve programı açar.
3. Sonraki kullanımlarda doğrudan **`baslat.bat`** dosyasına çift tıklayarak konsolsuz hızlı başlatabilirsiniz.

## Kullanım Adımları

1. **Oyunu "Borderless / Çerçevesiz Pencere" moduna alın.**
   > Exclusive Fullscreen (Özel Tam Ekran) modunda Windows güvenlik gereği hiçbir şeffaf katmanı oyunun üstünde çizmez. Neredeyse tüm modern oyunlarda *Borderless Windowed* modu vardır ve performans kaybı yok denecek kadar azdır.
2. Kontrol panelindeki **Genel & DeepL** sekmesine DeepL API anahtarınızı yapıştırıp **Kaydet** ve **Bağlantıyı Test Et** butonlarına basın.
   - Ücretsiz DeepL API anahtarı almak için: [DeepL API Free](https://www.deepl.com/pro-api) (Aylık 500.000 karakter ücretsiz).
   - Anahtar girmeseniz bile **Ücretsiz Yedek Motor** ile hemen deneyebilirsiniz.
3. **Çeviriyi Başlat** butonuna tıklayın veya oyun içindeyken **`F8`** tuşuna basın.

## Oyun İçi Kısayol Tuşları

| Tuş | İşlev |
|-----|-------|
| **F8** | Gerçek zamanlı çeviriyi Başlat / Durdur |
| **F9** | Beklemeden ekranı şimdi yeniden tara ve çevir |
| **F10** | Türkçe katmanı anlık Gizle / Göster |

## En Düşük Gecikme İçin Önerilen Ayarlar

- **Hız & Görünüm** sekmesinden:
  - Düz temiz fontlu oyunlarda (strateji, RPG menüleri, görsel romanlar): **Windows OCR (WinRT)** + `80 ms` tarama aralığı.
  - Stilize / gölgeli / fantezi fontlu oyunlarda: **RapidOCR AI** + `100–120 ms` tarama aralığı + `1120 px` veya `1280 px` OCR analiz genişliği.
  - Harf harf akan (daktilo efektli) RPG diyaloglarında DeepL kotasını korumak için **Daktilo Bekleme** değerini `100–150 ms` yapabilirsiniz; en anlık tepki için `0 ms` bırakın.

## Proje Yapısı

- `main.py` — Uygulama giriş noktası (DPI farkındalığı, overlay, pipeline, kısayollar)
- `src/capture.py` — `dxcam` (DXGI) ve `mss` ekran yakalama + arka plan renk örnekleme
- `src/diff.py` — Hızlı kare değişim algılama ve daktilo kararlılık filtresi
- `src/ocr.py` — `RapidOCR AI (ONNX)` ve `Windows WinRT OCR` motorları
- `src/text_merger.py` — Çok satırlı alt yazı/paragraf birleştirici ve HUD/FPS filtresi
- `src/glossary.py` — Özel isim koruma (`<keep>` XML & placeholder) ve oyun sözlüğü
- `src/cache.py` — L1 RAM + L2 SQLite kalıcı önbellek
- `src/translator.py` — DeepL API v2 (batch + keep-alive) ve otomatik ücretsiz yedek motor
- `src/pipeline.py` — Çok iş parçacıklı gerçek zamanlı çeviri orkestratörü
- `src/overlay.py` — Tıklama geçirgen, sıfır titremeli PyQt6 tam ekran katman
- `src/control_panel.py` — Türkçe kontrol paneli, canlı telemetri, sözlük editörü ve sistem tepsisi
