# Roblox Shorts 24/7 Cloud Otomasyon (TR Dub)

Bilgisayarın kapalı olsa bile **GitHub Actions** üzerinde her gün:
- **18:00 (TR / 15:00 UTC):** Part 1
- **20:00 (TR / 17:00 UTC):** Part 2
- **22:00 (TR / 19:00 UTC):** Part 3 (FİNAL)

saatlerinde **farklı bir viral *In This Town* Roblox hikâyesi** bulur, doğal Türkçe Neural seslendirme (`tr-TR-AhmetNeural`) + gerilimli müzik/SFX + sarı kelime vurgulu Türkçe altyazı (İngilizce yazıları kapatan koyu maskeli) + sinematik renk/vignette + **1.25x hız** ile üretir ve **YouTube + TikTok (Buffer)** hesaplarında part numaralı başlık, açıklama, CTA ve hashtag'lerle otomatik paylaşır.

## Gerekli GitHub Secret (`Settings → Secrets and variables → Actions`)

**Sadece 1 zorunlu Secret var:**

| Secret Adı | Zorunlu? | Açıklama |
|---|---|---|
| `ZAPIER_PUBLISH_WEBHOOK_URL` | **Evet** | Tek bir Zapier Webhook URL'i; hem YouTube (`Bilmesen de olur`) hem TikTok (`agven3579` / Buffer) paylaşımını otomatik tetikler. |
| `GEMINI_API_KEY` | İsteğe bağlı | Boş bırakılırsa ücretsiz `youtube-transcript-api` + `deep-translator` otomatik kullanılır. Girilirse Gemini 2.5 Flash ile daha yaratıcı/akıcı hikâye bölümü ve başlık üretilir. |

## Manuel Test
GitHub repo'sunda **Actions → Daily Roblox Shorts (TR Dub) → Run workflow** diyerek `part: 1` ve `dry_run: true` ile ilk videoyu yüklemeden test edebilirsin.
