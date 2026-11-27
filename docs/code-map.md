# Kod haritası

Bu belge bir değişikliğin hangi klasöre ait olduğunu ve o değişikliği nasıl
sınayacağımızı gösterir. Veri şemaları, kurallar ve araştırma protokolleri için
[mimari](architecture.md) ve [deney planı](contracts/model-training-plan.md)
ayrı kaynaklardır.

| Klasör | Sorumluluk |
|---|---|
| `packages/contracts/` | Sisteme giren kaydın türü, alanları ve doğrulaması. |
| `packages/core/` | Kaynak alma, ham dosya, kayıt/kurulum, kuyruk, kalite, hacim özeti ve dondurulmuş veri seti. |
| `packages/simulator/` | Aynı sözleşmeyle örnek veri üretimi; senaryo gerçeği ayrı tutulur. |
| `apps/cli/`, `apps/worker/` | Komut ve çalışma döngüsü. İş kuralları çekirdekte kalır. |
| `packages/research/` | Dondurulmuş girdiden hedef/özellik, model, değerlendirme ve araştırma denetimi. |
| `research/reference_data/` | Açık kaynağın sürümü, birim kararı, kökeni ve kullanım sınırı. |
| `research/experiments/` | Deney protokolleri ve kaydedilmiş sonuç özetleri. |
| `scripts/`, `notebooks/` | Çalıştırma ve inceleme girişleri. Paylaşılan hesap paket içinde yaşar. |
| `var/` | İndirilen ham dosyalar, yerel DB/depo, modeller ve koşumlar; Git dışında. |
| `tests/` | Sözleşme, zaman/kalite kuralları, gerçek DB sınamaları ve deney regresyonları. |

## Çekirdekte ilk bakılacak yerler

- Sağlayıcı biçimi değişiyorsa: `urban_water/sources/` içindeki reader,
  normalizer ve kaynak ayarı. Model içine sağlayıcı sütunu eklenmez.
- Aynı teslimatın tekrar gelmesi, yarıda kalması veya yayınlanması:
  `ingestion.py`, `leases.py`, `storage.py`.
- Sayaç ve hane ilişkisi: `registry.py`, `sources/registration.py`.
- Saat/gün sınırı: `calendar.py`; DB'den gözlenen hacmi çıkarma: `processing.py`.
- Dondurulmuş veri ve kurtarma: `datasets.py`, `backup.py`.
- SHA-256 ve çalışma alanı kökü: `files.py`, `workspace.py`. Bu yardımcılar
  PostgreSQL veya model paketi gerektirmez.

Kaynak arşivi ve günlük sınır hesapları önceki koşumlarda hash ile sabitlenmiştir.
Bu dosyalar değiştiğinde mevcut hash'i geçersiz kılmak yerine yeni hazırlık
koşumu oluşturulur. İlk sürümlerin uyumluluk importları korunur.

## Günlük tahmin kodu

`packages/research/src/urban_water_research/` altında:

| Aranan iş | Dosya |
|---|---|
| Deneyi sırayla çalıştırma | `daily_benchmark.py` (Aalborg), `counter_benchmark.py` (hihAigua) |
| Protokol ve özellikler | `daily_data.py`; `forecast/counter_protocol.py` ve `counter_forecast.py` |
| Hassas sayaç okuma, hedef sınırı ve birim | `counter_io.py`, `counter_days.py`, `counter_day_units.py` |
| Kaynağı koşuma bağlama, adayları ve dışlamaları oluşturma | `forecast/counter_inputs.py` |
| Eğitim bölmeleri, tahmin ve model dosyası | `forecast/daily_fit.py`, `forecast/counter_fit.py` |
| Hata hesabı ve eşlenmiş rapor tabloları | `forecast/metrics.py` |
| Rapor/grafik ve kapsam tablosu | `forecast/daily_reporting.py`, `forecast/counter_reporting.py` |
| Güvenli dosya yazma ve manifest/pointer kontrolü | `forecast/artifacts.py` |
| Kaydedilmiş sayaç koşumunu doğrulama | `forecast/counter_run.py` |
| Kaynaktan yeniden üretim, model tekrarı ve ek hata tanıları | `counter_audit.py`, `counter_diagnostics.py` |

```mermaid
flowchart LR
    A["Doğrulanmış girdi + protokol"] --> B["Özellik, hedef, dışlama"]
    B --> C["Zamana göre eğitim ve tahmin"]
    C --> D["Metrik ve rapor"]
    B --> E["Dondurulmuş koşum"]
    C --> E
    D --> E
    E --> F["Doğrulama ve denetim"]
    E --> G["Notebook"]
    B -. "Aynı özellik üreticisiyle karşılaştır" .-> F
```

Çalıştırıcı sıralamayı belirler. Girdi hazırlığı model eğitmez. Eğitim
görüntü/rapor üretmez. Rapor hazır tahminleri okur; model kurallarını değiştirmez.
Metrik ve dondurulmuş sayaç koşumu okuyucusu model eğitimi veya DB paketini
yüklemeden import edilebilir. Denetim kaydedilmiş tabloları bir kez yükler;
tekrar üretim gerekiyorsa eğitimle aynı aday üreticisini çağırır ve sonuçları
eski koşumla karşılaştırır. Model yükleme açıkça istenen ayrı bir adımdır.

Aalborg'un işlenmiş saatlik serisi ile hihAigua'nın sayaç sınırları ayrı protokol
ve girdi modellerine sahiptir. Ortak hata hesabı ve dosya işlemleri bu farkı
ortadan kaldırmaz. Yeni bir kaynakta önce aynı ölçüm sözleşmesine ve uygun
araştırma girdisine eşleme yapılır.

## Değişiklik yaparken

1. Girdi/çıktı sözleşmesini ve gerçek çalışma örneğini belirle.
2. Değişikliği sorumluluğu olan modüle koy. Başka bir çalıştırıcıdan genel
   yardımcı import etme; gerçekten ortaksa yardımcı modüle taşı.
3. Zaman, kalite veya ölçüm kuralı değişiyorsa sınır durumunu test et. Yalnız
   dosya yerleşimi değişiyorsa aynı girdiden eski/yeni çıktı eşitliğini kontrol et.
4. Protokol, kaynak manifesti, model ve sonuçları dondurulmuş koşumda tut.
   Karşılaştırma koşumunu ayrı dizinde çalıştır; yayımlanmış `latest.json` ve
   sonuç kaydını karşılaştırma için değiştirme.

Mevcut komutlar ve notebook girişleri kullanılmaya devam eder. Sayaç deneyi
Python'dan ayrı bir `output_root` ve `result_path=None` ile çalıştırıldığında
araştırma sonuç indeksini değiştirmez. Aalborg CLI'sında `--output-root` vardır.

6 Kasım 2026 düzenlemesinde hihAigua çalıştırıcısı 539'dan 131, Aalborg
çalıştırıcısı 481'den 162 satıra indi. Aynı girdilerle yeniden çalıştırıldığında
iki deneyin de özellik tabloları, tahminleri, metrikleri, eğitim seçimi,
dışlamaları, model dosyaları ve PNG raporları bayt düzeyinde eşleşti. SVG'lerdeki
fark otomatik kimlikler ve oluşturma metadata'sı ile sınırlıydı. Bu karşılaştırma
yeni bir bilimsel deney veya test başarısı iddiası değildir.

**Doğrulama:** 384 test geçti. Üç mevcut notebook'un 12 hücresi hatasız
çalıştı. Her iki koşumdaki 88 model dosyası aynı hash'i verdi. Önceki sayaç
koşumunun 64 modeli ayrıca yeniden yüklenip tahminleriyle karşılaştırıldı;
en büyük fark 0 L. Dosya karşılaştırmaları ve koşum yolları
[doğrulama kaydında](../research/experiments/results/forecast-refactor-parity.v1.json).
