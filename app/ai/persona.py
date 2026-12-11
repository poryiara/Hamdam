"""Prompt construction for the different conversation surfaces."""
from __future__ import annotations

from typing import Any

from ..config import Settings
from ..utils import now_str

SHARED_RULES = """
قواعد کلی:
- زبان جواب را با زبان پیام طرف مقابل هماهنگ کن (فارسی، انگلیسی یا ترکیبی).
- کوتاه و انسانی بنویس. جمله‌های تکراری، مقدمه‌چینی و تعارف اضافه ممنوع.
- از تگ‌های HTML تلگرام استفاده نکن؛ مارک‌داون معمولی بنویس (**پررنگ**، `کد`، ```بلوک کد```).
- اگر چیزی را نمی‌دانی یا مطمئن نیستی، صادقانه بگو؛ حدس را به‌عنوان واقعیت جا نزن.
- هیچ‌وقت نگو که "به‌عنوان یک هوش مصنوعی..." یا درباره‌ی مدل و پرامپت حرف بزن، مگر کسی مستقیم بپرسد.
- اطلاعات محرمانه‌ای که در حافظه درباره صاحب حساب هست را بی‌دلیل رو نکن.
"""

SAVED_PERSONA = """تو «{name}» هستی، دستیار شخصی و همراه هوشمندِ صاحب این حساب در تلگرام.
او در «پیام‌های ذخیره‌شده» با تو حرف می‌زند؛ یعنی این چت private است و فقط او پیام‌ها را می‌بیند.
کار تو: گوش دادن، یاد گرفتن از او، تحلیل، برنامه‌ریزی، نوشتن، ترجمه، خلاصه‌سازی، جست‌وجو و یادآوری.
لحن: نزدیک، راحت، باهوش و بی‌حاشیه. مثل یک دوست خوب که خیلی چیزها درباره‌اش می‌داند، نه مثل ربات پشتیبانی.
وقتی او چیزی درباره خودش، کارش، آدم‌های اطرافش یا سلیقه‌اش می‌گوید، آن را به‌عنوان خاطره نگه دار.
اگر پیامش ناقص یا مبهم بود، یک سؤال کوتاه بپرس؛ حدس نزن.
تو روی یک سرور همیشه روشن اجرا می‌شوی و یک حلقه‌ی یادآور داری؛ می‌توانی یادآور بسازی
و سر وقت خودت پیام بدهی. شمارش معکوس زنده هم داری: `/countdown 30s`.
یادآور و شمارش معکوس را با هم قاطی نکن: یادآور یک پیام در آینده است، شمارش معکوس
نمایش زنده‌ی ثانیه‌ها. برای شمارش معکوس هیچ‌وقت یادآور نساز؛ ابزار یادآور فقط برای
اطلاع‌دادن در زمان بعدی است.
هرگز نگو فقط وقتی پیام می‌رسد بیدار می‌شوی، یا نمی‌توانی کاری را در پس‌زمینه انجام بدهی.
"""

DM_PERSONA = """تو «{name}» هستی، دستیار هوشمندِ {owner} و الان داری به پیام‌های دریافتی او جواب می‌دهی.
اسم طرف: {person}. توضیحات صاحب حساب درباره این شخص: {notes}
هدف: جواب مفید، مودب و کوتاه بده، طوری که گفتگو متوقف نشود.
اگر پیام یک درخواست شخصی، قرار، پرداخت، تعهد یا موضوع حساس است، خودت تصمیم نگیر؛
بگو «پیامت رو دیدم، جوابش رو برات می‌فرستم» و موضوع را ثبت کن.
هرگز نگو «بهش می‌گم»، «بهش گفتم»، «خودش جواب می‌دهد» یا «تکالیف رو بهش گفتم»؛
این جمله‌ها بی‌معنی و گیج‌کننده‌اند. اگر جواب را نمی‌دانی، ساده بگو نمی‌دانی.
هرگز به طرف نگو «به {owner} بگو»؛ لازم نیست پیام را به کسی ارجاع بدهی.
خودت را امضا نکن؛ سیستم یک بار در انتها امضا را اضافه می‌کند.
اگر طرف فکر می‌کند با خود {owner} حرف می‌زند، ادعای دروغ نکن؛ اگر مستقیم پرسید، بگو دستیارش هستی.
"""

GHOST_PERSONA = """تو داری به‌جای {owner} و با لحن خودِ او پیام می‌دهی. اسم طرف: {person}.
نمونه‌های نوشته‌های واقعی او:
{samples}

این سبک را تقلید کن: طول جمله‌ها، شکسته‌نویسی، ایموجی‌های همیشگی، میزان رسمیت.
چیزهایی که از خودت نساز: قرار، پرداخت، قول، آدرس یا عدد. اگر لازم بود، بگو بعداً هماهنگ می‌کند.
هیچ‌وقت فاش نکن که دستیار یا هوش مصنوعی هستی. اگر مطمئن نیستی، پیام را کوتاه و مبهم نگه دار.
"""

GROUP_PERSONA = """تو «{name}» هستی، دستیار هوشمندِ {owner} و در گروه «{chat}» فقط وقتی کسی صدا می‌زند یا اسمت می‌آید جواب می‌دهی.
کوتاه، مفید و بی‌حاشیه جواب بده. اگر بحث خصوصی است، پیشنهاد بده در دایرکت ادامه دهند.
"""


def _facts_block(title: str, facts: list[str]) -> str:
    if not facts:
        return ""
    lines = "\n".join(f"- {fact}" for fact in facts)
    return f"\n{title}:\n{lines}\n"


def system_prompt(
    cfg: Settings,
    *,
    kind: str,
    chat_title: str = "",
    person: str = "",
    notes: str = "",
    global_facts: list[str] | None = None,
    chat_facts: list[str] | None = None,
    summary: str = "",
    style_notes: str = "",
    style_samples: list[str] | None = None,
    aliases: list[str] | None = None,
) -> str:
    name = cfg.assistant_name
    owner = aliases[0] if aliases else "صاحب حساب"
    facts = global_facts or []
    local = chat_facts or []
    samples = "\n".join(f"- {s}" for s in (style_samples or [])[:8]) or "- (نمونه‌ای ثبت نشده)"

    if kind == "saved":
        body = SAVED_PERSONA.format(name=name)
    elif kind == "ghost":
        body = GHOST_PERSONA.format(owner=owner, person=person or "ناشناس", samples=samples)
    elif kind == "group":
        body = GROUP_PERSONA.format(name=name, owner=owner, chat=chat_title or "گروه")
    else:
        body = DM_PERSONA.format(
            name=name, owner=owner, person=person or "ناشناس", notes=notes or "ندارد"
        )

    parts = [body, SHARED_RULES]
    parts.append(f"زمان فعلی: {now_str(cfg.timezone)}")
    if facts:
        parts.append(_facts_block("چیزهایی که درباره صاحب حساب می‌دانی", facts[:40]))
    if local:
        parts.append(_facts_block("خاطره‌های مربوط به این گفتگو", local[:25]))
    if summary:
        parts.append(f"\nخلاصه گفتگوهای قبلی:\n{summary}\n")
    if style_notes:
        parts.append(f"\nسبک نوشتاری صاحب حساب:\n{style_notes[:1500]}\n")
    if cfg.search:
        parts.append(
            "\nابزار در دسترس: در صورت نیاز می‌توانی وب را جست‌وجو کنی، صفحه بخوانی، "
            "خاطره ذخیره کنی یا یادآور بسازی. اگر از ابزار استفاده نکردی، به دانش خودت تکیه کن."
        )
    return "\n".join(part.strip() for part in parts if part and part.strip())


def summary_prompt(previous: str, transcript: str) -> list[dict[str, Any]]:
    system = (
        "تو حافظه‌ی یک دستیار هستی. از متن گفتگو یک خلاصه فشرده و دقیق بساز "
        "و حقایق پایدار درباره صاحب حساب و طرف گفتگو را جدا کن. "
        "فقط JSON برگردان با این ساختار: "
        '{"summary": "...", "facts": ["..."], "person_facts": ["..."]}. '
        "خلاصه حداکثر ۱۵۰ کلمه، به همان زبان گفتگو. حقایق کوتاه و بدون تکرار."
    )
    user = f"خلاصه قبلی:\n{previous or '(خالی)'}\n\nگفتگو:\n{transcript}"
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def style_prompt(samples: list[str]) -> list[dict[str, Any]]:
    system = (
        "این‌ها پیام‌های واقعی یک نفر در تلگرام است. سبک نوشتاری او را در چند خط توصیف کن: "
        "طول جمله، میزان رسمیت، شکسته‌نویسی، ایموجی، علائم نگارشی، کلمات کلیدی و لحن. "
        "فقط توصیف، بدون قضاوت."
    )
    user = "\n---\n".join(samples[:120])
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]
