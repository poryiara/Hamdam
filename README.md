# همدم — دستیار هوشمند تلگرام

> یک هوش مصنوعی که با اکانت خودت به تلگرام وصل می‌شود، در **پیام‌های ذخیره‌شده** با تو حرف می‌زند، به **دایرکت‌ها** جواب می‌دهد، از تو **یاد می‌گیرد** و ۲۴ ساعته روی یک سرور کوچک زنده می‌ماند.

ساخته‌شده با Telethon + هر مدل سازگار با OpenAI (OpenRouter، OpenAI، Groq، vLLM محلی…).

---

## چه کارهایی می‌کند؟

| قابلیت | توضیح |
|---|---|
| چت در Saved Messages | با اکانت خودت حرف می‌زنی؛ ربات همان‌جا جواب می‌دهد، با استریم و تایپ طبیعی |
| حافظه دائمی | خاطره‌ها در SQLite می‌مانند، هر ۳۶ پیام گفتگو خلاصه می‌شود، حافظه بی‌نهایت رشد می‌کند |
| یادگیری از تو | `/learn` پیام‌های ذخیره‌شده را می‌خواند و فکت می‌سازد؛ `/style` لحن نوشتاری‌ات را یاد می‌گیرد |
| جواب به دایرکت | چهار حالت: `auto` خودکار، `suggest` با دکمه تأیید، `ghost` با لحن خودت، `off` خاموش |
| کنترل هر مخاطب | `/mode <chat_id> ghost`، لیست سفید/سیاه، سقف ساعتی، فاصله بین پاسخ‌ها |
| ویس به متن | ویس و وویس‌نوت را با Whisper (Groq رایگان) متن می‌کند |
| تحلیل عکس | عکس بفرستی، توضیح و متن داخلش را می‌خواند |
| فایل متنی | فایل `.txt`/`.md`/`.json`/کد را می‌خواند و درباره‌اش حرف می‌زند |
| جستجوی وب | با Tavily یا DuckDuckGo؛ لینک را هم می‌خواند |
| یادآور | `/remind 45m تماس با علی` — ربات خودش سر وقت پیام می‌دهد |
| پاسخ صوتی | با `/voice on` جواب‌ها را صوتی می‌فرستد (edge-tts، بدون کلید) |
| گروه | فقط وقتی منشن شوی یا ریپلای کنند جواب می‌دهد |
| پشتیبان | `/backup` فایل دیتابیس را در سیو مسیج می‌فرستد |

---

## چطور کار می‌کند؟

```
پیام تلگرام
    │
    ▼
Telethon ── روتر ──┬── Saved Messages ──► حافظه + ابزارها + مدل ──► استریم جواب
                   ├── دایرکت ─────────► حالت auto / suggest / ghost
                   └── گروه ──────────► فقط منشن
    │
    ▼
SQLite: پیام‌ها، خاطره‌ها، پروفایل آدم‌ها، خلاصه‌ها، یادآورها، مصرف توکن
```

هیچ سروری وسط نیست؛ خودت میزبانی می‌کنی و کلیدها پیش خودت می‌مانند.

---

## پیش‌نیاز

1.1 پایتون ۳.۱۰ یا بالاتر (روی اوبونتو/ترماکس: `python3 -V`)
1.2 یک اکانت تلگرام — همان اکانتی که می‌خواهی دستیار روی آن باشد
1.3 `API_ID` و `API_HASH` از [my.telegram.org](https://my.telegram.org) → API development tools
1.4 یک کلید مدل — رایگان‌ترین راه: [openrouter.ai/keys](https://openrouter.ai/keys)

> برای Saved Messages راهی جز سشن کاربری نیست؛ بات‌های رسمی تلگرام به چت خودت دسترسی ندارند. پس این پروژه با `SESSION_STRING` کار می‌کند، نه `BOT_TOKEN`.

---

## راه‌اندازی در ۵ دقیقه

### 2.0 نصب

```bash
git clone https://github.com/YOUR_NAME/hamdam.git
cd hamdam
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -r requirements-optional.txt   # اختیاری: جواب صوتی
```

### 2.1 ساخت سشن

```bash
python scripts/login.py
```

شماره، کد (از خود اپ تلگرام، نه پیامک) و رمز دو مرحله‌ای اگر داری. در پایان `SESSION_STRING` در `.env` و در `data/session.txt` ذخیره می‌شود.

اگر به ورودی تعاملی دسترسی نداری (مثلاً از موبایل یا یک شل ریموت)، دو مرحله‌ای انجامش بده:

```bash
python scripts/login.py --request --phone +989121234567
python scripts/login.py --code 12345
# اگر رمز دو مرحله‌ای داری:
python scripts/login.py --code 12345 --password "my-pass"
```

### 2.2 تنظیمات

```bash
cp .env.example .env
nano .env
```

کمینه لازم:

```env
API_ID=123456
API_HASH=abcdef...
SESSION_STRING=1BVts...
API_KEY=sk-or-v1-...
MODEL=auto
```

`MODEL=auto` خودش بهترین مدل رایگان موجود را انتخاب می‌کند. اگر مدل مشخصی می‌خواهی:

```bash
python scripts/models.py          # فهرست مدل‌های رایگان
# MODEL=deepseek/deepseek-chat:free
```

### 2.3 اجرا

```bash
python -m app.main
```

در تلگرام به **Saved Messages** برو و بنویس:

```
سلام، خودت رو معرفی کن
/help
```

---

## دستورها

همه در Saved Messages کار می‌کنند. بعضی‌ها معادل فارسی هم دارند (`/راهنما`، `/حافظه`، `/یادآور`…).

| دستور | کار |
|---|---|
| `/help` | راهنما |
| `/model [نام\|list]` | تعویض مدل / فهرست رایگان‌ها |
| `/persona متن` | دستور شخصیت اضافه (مثلاً «رسمی جواب بده») |
| `/memory` و `/memory add متن` | دیدن و افزودن خاطره |
| `/forget <id>\|all` | پاک کردن خاطره |
| `/learn [تعداد]` | خواندن پیام‌های ذخیره‌شده و ساختن حافظه |
| `/style` | یادگیری سبک نوشتاری تو (برای حالت ghost) |
| `/mode auto\|suggest\|off\|ghost [chat_id]` | حالت پاسخ دایرکت |
| `/who <chat_id>` | پروفایل یک مخاطب |
| `/note <chat_id> متن` | یادداشت درباره یک نفر |
| `/summary [chat_id]` | خلاصه‌سازی دستی |
| `/reset` | پاک کردن تاریخچه این چت (حافظه می‌ماند) |
| `/remind 30m متن` | یادآور |
| `/reminders` و `/reminders del <id>` | مدیریت یادآورها |
| `/stats` | مصرف توکن، تعداد پاسخ‌ها، مدت اجرا |
| `/chats` | گفتگوهای ذخیره‌شده |
| `/backup` | ارسال فایل دیتابیس |
| `/voice on\|off` | پاسخ صوتی |
| `/search on\|off` | جستجوی وب |
| `/id` | شناسه چت |
| `/ping` | تست سرعت |

---

## دو مدل، بهترین جواب

می‌توانی دو ارائه‌دهنده را هم‌زمان وصل کنی. در سیو مسیج، هر دو مدل موازی جواب می‌دهند و یک داور یکی را انتخاب یا ترکیب می‌کند.

```env
# مدل اول: Groq (سریع، رایگان، ویس مجانی)
BASE_URL=https://api.groq.com/openai/v1
API_KEY=gsk_...
MODEL=llama-3.3-70b-versatile
GROQ_API_KEY=gsk_...

# مدل دوم: Gemini (کیفیت بالاتر در فارسی)
SECOND_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai
SECOND_API_KEY=AIza...
SECOND_MODEL=gemini-3.8-flash
BEST_ANSWER=true
```

- فقط ابزارهای خواندنی (جستجو، خواندن صفحه، حافظه) به مدل دوم داده می‌شوند تا یادآور یا خاطره دوبار ثبت نشود.
- برای صرفه‌جویی در سهمیه: `/best off`. وضعیت هر دو: `/brain`.
- داور با مدل اول و ترتیب تصادفی A/B اجرا می‌شود تا سوگیری جایگاه نداشته باشد.
- اگر یکی از دو مدل خطا داد، جواب مدل دیگر مستقیم استفاده می‌شود.

## حالت‌های دایرکت

- **auto** — مستقیم جواب می‌دهد. پیش‌فرض امن برای کسانی که خودت تأیید کردی.
- **suggest** — جواب را می‌سازد و در Saved Messages با دکمه «ارسال ✅ / حذف ❌» نشانت می‌دهد. پیشنهاد برای شروع.
- **ghost** — با لحن خودت جواب می‌دهد و فقط یک گزارش در Saved Messages می‌گذارد. اول `/style` را بزن تا لحنت را یاد بگیرد.
- **off** — فقط پیام‌ها را ذخیره می‌کند؛ از مخاطب جدید یک اعلان می‌گیری.

ترتیب تصمیم‌گیری: `blocklist` → `whitelist_only` → حالت خاص همان چت → لیست سفید → حالت پیش‌فرض.

سقف `DM_MAX_PER_HOUR` از اسپم شدن اکانت جلوگیری می‌کند. این عدد را زیاد نکن.

---

## حافظه

- **خاطره‌های سراسری** — درباره تو (شغل، شهر، سلیقه، آدم‌ها).
- **خاطره‌های هر گفتگو** — درباره همان مخاطب.
- **خلاصه غلتان** — هر `SUMMARY_EVERY` پیام، مدل گفتگو را در ۱۵۰ کلمه خلاصه می‌کند و فکت‌های تازه را جدا می‌کند.
- **جستجوی حافظه** — ابزار `search_memory` و `/memory` برای مرور.

این‌ها در `data/hamdam.db` هستند. برای بکاپ: `/backup` یا کپی همان فایل.

---

## دیپلوی ۲۴/۷

> گیت‌هاب به‌تنهایی یک پروسه ۲۴ ساعته اجرا نمی‌کند؛ گیت‌هاب جای کد و CI است. برای زنده ماندن به یکی از این‌ها نیاز داری.

### 3.0 Docker (هر جایی)

```bash
docker compose up -d --build
docker compose logs -f
```

دیتابیس در `./data` می‌ماند. پورت سلامت روی `127.0.0.1:8080` است.

### 3.1 VPS + systemd (پایدارترین)

```bash
sudo useradd -m hamdam
sudo mkdir -p /opt/hamdam && sudo chown hamdam: /opt/hamdam
# کد را در /opt/hamdam بگذار، .env را بساز، venv را نصب کن
sudo cp deploy/hamdam.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hamdam
sudo journalctl -u hamdam -f
```

یک VPS ۱ گیگ رم کافی است. ماهی ۳ تا ۵ دلار، بدون خواب و بدون ریست شدن حافظه.

### 3.2 Fly.io

```bash
fly launch --no-deploy
fly volumes create hamdam_data --size 1
fly secrets set API_ID=... API_HASH=... SESSION_STRING=... API_KEY=...
fly deploy
fly logs
```

`fly.toml` آماده است و volume روی `/app/data` سوار می‌شود، پس حافظه بین دیپلوی‌ها می‌ماند.

### 3.3 Render

1. ریپو را به GitHub بفرست.
2. Render → New → Blueprint → ریپو را انتخاب کن (از `render.yaml` می‌خواند).
3. مقادیر `API_ID`، `API_HASH`، `SESSION_STRING`، `API_KEY` را پر کن.

نکته مهم: پلن رایگان Render دیسک دائمی ندارد، پس با هر دیپلوی `data/hamdam.db` از دست می‌رود. برای حافظه واقعی یا دیسک پولی بگیر یا از Fly/VPS استفاده کن.

پلن رایگان بعد از ۱۵ دقیقه بی‌کاری می‌خوابد. اگر می‌خواهی بیدار بماند:

- در GitHub → Settings → Secrets → Actions یک `HEALTH_URL` بساز: `https://your-app.onrender.com`
- ورک‌فلو `keepalive` هر ۱۲ دقیقه `/healthz` را صدا می‌زند.

(خواباندن دوره‌ای بخشی از طراحی پلن رایگان است؛ سیاستشان را چک کن.)

### 3.4 Railway / Koyeb

- Railway: ریپو را وصل کن، دستور استارت `python -m app.main` است (`Procfile`/`railway.json` آماده است)، یک Volume روی `/app/data` بساز و متغیرها را وارد کن.
- Koyeb: نوع سرویس Docker، پورت لازم نیست، ولی دیسک رایگان موقتی است.

### مقایسه سریع

| میزبان | هزینه | ۲۴/۷ | حافظه دائمی |
|---|---|---|---|
| VPS | ~$3–5/ماه | ✅ | ✅ |
| Fly.io | رایگان محدود / چند دلار | ✅ | ✅ با volume |
| Render free | رایگان | ❌ می‌خوابد | ❌ |
| Railway | اعتبار رایگان | ✅ | ✅ با volume |
| Koyeb free | رایگان | ✅/خواب | ❌ |

---

## امنیت

- `.env` و `data/session.txt` را هیچ‌وقت commit یا با کسی به اشتراک نگذار. در `.gitignore` هستند.
- `SESSION_STRING` کلید کامل اکانت است؛ اگر لو رفت، در تلگرام → Devices آن سشن را terminate کن و دوباره login بزن.
- کلید مدل را در Secrets هاست بگذار، نه در کد.
- این پروژه با اکانت شخصی کار می‌کند؛ رفتار خودکار زیاد و پیام به غریبه‌ها ریسک محدودیت اکانت دارد. برای کارهای پرحجم از اکانت دوم استفاده کن.
- حالت `ghost` متن را به‌جای تو می‌فرستد؛ تصمیمش با خودت است.

---

## عیب‌یابی

| مشکل | راه‌حل |
|---|---|
| `Session is not authorized` | `python scripts/login.py` را دوباره بزن |
| `API_ID is missing` | `.env` را از `.env.example` بساز و پر کن |
| مدل ۴۰۴ می‌دهد | `python scripts/models.py` و بعد `/model <id>` |
| همه مدل‌های رایگان خطا می‌دهند | `FALLBACK_MODELS` را پر کن یا کلید دیگری بگذار |
| ویس متن نمی‌شود | `GROQ_API_KEY` یا `OPENAI_API_KEY` بگذار |
| عکس تحلیل نمی‌شود | مدل بینایی لازم است؛ `VISION_MODEL` را تنظیم کن |
| FloodWait | ربات خودش صبر می‌کند؛ `DM_MAX_PER_HOUR` و `DM_COOLDOWN` را کمتر کن |
| پیام تکراری/حلقه | `STREAM_REPLIES=false` و لاگ‌ها را ببین |
| سرور رستارت می‌شود و حافظه می‌پرد | دیسک دائمی (volume) وصل کن |

---

## ساختار پروژه

```
app/
  config.py            تنظیمات از .env
  db.py                SQLite و اسکیمای کامل
  formatting.py        مارک‌داون → HTML تلگرام
  utils.py             زمان، برش متن، JSON
  health.py            endpoint سلامت برای هاست
  main.py              نقطه شروع
  ai/
    llm.py             مدل، استریم، تول‌کال، fallback، ویس، بینایی
    memory.py          پرامپت، خلاصه، استخراج فکت
    persona.py         شخصیت‌های saved / dm / ghost / group
    tools.py           جستجو، خواندن صفحه، خاطره، یادآور
  telegram/
    client.py          اتصال، ارسال، استریم، ضدحلقه
    handlers.py        روتر و سه مسیر گفتگو
    commands.py        دستورها
    media.py           ویس، عکس، فایل، TTS
scripts/
  login.py             ساخت SESSION_STRING
  models.py            فهرست مدل‌ها
tests/                 تست‌های واحد و مسیر
deploy/                systemd
```

---

## توسعه

```bash
pip install -r requirements-dev.txt
pytest
python -m compileall -q app scripts
```

CI روی هر push همین دو را اجرا می‌کند.

---

## نقشه راه

- [ ] حافظه برداری (embedding) برای گفتگوهای خیلی طولانی
- [ ] پشتیبانی از چند اکانت هم‌زمان
- [ ] پنل وب کوچک برای مدیریت خاطره‌ها
- [ ] خلاصه روزانه خودکار در Saved Messages
- [ ] پشتیبانی از Postgres برای هاست‌های بدون دیسک

---

## مجوز

MIT — استفاده، تغییر و فروش آزاد. فقط کلیدها و سشن خودت را لو نده.

ساخته‌شده برای کسی که دوست دارد ابزارش مال خودش باشد.
