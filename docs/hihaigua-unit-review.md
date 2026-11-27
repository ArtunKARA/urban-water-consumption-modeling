# hihAigua: doğrulanmış birim ve litreli günlük sınırlar

Sonraki adım: bu hazırlık üzerinde [sınırlı UTC arşiv tahmin deneyi](hihaigua-forecast-reference.md)
çalıştırıldı. Aşağıdaki kapalı eğitim bayrakları genel hazırlık katmanına aittir;
yeni deneyin çevrim dışı eğitim kapsamı ayrı protokolde tutulur.

5 Kasım 2026. Önceki belirsiz hacim birimi artık çözüldü. Yayınevinin açık
erişimli **kabul edilmiş makalesi**, PDF sayfa 4 / Tablo 2'de `water.volume` ve
`hotWater.volume` için **m³**, endeks adımı için **0,001 m³ = 1 litre** bildiriyor.
Tablo görsel olarak da kontrol edildi. Bu değer kalibrasyon doğruluğu değildir.

[Birincil kaynak](https://www.nature.com/articles/s41597-026-08485-5_reference.pdf):
Graupera-Serra ve diğerleri, Scientific Data, DOI `10.1038/s41597-026-08485-5`.
10 sayfalık kabul metni 3.326.210 bayt;
SHA-256 `824c96322d83653760e2c7c8a8236d15647b2c5d30e2a77ce2a89cac805946b9`.
Sonradan yayımlanacak nihai sürümle sessizce değiştirilmez.

- Yerel PDF: `var/research/hihaigua/v2/evidence/accepted-manuscript.pdf`.
- Kanıt kararı: [hihaigua-publication-evidence.v1.json](../research/reference_data/hihaigua-publication-evidence.v1.json).
- Kaynak birim politikası: [hihaigua-v2.json](../research/reference_data/hihaigua-v2.json).
- Kaynak sürümü: Zenodo 21704780; makalenin atıf verdiği 18456404 kavramsal kaydından
  ayrı olarak ZIP hash'iyle sabitlenir.

## Kaynak arabiriminde değişenler

Kaynak hazırlama her bileşen için `counters.parquet` yanında `counter-readings.csv`,
`registry.json` ve `sources.toml` üretiyor. CSV m³ cinsinden **endeks** taşır;
aralıklı tüketim diye yeniden etiketlenmez. Yerel dosya okuyucusu ve mevcut
`mapped_csv_v1` normalleştiricisi kullanılır. Model koduna yeni kaynak sütunu girmez.

`validate_hihaigua_sources.py` bütün CSV satırlarını ortak normalleştiriciden
geçirir; satır sayısı, akış kimliği, m³, endeks türü, arşiv alım zamanı, checksum
ve mevcut dosya limitlerini denetler. Bu **DB yayını değil**, gerçek dosya ile
yerel arabirim kanıtıdır. Sözleşmeye uyan bir endeks düşüşü hâlâ fiziksel kalite
sorunudur; yapısal kabul temiz tüketim anlamına gelmez.

## Günlük sınırların ayrı dönüşümü

```text
özgün ZIP → hassas endeks Parquet'i → kaynak biriminde günlük sınırlar
                                       ↓ doğrulanmış m³ × 1000
                                  litreli günlük sınırlar
```

`prepare_hihaigua_litre_days.py`, doğrulanmış ve dondurulmuş günlük incelemeyi
okur. Mevcut politika, günlük kaynak manifesti ve yerel kanıt PDF'sinin hash'i
eşleşmek zorundadır. Birim kararı değişmişse eski günlük koşumu doğrudan kullanmaz;
kaynak hazırlama ve günlük inceleme yeniden çalıştırılır.

Kaynak sütunları korunur; `volume_lower_liters`, `volume_upper_liters`,
`bounds_width_liters`, `point_target_liters` eklenir. Çözümsüz değer null kalır,
gerçek kayıtlı sıfır sıfır kalır. Aralıklı günün tek hedefi null'dır; orta değer
atanmaz. Ondalık çarpma yüksek hassasiyetlidir; Parquet yazıp okuyunca bütün
kayıtların eşitliği denetlenir. Önceki koşumların üzerine yazılmaz.

Gerçek koşumda bileşen başına 3.650 gün korundu:

| Bileşen | Kayıtlı tek değer | Alt–üst sınır | Çözümsüz | En geniş sınır |
|---|---:|---:|---:|---:|
| Soğuk su | 3.184 | 168 | 298 | 16 L |
| Sıcak su | 3.310 | 40 | 300 | 9 L |

7.300 bileşen-gün, 7.300 bağımsız hane-gün değildir. Ortak normalleştirici
soğuk suda 723.904 / 723.904, sıcak suda 723.889 / 723.890 kaydı kabul etti;
tek boş değer `invalid_contract` olarak ayrıldı. İki CSV mevcut 256 MiB kaynak
limitinin altında kaldı. DB'ye yazılmadı, model eğitilmedi.

`verify_litre_run()` altı koşum dosyasını, kaynak/kanıt bağlantılarını, satır
sayılarını, kapalı eğitim bayraklarını ve yeniden hesaplanan litre değerlerini
denetler. Checksum güncellenmiş olsa bile yanlış litre ölçeği reddedilir.
325 test geçti; atlanan test yok. 04/05/06 notebook'ları dokuz kod hücresiyle
hatasız çalıştı; yeni örnekler [06 numaralı notebook'ta](../notebooks/06_hihaigua_litre_days.ipynb).

## Değişmeyen araştırma sınırları

Makale ayrı sıcak/soğuk girişlerini ve bağımsız HVAC devresini açıklıyor. Buna
rağmen asenkron endeksler veya günlük aralıklar otomatik toplanmıyor. 20 bileşen
akışı, 10 hanedir. HVAC hacmi evsel su sayılmıyor; laboratuvar etiketleri saha
kaçağı etiketi yapılmıyor.

Makaledeki GMT+1 ifadesi ile mevcut epoch/metin yorumu arasındaki çelişki açık
tutuluyor. UTC takvimi açık bir referanstır; `Europe/Madrid` ve yaz saati
doğrulanmış değildir. `forecast_timezone=null` ve `model_training_allowed=false`.
Gerçek 2026 arşiv alımı, 2025'teki tarihsel erişim zamanı gibi kullanılamaz.

Günlük tek değer yalnız kayıtlı endekste belirlenebilirliği anlatır. Bir litrelik
adımın altındaki fiziksel tüketim, kalibrasyon ve gizli resetler için kesinlik
iddiası yoktur. Yalnız tek değerli günlerle eğitim, gece tüketimi ve hane seçimi
yanlılığı yaratabilir. Sonraki F01 protokolü bu kapsamı ve bilgi zamanını ele almalı.

## Tekrar çalıştırma

Komutlar önceden indirilmiş kaynak ZIP'i ve yukarıdaki yerel konumda bulunan,
hash'i doğrulanmış kabul metni PDF'siyle çalışır. PDF eksikse yayınevinin
yukarıdaki açık erişim bağlantısından indirilmelidir. Kanıt dosyası bulunamaz
veya değişmişse dönüşüm durur. Repo kökünde, sırayla:

```powershell
.\.venv\Scripts\python.exe scripts/run_hihaigua.py --require-canonical
.\.venv\Scripts\python.exe scripts/validate_hihaigua_sources.py
.\.venv\Scripts\python.exe scripts/prepare_hihaigua_days.py
.\.venv\Scripts\python.exe scripts/prepare_hihaigua_litre_days.py
```

Son litre koşumu `var/research/hihaigua/v2/litre-days/latest.json` ile bulunur.
Sayısal sonuçlar [litre koşumu](../research/experiments/results/hihaigua-litre-days-v1.json)
ve [kaynak arabirimi denetiminde](../research/reference_data/hihaigua-source-interface-proof.v1.json).
Eski kütüphane denetimleri tarihsel snapshot'tır; bu ek kanıt önceki birim kararını
günceller, onların dondurulmuş hash'lerini değiştirmez.
