# Sentetik veri, açık araştırma verisi ve sağlayıcı API'si

Tarih: 4 Kasım 2026. Durum: **Aalborg yıllık kohortu bağlandı; sınırlı ilk günlük
tahmin deneyi çalıştırıldı**. [Çalışan kaynak yolu](source-adapters-usage.md),
[Aalborg aktarımı](aalborg-reference.md), [ilk günlük deney](daily-forecast-reference.md).

4 Kasım genişletmesi: [açık veri kütüphanesinde](public-data-library.md) 56 dosya
indirildi, kaynak bazında Parquet'e hazırlandı ve 51 planlama alanıyla
karşılaştırıldı. Bu aşağıdaki ilk aday taramasından daha güncel kaynak incelemesidir;
HSB birim çelişkisi, CIWS metadata farkları ve yeni kaynakların eğitim kapıları oradadır.

[hihAigua adaptörü](hihaigua-reference.md) bu kütüphaneden 20 su akışını ayrı
hazırlıyor. Ortak CSV kabul/yayın yolu kontrollü fixture ile doğrulandı;
gerçek kaynağın kanonik yayını ve model eğitimi birim/kapsama kararı bekliyor.

Amaç: Önce sentetik veriyle, sonra erişilebilir bir araştırma veri setiyle,
sonunda kurum API'siyle aynı araştırma kodunu çalıştırmak. Kaynak değişimini
bağlantı ve alan eşlemelerinde tutmak; veri anlamındaki farkları görünür kılmak.

## İlk saha tesliminin provası · 26 Kasım 2026

Geliştirme hedefi, ilk kurum teslimi geldiğinde aynı işleme koduyla o teslimden
üretilebilen sonuçları tek koşumda görebilmektir. Hazırlık düzeyini, her teslim
türünün sentetik örneğiyle aşağıdaki kabul koşullarını çalıştırarak izleyeceğiz.

| Teslim | İlk koşumda beklenen çıktı | Provanın kabul koşulu |
|---|---|---|
| Anonim sayaç/kurulum listesi ve kısa ölçüm dosyası | Eşleşen sayaçlar, dönem, kabul ve kalite sayıları, saatlik/günlük gözlenen litre ve atanamayan hacim | Bilinen hacimler bağımsız beklenen değerle eşleşir. Yinelenen dosya toplamı artırmaz. Eksik zaman dilimi, birim veya eşleşme ilgili kayıtta açıklanır. İletim sürekliliği için gerekli gönderim sıklığı yoksa oran bilinmiyor olarak kalır. |
| Aynı ölçümlerin başka sütun adlarıyla veya desteklenen başka taşıma yoluyla teslimi | Aynı gözlem ve kalite sonuçları | Yalnız kaynak eşlemesi veya okuyucu değişir. Eşdeğer girdilerin kanonik olayları ve toplamları karşılaştırılır. Yeni ölçüm anlamı veya biçimi için ayrı adaptör gerekir. |
| Zaman dilimi, kapsaması ve geçmişi tahmine uygun saatlik seri | F01 için hane bazında ertesi gün tahmini, tahmin anı ve kullanılan geçmiş; gerçekleşen hedef geldiğinde hata ölçüleri | İstanbul protokolüne uygun sentetik teslimde 18.00 ve 23.00 ayrı sınanır. Ölçümün modele o anda ulaşmış olması kontrol edilir. Geçmişi yetersiz haneler gerekçesiyle raporlanır. |
| Sonradan gelen hane bağlamı, bölge toplamı veya sayaç referans eğrisi | İlgili analiz için eşleşen kapsam ve kalan eksikler | Her analiz kendi veri önkoşulunu bildirir. Eksik ek dosya, üretilebilen temel tüketim raporunu engellemez. |

İlk geliştirme sırası: mevcut `register → collect → worker → summarize → freeze`
adımlarını tek teslim raporunda birleştir; ardından aynı sentetik paketten alınan
saatlik snapshot'ı saha için tanımlanan F01 protokolüne bağla. Her koşumu veri
seti kimliği, eşleme sürümü ve sonuç konumuyla takip et. Dosya ve HTTP üzerinden
eşdeğer ölçüm teslimi bugün `scripts/prove_source_adapters.py` ile sınanabiliyor.
Tek teslim raporu, kuruma ayrılmış çalışma ortamı ve saha F01 yolu geliştirme işidir.
Aalborg'un arşiv, zaman ve ölçüm varsayımları kendi referans deneyinde korunur.

## Kaynak değişirken modelin gördüğü

Üç giriş yolu aynı ortak yayın katmanında birleşir:

| Giriş | Kaynağa özgü bölüm | Ortak katmana verdiği |
|---|---|---|
| Sentetik üretici | Senaryo, seed, üretici sürümü | Ölçümler ve ayrı bağlam kayıtları; gizli truth ayrı değerlendirme dosyası |
| Açık araştırma veri seti | Sabitlenmiş dosya sürümü ve veri sözlüğüne uygun eşleme | Birimi, zaman aralığı ve ölçüm kapsamı belli gözlemler |
| Kurum API'si | Kimlik doğrulama, sayfalama, tekrar deneme, sağlayıcı eşlemesi | Aynı ortak kayıt aileleri; kaynak ve revizyon kökeni korunur |

Akış: **kaynak → özgün nesne → dönüştürme → ortak doğrulama/yayın →
dondurulmuş veri seti → özellikler → model → çıktı**.
[Adaptör tasarımı](source-adapters.md) katmanların görevlerini tanımlar.

Model doğrudan API çağırmaz, CSV açmaz, sağlayıcı sütun adını bilmez.
Deney, sabitlenmiş veri seti kimliği ve özellik sözleşmesiyle çalışır.
Canlı tahmin ileride aynı özellik üretiminin belirli bir `as_of` anındaki
görünümünü kullanır; eğitim içinde değişen canlı veriye sorgu yapılmaz.

Hazır adaptör ve uyumlu kayıt ailesinde kaynak değişimi ayarla yapılır. Yeni
protokol veya şema için yeni reader/normalizer gerekir. Yeni bir araştırma
değişkeni gerçekten gerekiyorsa özellik sözleşmesi ve deney de değişir.
Dolayısıyla hedef **model kodunda en az değişikliktir**; her farklı veri için
hiç kod yazmama sözü değildir.

## Kodun yerleşimi

Aşağıdaki yerleşimde `sources/` ve örnek kaynak ayarları uygulanmıştır;
araştırma referansları ve geniş simülatör yerleşimi sonraki adımdır:

```text
packages/contracts/                         Sürümlü ortak kayıt türleri
packages/core/src/urban_water/sources/
  config.py                                 Doğrulanmış veri noktaları ve eşleme ayarları
  readers.py                                SourceReader; yerel dosya ve tek HTTP nesnesi
  normalizers.py                            SourceNormalizer; JSONL ve eşlemeli CSV
  registration.py                           Açık hane/sayaç/kurulum kaydı
packages/simulator/                         Senaryo üretimi; model eğitimi içermez
configs/sources/                            Gizli bilgi içermeyen kaynak seçimleri
research/reference_data/                    Kaynak künyeleri, eşlemeler, kalibrasyon profilleri
research/experiments/                        Mevcut deney protokolleri ve koşum tanımları
var/                                        Git dışı özgün dosyalar, snapshot ve sonuçlar
```

İlk aşamada yeni servis, mesaj aracısı veya her kaynağa ayrı Python paketi
gerekmiyor. Mevcut CLI, worker ve PostgreSQL kabul/yayın yolu korunur.
API parolası/token'ı yapılandırma dosyasına veya deney manifestine yazılmaz.

## İlk açık veri adayı ve iki tamamlayıcı kaynak

Kaynaklar 28 Ekim 2026 tarihinde birincil yayıncı kayıtlarından incelendi.
Bir veri setinin bütün araştırma alanlarımızı sağlaması beklenmez.

| Kaynak | Doğrulanan kapsam | Bu proje için önerilen kullanım | Sınırı |
|---|---|---|---|
| [Aalborg Residential Household Dataset, v1](https://zenodo.org/records/15180141) ve [teknik raporu](https://doi.org/10.54337/aau780546283) | Danimarka; 10 konutta yaklaşık bir yıllık saatlik su ve tüketimden elle etiketlenen günlük doluluk; ayrıca 8 binada günlükle kaydedilen saatlik doluluk ve su | **İlk aday:** tüketim geçmişi, gün içi örüntüler, tüketim temelli profil ve ilk tahmin deneyleri; günlükle ölçülen bağlamı ayrı deneyde inceleme | Gelir, bizim anketimiz ve doğrulanmış kaçak etiketleri yerine geçmez. Tüketimden türetilen doluluk bağımsız açıklayıcı gerçek değildir. |
| [HSB Living Lab, v1.1.0](https://zenodo.org/records/22076411) | İsveç; 214 sayaç, 28 daire, 1 L çözünürlük, 10 dakika raporlama; armatür düzeyinde veriler ve veri sözlüğü | İkinci aşamada kullanım türleri ve sentetik kullanım olaylarının dayanaklarını inceleme | 214 sayaç 214 hane değildir. Konut/ortak alan ve alt sayaç sınırları çözülmeden toplanmaz; tam hane tüketimi varsayılmaz. |
| [AMPds2 veri sahibi sayfası](https://makonin.com/ampds/) ve [Scientific Data makalesi](https://doi.org/10.1038/sdata.2016.37) | Kanada; tek ev, iki yıl, bir dakika aralıklarla su/elektrik/gaz; temizleme ve eksik değer doldurma açıklanıyor | Uzun seri okuma, zaman ve yeniden örnekleme için tamamlayıcı karşılaştırma | Tek hane çok haneli profil başarısını kanıtlamaz. Temizlenmiş veri gerçek aktarım arızalarının sıklığını temsil etmez. |

Aalborg ve HSB sabit sürüm kayıtlarının Zenodo API metadata'sında erişim `open`,
lisans `cc-by-4.0` olarak doğrulandı. Kaynak atıfları ve yapılan dönüşümler
üretilen veri seti manifestinde saklanacak. AMPds2'nin yayıncı sayfasında indirme
bağlantısı var; bu incelemede Dataverse web sayfası robot kontrolüne takıldı.
AMPds2 dosyaları ve veri lisansı ayrıca doğrulanmadan içeri alınmış sayılmaz.
HSB'nin eski v1 kaydı yerine v1.1.0 sabitlenmiştir; `latest` çalışma girdisi olmaz.

### İlk adayın dosyalarında yapılan küçük kontrol

Aalborg `final_data.zip` (426.228 bayt) bellekte açıldı; araştırma DB'sine
yüklenmedi. İki CSV'nin başlıkları, kayıt sayıları ve bina başına zaman aralıkları
kontrol edildi:

- `daily_data.csv`: 87.360 satır, 10 bina; bina başına 8.736 benzersiz zaman
  damgası. `water_use_l`, `date_time`, `date`, `occ_01`–`occ_05` alanları var.
  Dosya adındaki `daily`, tüketim satırının günlük olduğu anlamına gelmiyor.
- `hourly_data.csv`: toplam 2.928 satır, 8 bina. Bina başına 168–744 kayıt;
  toplam 122 bina-gün. Sekiz binanın her birinde 122 gün olduğu varsayılmayacak.
  `occupied`, `washing`, `dishwasher` ve su/elektrik alanları var.
- Bu sayım eksiksizlik veya ölçüm doğruluğu onayı değildir. Zaman damgasının
  dönem başını mı sonunu mu gösterdiği, yerel gün tanımı, doldurma işlemleri,
  kod kitabı ve sıfırların anlamı adaptör kabulünden önce çözülecek.

Teknik raporun PDF bağlantısı 403 döndürdü. 4 Kasım'da aynı veri paketindeki
üç işleme script'i seçilerek indirildi ve çalıştırılmadan incelendi. Önceki saati
temsil eden dönem bitişi, öğleden öğlene doluluk günü, interpolasyon ve günlük
minimumun çıkarılması doğrulandı. Tüketimden türetilen doluluk alanları ilk
ölçüm/özellik çıktısına alınmadı. Günlük minimumun gelecekteki saatlerden
etkilenmesi nedeniyle canlı tahmin başarısı ayrıca doğrulanmalıdır.

## Bir sonraki somut teslimat

| Sıra | İş | Tamamlandı diyebilmek için gereken |
|---|---|---|
| 1 | Mevcut JSONL yolunu arabirim arkasına almak; kayıtlı adaptör seçimini eklemek | Aynı dosya için hacim, kalite, revision, tekrar teslimat ve yeniden başlama sonuçları korunmalı; bilinmeyen sürüm açıkça reddedilmeli |
| 2 | Aalborg sözlüğünü doğrulamak ve salt dosya adaptörünü eklemek | Lisans/sürüm/hash, birim, dönem sınırı, bina kapsamı, eksik/doldurulmuş veri raporu ve eşleme kaydı bulunmalı |
| 3 | Küçük bir dondurulmuş tüketim veri seti ve ilk karşılaştırmayı üretmek | Zaman sıralı train/validation/test; mevsimsel naif ve geçmişe dayalı ilk model; veri yeterliliği ve dışlanan örnekler raporlanmalı |
| 4 | Eğitim bölümünden sentetik davranış profili çıkarmak | Saat/gün örüntüsü, sıfır kullanım süreleri, değişkenlik ve bağımlılıklar için gerçek/sentetik karşılaştırması; parametrelerin kökeni ve belirsizliği görünmeli |
| 5 | Senaryoları eklemek ve aynı akışa vermek | Kaçak, normal davranış değişimi ve cihaz/aktarım sorunu ayrı truth/rapor; truth özelliklere girmemeli |
| 6 | Kontrollü yerel HTTP kaynağıyla kaynak değişimini sınamak | Dosya ve HTTP aynı ortak olayları/dataset sonucunu üretmeli; sayfalama, timeout, duplicate, revision ve cursor sonrası kapanış sınanmalı |
| 7 | Gerçek sağlayıcı örneğiyle API adaptörünü doğrulamak | Kimlik, saat, birim, yeniden gönderim ve düzeltme semantiği gerçek anonim örnekle kanıtlanmalı; kurum geçiş koşulları tamamlanmalı |

4 Kasım durumu: 1 ve 2 tamamlandı. 6'nın dosya/tek HTTP nesnesi karşılaştırması
önceki teslimatta geçti; sayfalama/cursor desteklenmiş sayılmaz. 3 için saatlik
ve günlük snapshot'lar, zaman/hane bölmeleri ve ilk model karşılaştırması
tamamlandı; kapsam işlenmiş seri üzerinde geriye dönük günlük tahmindir.
Kaynak toplamı 915.140 litre, 87.360 kayıt ve 10 hane ile korundu.

İlk küçük karşılaştırma, ilk **kapsamlı** sentetik teslimatın kabul edilen üç
araştırma hattını daraltmaz. P01'in iki yaklaşımı, F01'in 18:00/23:00 ayrı
deneyleri, F02 saatlik tahmin ve A01/V01'in ayrı senaryoları
[mevcut eğitim planında](contracts/model-training-plan.md) kalır. Her kaynak
yalnız gerçekten sağladığı veri ve etiketlerle ilgili deneylere girebilir.

## Sentetik üreticiyi araştırmaya uygun geliştirme

Mevcut üretici küçük bir doğruluk fixture'ıdır. İleri üretimde üç katman ayrılır:

1. **Kullanım:** hane rutini, gün/takvim etkisi, kullanım olayları ve fiziksel hacim.
2. **Ölçüm:** kurulum, sayaç temsili, çözünürlük ve varsa bağımsız dayanaklı hata.
3. **Aktarım:** gecikme, eksik teslimat, tekrar, sıra değişimi ve düzeltmeler.

Saatlik toplam, saniyelik kullanım olaylarının gerçek biçimini veya 100 mL
pulse zamanlarını belirlemez. Saatlik referansla saatlik sentetik profil
kalibre edilebilir; daha ince olay üretimi ayrıca varsayım veya uygun ince
çözünürlüklü kaynak gerektirir. Varsayılan olaylar ölçülmüş gerçek diye sunulmaz.
Sayaç doğruluk eğrisi de yalnız tüketim serisinden çıkarılamaz.

Önce gerçek verinin bölmeleri sabitlenir; üretici parametreleri yalnız eğitim
bölümünden öğrenilir. Model/üretici seçimleri validation'da yapılır; test bölümü
son değerlendirmeye saklanır. Sentetik örnekler hangi gerçek hane/dönemden
türetildiyse o bölmenin sınırını korur. Aynı serinin kopyaları train ve test'e
dağıtılmaz. Aynı seed tekrar üretilebilirlik sağlar; gerçekçilik kanıtı sağlamaz.

Gerçek açık veri, tamamen sentetik veri ve gerçek tüketim üzerine kurgulanmış
bağlam/arıza eklenen melez veri ayrı etiketlenir. Yabancı bir veri setinin hanesi
İSU hanesiyle tahminen eşleştirilmez. Eksik anket alanları doldurulmuş gerçek
cevap gibi sunulmaz. Gelir etkisi için veri yoksa bu ilişki öğrenilmiş sayılmaz.

Eski veride gerçek sağlayıcı erişim zamanları yoksa 18:00/23:00 deneyi açıkça
tanımlanan bir erişim gecikmesi varsayımıyla yapılır; tarihsel çevrimiçi servis
performansı diye sunulmaz. Yabancı kaynağın yerel takvimi korunur; İstanbul
saatleriyle yapılacak ayrı simülasyon açıkça etiketlenir. Gözlenen gelecek hava,
tahmin anında bilinen hava tahmini yerine kullanılamaz.

## Mevcut uygulama sınırı

29 Ekim uygulaması yerel/HTTP, JSONL/CSV sayaç yolunu ekledi. Kaynak eşlemesi ve
sürümü kabulde sabitlenir. Ayrı `UW_ENV=public_research` ortamı kaynak tarafsız
`urban-water.measurement.v1` kullanır. Genel araştırma paket şeması bütün kayıt
aileleriyle henüz CLI girdisi değildir. Aalborg'a özel dönem/zaman eşlemesi ve
açık yıllık kohortun içeri alınması 4 Kasım'da tamamlandı. Kaynak alımı
`research_archive_import`, hacim anlamı `upstream_processed_volume` olarak
manifestlere işlendi. İlk F01 geçmiş/gün içi referans modelleri ayrı protokolle
eğitildi. Sentetik kalibrasyon, bağlamlı/saatlik modeller ve kalan tez deneyleri
sonraki iştir. Kontrollü HTTP kanıtı kurum API'si doğrulaması değildir.
