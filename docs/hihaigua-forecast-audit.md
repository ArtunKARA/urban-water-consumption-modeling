# hihAigua tahmin deneyi: derin doğrulama ve kapsam

5 Kasım 2026. [İlk deneyin](hihaigua-forecast-reference.md) dondurulmuş modelleri,
özellikleri ve raporları yeniden denetlendi. Model veya hiperparametre seçimi
yapılmadı; önceki tahminler ve koşum manifesti değişmedi. Denetim çıktıları
`var/audits/counter-forecast/<audit-id>/` altında ayrı tutulur.

## Güçlendirilen kod

- `CounterHistory` artık **birimin açıkça verilmesini zorunlu kılıyor**. `m3`
  ve `L` destekleniyor; litreli endeks yanlışlıkla 1.000 ile çarpılmaz. Kaynak
  manifestindeki doğrulanmış birim deney ve denetim çağrılarına aktarılıyor.
- Negatif, kesirli ve boolean gecikmeler reddediliyor. Tahmin anı UTC ve
  offset bilgili olmak zorunda. Zaman değişmezleri `assert` yerine açık hata
  veriyor; Python optimizasyonuyla kapanmıyor.
- Tekrarlı/boş örnek kimliği reddediliyor. Sayaç okuyucusu mikrosaniyeleri
  koruyor; Python datetime'ın temsil edemediği daha ince zamanları sessizce
  yuvarlamıyor. Önceki okuyucu da kayıplı dönüşümü reddediyordu; şimdi mikro-
  saniyeli sağlayıcı kayıtları destekleniyor.
- JSON dışlama tarihlerinin metin, Parquet tarihlerinin date32 olması ortak
  anahtarda normalize ediliyor. Aynı hane/gün iki ayrı kimlik sayılmıyor.

## Gerçek koşumda doğrulananlar

| Kontrol | Sonuç |
|---|---:|
| Ham sayaçtan yeniden üretilip eşleşen özellik örneği | 26.556 |
| Yeniden doğrulanan geçmiş-yetersizliği dışlaması | 2.644 |
| Kaynak envanteriyle tamamı muhasebeleştirilen aday | 29.200 |
| Örnek/fit/yöntem bağı doğrulanan tahmin | 31.728 |
| Yeniden hesaplanan rapor | 3 |
| Yeniden yüklenip tahmini karşılaştırılan model | 64 |
| Kayıtlı tahminle en büyük yeniden yükleme farkı | **0 L** |

Dosya hash'i kontrolü tek başına yeterli sayılmadı. Tahminlerin örnek metadata'sı
ve hedefi, eğitim satırları/haneleri, etiket erişim zamanı, fit başlangıcı,
bütün yöntem/kapsam kombinasyonları ve eksik/tekrarlı tahminler denetleniyor.
Haftalık/geçmiş tabanı da kayıttaki erişilebilir geçmişten hesaplanan değerle eşleşmeli.
Hiç tahmin üretilemeyen bir hane/gün kapsam tablosundan kaybolamaz.

Model yeniden yükleme öncesinde dosyanın doğrulanmış koşumda bulunması ve hash'i
kontrol edilir. Kütüphane sürümü, estimator tipi, parametreler, özellik sırası,
fit kimliği ve protokol bağlantısı da denetlenir. Yeniden yükleme sırasında
model eğitilmez. Joblib dosyaları çalıştırılabilir Python nesneleri içerdiği için
bu adım yalnız bilinen yerel koşumda açık `--replay-models` seçeneğiyle yapılır.
Seçenek olmadan semantik denetim model dosyalarını çalıştırmaz.

Genel, hane ve 18:00/23:00 eşlenmiş raporlar tahminlerden yeniden hesaplanır.
Denetim bitiminde özgün koşumun bütün hash'leri tekrar kontrol edilir.
Yeni kodun hash'leri ayrı denetim manifestindedir; eski modelin bu yeni kodla
eğitildiği iddia edilmez. Yeni okuyucu/özellik kodunun eski kaynak verisiyle aynı
özellikleri verdiği ayrıca sınanmıştır.

## Ortalamanın yanında görülenler

Sıfır gecikmeli **23:00 UTC zaman testinde**, aşağıdaki ölçüler yalnız kayıtlı
tek değerli hedef alt kümesine aittir:

| Bileşen / yöntem | Toplu MAE | Hanelere eşit ağırlıkla MAE | Mutlak hatanın %90 yüzdeliği |
|---|---:|---:|---:|
| Soğuk / yalnız geçmiş | 50,00 L | 49,59 L | 113,04 L |
| Soğuk / gün içi ekli | 46,28 L | 45,98 L | 99,18 L |
| Sıcak / yalnız geçmiş | 38,70 L | 38,48 L | 82,87 L |
| Sıcak / gün içi ekli | 37,85 L | 37,86 L | 83,54 L |

Hane ağırlıklı MAE, her hanenin MAE'sinin eşit ağırlıklı ortalamasıdır. Daha çok
günü bulunan haneler bu ölçüyü orantısız biçimde belirlemez. Karşılaştırmalar
aynı hane/hedef günler üzerinde yapılır; eşleşmeyen örnekler ayrıca sayılır.

Gün içi veri eklemek soğuk suda **9 hanenin**, sıcak suda **6 hanenin** MAE'sini
azalttı. Kalan 1 ve 4 hanede MAE arttı. Eğitim dışında tutulan iki haneli ayrı
deneyde soğukta iki hane de iyileşti; sıcakta biri iyileşti, biri kötüleşti.
Sıcak suda genel MAE azalırken yüksek hata yüzdeliği biraz arttı. Bu nedenle
ortalama, hane sonuçları ve yüksek hatalar birlikte incelenmeli.

Bunlar betimsel sonuçlardır; nüfus düzeyinde anlamlılık, belirsizlik aralığı
veya saha başarısı iddiası taşımaz. Aylık hata, fazla/eksik tahmin yönü ve
0/15 dakika senaryolarının eşlenmiş farkları da `diagnostics.json` içinde bulunur.
Bu tanılar aynı tüketilmiş test üzerinde yeni bir model seçmek için kullanılmadı.

## H01 neden kapsam dışında kaldı?

28 günlük geçmişte en az 14 tek değerli gün kuralı aynen korundu:

- 1 Kasım hedefi için H01'in kullanılan 28 geçmiş gününün tamamı çözümsüzdü.
- 5 Aralık hedefinde 13 tek değerli, 2 aralıklı ve 13 çözümsüz geçmiş gün vardı.
- 6 Aralık hedefinde tek değerli gün sayısı 14'e ulaştı ve tahmin yeniden üretilebildi.

Bu durum iki su bileşeninde de aynıydı. Kasım'ın 30 günü ve Aralık'ın ilk 5 günü
kapsam dışında kaldı. Eksik geçmiş sıfır doldurulmadı, aralıklı hedefler tek sayıya
çevrilmedi. Yeni renkli kapsam grafiği hane/ay bazında tahmin üretilebilen aday
oranını gösterir; renkler model doğruluğunu temsil etmez.

## Çalıştırma ve sonuçlara erişim

```powershell
# Model nesnelerini çalıştırmadan semantik ve rapor denetimi
.\.venv\Scripts\python.exe scripts/audit_hihaigua_forecast.py

# Bilinen yerel modelleri yükle; ham kayıttan özellikleri de yeniden üret
.\.venv\Scripts\python.exe scripts/audit_hihaigua_forecast.py --replay-models --rebuild-features
```

`--run <dizin>` ile belirli bir eski koşum seçilebilir. Varsayılan, son başarılı
deneyin hash'i doğrulanmış pointer'ıdır. Denetim başarısızsa güncel denetim kaydı
yenilenmez. Özgün modeller ve tahminler yeniden yazılmaz.

- [Denetim manifesti](../research/experiments/results/hihaigua-utc-daily-audit.v1.json).
- [Kapsam ve tanı notebook'u](../notebooks/08_hihaigua_forecast_audit.ipynb).
- [Test ve notebook doğrulama kaydı](../research/experiments/results/hihaigua-utc-daily-audit-validation.v1.json).
- `counter_audit.py`: semantik bağlar, kapsam, kaynak özellikleri ve model tekrarı.
- `counter_diagnostics.py`: hane/ay hata dağılımları ve eşlenmiş karşılaştırmalar.

Güncel tam pakette **381 test geçti, atlanan test yok**. Notebook'un dört kod
hücresi hatasız yürütüldü; kapsam grafiği görsel olarak kontrol edildi. Statik
kontroller, biçim denetimi ve Git boşluk denetimi temizdir.

Canlı veri erişimi, GMT+1/yerel takvim uzlaştırması, gerçek saha teslim gecikmesi,
kalibrasyon doğruluğu ve İSU'ya genelleme bu denetimle doğrulanmış değildir.
