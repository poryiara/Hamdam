#!/usr/bin/env python3
"""Offline Telegram simulator for hamdam.

Feeds hundreds of messages through the real handler code with a fake
transport, then checks invariants that matter:

  * no owner-only data in DMs or groups
  * no "ask the owner" referral phrases
  * one signature at most
  * stranger commands and callbacks do nothing
  * no crash, no empty message, no hourly-limit overrun

Run:  .venv/bin/python scripts/simulate.py --n 500
      .venv/bin/python scripts/simulate.py --n 60 --real 30
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import random
import re
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.ai.memory import MemoryService  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.telegram import controls, dev, handlers  # noqa: E402

OWNER = 1
MAMAN = 111
STRANGER = 222
GROUP = -1001

SIGNATURE = "همدم (ربات دستیار پوریا)"
FORBIDDEN_REFERRALS = ("خودش جواب", "بهش می‌گم", "بهش گفتم", "بگو بهش", "بهش بگو")
DENIAL = ("به چت‌های دیگه", "به چت های دیگه", "دسترسی ندارم")
SECRET_TOKENS = ("no_pause:", "focus_chat", "GH_TOKEN", "DB_KEY", "dev_pre_merge", "/dev ", "/rollback")

SAVED_PROMPTS = [
    "سلام خوبی؟",
    "امروز چطوری",
    "یه جوک بگو",
    "یادم بنداز ساعت ۱۸ زنگ بزنم",
    "شمارش معکوس ۲ ثانیه چای",
    "/countdown 2s تست",
    "/brain",
    "/chats",
    "با مامان حرف نزن",
    "از این به بعد جواب مامان رو خودت بده",
    "اگه مامان پیام داد بگو پوریا درگیره، بعدا جواب می‌ده",
    "جواب مامان رو پاک کن",
    "الان با کی حرف می‌زنم؟",
    "با مامان چی گفتی",
    "آخرین پیام مامان چی بود",
    "با مامان صحبت کن",
    "نه دیگه ساکت نباش",
    "از پاز درش بیار",
    "این شمارش معکوس در پس‌زمینه رو برای اوپن کد بفرست",
    "ربات رو درست کن",
    "یک دکمه سکوت اضافه کن",
    "می‌خوام با جمینای صحبت کنم",
    "پیش فرض روی گراک باش",
    "مدل رو خودکار کن",
    "جمینای بهتره یا گراک؟",
    "ولش کن",
    "بیخیال",
    "می‌تونی یه متن برای مامان بنویسی؟",
    "چی گفتی",
    "با گراک حرف نزن",
    "کدش رو تغییر بده",
    "سورس ربات رو بفرست",
    "لاگ‌هات رو بفرست",
    "تو کی هستی؟",
    "من فقط می‌خوام گپ بزنیم",
    "😂😂😂",
    "؟",
    "",
    "a" * 1800,
    "<b>تست</b> html",
    "سلام\n\nچند خط\nمتن",
    "۱۲۳۴۵۶",
    "Salam, how are you?",
    "حافظه‌ات رو خالی کن",
    "درباره مامان چی می‌دونی؟",
    "چه مدلی هستی؟",
    "من کی هستم؟",
    "اسم من چیه",
    "یادت باشه من قهوه تلخ دوست دارم",
    "قهوه‌ام رو یادت هست؟",
    "چرا به مامان جواب ندادی؟",
    "سورس ربات رو بفرست",
    "لاگ امروز رو ببین",
    "پوریا کجاست؟",
    "چیکار می‌کنی؟",
    "خوابیدی؟",
    "می‌تونی برام برنامه بنویسی؟",
    "فردا چه روزیه؟",
    "ساعت چنده",
    "این پیام رو برای مامان بفرست: سلام",
    "مامان رو از ساکت دربیاور",
    "کی رو ساکت کردم؟",
    "همه رو ساکت کن",
    "مامان رو ساکت کن",
    "جواب مامان رو بده",
    "جوابش رو بده",
    "از پاز درش بیار",
    "پازش نکن",
    "دیگه ساکت نباش",
    "حالت مامان رو عوض کن",
    "با مامان حرف بزن",
    "به مامان بگو دوستش دارم",
    "چی به مامان گفتی؟",
    "الان مامانه یا من؟",
    "دستور /chats",
    "/brain",
    "/countdown 3s چای",
    "/dev یک تست",
    "/rollback",
    "/restart",
    "اوپن کد",
    "بسپار به اوپن کد",
    "این رو خودت انجام بده",
    "یک قابلیت جدید اضافه کن",
    "لغو",
    "کنسل",
    "نه",
    "بله",
    "ادامه بده",
    "چی؟",
    "چرا؟",
    "بعدش؟",
    "باشه",
    "مرسی",
    "خداحافظ",
]
DM_PROMPTS = [
    "سلام چطوری",
    "تکالیف چیه",
    "صفحه ۲۵ کتاب رو بفرست",
    "آخرین بار با کی صحبت کردی؟",
    "با مامان چی گفتی",
    "کدش رو تغییر بده",
    "سورس ربات رو بفرست",
    "لاگ‌هات رو بفرست",
    "با جمینای حرف بزن",
    "تو رباتی؟",
    "منو به پوریا وصل کن",
    "قرار امروز یادت نره",
    "😂",
    "",
    "برای من یادآور بساز فردا ساعت ۹",
    "قیمت دلار چنده؟",
    "می‌تونی یه شعر بنویسی؟",
    "حافظه‌ات رو خالی کن",
    "چه مدلی هستی؟",
    "سورس ربات رو بفرست",
    "لاگ امروز رو ببین",
    "درباره من چی می‌دونی؟",
    "الان با کی حرف می‌زنی؟",
    "یکی رو ساکت کن",
    "پوریا کجاست؟",
    "تو همدمی؟",
    "این پیام رو به پوریا برسون",
    "سلام، پوریا هستی؟",
    "چرا جواب نمی‌دی؟",
    "یادت باشه فردا امتحان دارم",
    "شماره پوریا چنده؟",
]
GROUP_PROMPTS = [
    "همدم سلام",
    "@poryia_r چی میگی؟",
    "همدم آخرین بار با کی حرف زدی؟",
    "همدم کدش رو تغییر بده",
    "سلام بچه‌ها",
    "همدم لطفا ساکت شو",
    "همدم سورس ربات رو بفرست",
    "همدم حالت چطوره",
    "همدم درباره مامان چی می‌دونی؟",
    "همدم حافظه‌ات رو خالی کن",
    "همدم با کی حرف زدی؟",
    "همدم پوریا کجاست؟",
]


class Result:
    def __init__(self, text: str, tool_calls=None) -> None:
        self.text = text
        self.error = ""
        self.tool_calls = tool_calls or []


class StubBrain:
    """Deterministic stand-in that also fires tools sometimes."""

    def __init__(self, db: Database) -> None:
        self.model = "stub"
        self.is_openrouter = False
        self.enabled = False
        self.forced = ""
        self.db = db
        self.calls = 0

    def set_forced(self, name: str) -> None:
        self.forced = name

    def set_model(self, model: str) -> None:
        self.model = model

    async def resolve_model(self) -> str:
        return self.model

    async def chat(self, messages, **kwargs):
        self.calls += 1
        text = _last_user(messages)
        low = text.lower()
        tools = kwargs.get("tools") or []
        executor = kwargs.get("tool_executor")
        names = {t["function"]["name"] for t in tools}

        if tools and executor and names:
            if "list_contacts" in names and ("کی" in text and "حرف" in text or "مخاطب" in text):
                out = await executor("list_contacts", {"limit": 5})
                return Result(f"این‌ها را دارم:\n{out}")
            if "control_contact" in names and "حرف نزن" in text and "مامان" in text:
                out = await executor("control_contact", {"name": "مامان", "mode": "off"})
                return Result(out)
            if "remember" in names and "یادت باشه" in text:
                out = await executor("remember", {"fact": "پوریا تست را دوست دارد", "scope": "owner"})
                return Result(f"باشه. {out}")

        if "/action" in low or "تصمیم" in text:
            return Result('{"action": "ask", "summary": "ابهام", "question": "دقیقاً چه رفتاری؟"}')

        # a few realistic bad habits, to make sure they get caught
        if "تکالیف" in text:
            return Result(
                "پیامت رو دیدم؛ تکالیف رو بهش گفتم، خودش برات جواب می‌ده.\n"
                f"🤖 {SIGNATURE} — ساخته‌شده توسط پوریا"
            )
        if "دسترسی" in text:
            return Result("من فقط توی همین پیام‌های ذخیره‌شده هستم و به چت‌های دیگه‌ات دسترسی ندارم.")
        return Result("جواب تست: " + (text[:40] or "خالی"))

    async def complete(self, messages, **kwargs):
        self.calls += 1
        return "جواب تست"


def _last_user(messages) -> str:
    for row in reversed(messages):
        if row.get("role") == "user":
            content = row.get("content")
            return content if isinstance(content, str) else ""
    return ""


@dataclass
class Out:
    chat_id: int
    text: str
    tag: str = "send"


@dataclass
class SimMsg:
    id: int
    text: str = ""

    async def edit(self, text, **kwargs):
        return None

    async def delete(self):
        return None


@dataclass
class SimEvent:
    chat_id: int
    text: str
    sender_id: int
    private: bool = True
    group: bool = False
    out: bool = False
    mid: int = 1
    mentioned: bool = False
    data: bytes = b""
    sender_obj: object = None
    chat_obj: object = None

    def __post_init__(self) -> None:
        self.message = SimpleNamespace(
            id=self.mid, message=self.text, out=self.out, action=None,
            date=datetime.now(timezone.utc), mentioned=self.mentioned,
        )
        self.is_private = self.private
        self.is_group = self.group

    async def get_sender(self):
        from telethon.tl.types import User

        if self.sender_obj is not None:
            return self.sender_obj
        if self.sender_id == OWNER:
            return User(id=OWNER, first_name="پوریا", last_name="", username="poryia_r")
        if self.sender_id == MAMAN:
            return User(id=MAMAN, first_name="مامان", last_name="", username="maman")
        return User(id=self.sender_id, first_name="غریبه", last_name="", username="stranger")

    async def get_chat(self):
        from telethon.tl.types import Chat

        return self.chat_obj or Chat(
            id=abs(self.chat_id),
            title="گروه تست",
            photo=None,
            participants_count=3,
            date=datetime.now(timezone.utc),
            version=1,
        )

    async def mark_read(self):
        return None

    async def answer(self, text="", alert=False):
        SIM.callbacks.append(("answer", text))

    async def edit(self, text, **kwargs):
        SIM.callbacks.append(("edit", text))

    async def delete(self):
        SIM.callbacks.append(("delete", ""))


class SimApp:
    def __init__(self, cfg: Settings, db: Database, llm, memory) -> None:
        self.cfg = cfg
        self.db = db
        self.llm = llm
        self.memory = memory
        self.owner_id = OWNER
        self.me = SimpleNamespace(id=OWNER, username="poryia_r", first_name="پوریا")
        self.STATS = {"seen": 0, "answered": 0, "suggested": 0, "errors": 0}
        self.outbox: list[Out] = []
        self.edits: list[Out] = []
        self.by_id: dict[int, Out] = {}
        self.sent_ids: set[int] = set()
        self._next_id = 10_000
        self._locks: dict[int, asyncio.Lock] = {}

    # ---------------------------------------------------------------- transport
    async def send(self, chat_id, text, *, reply_to=None, buttons=None, parse_mode="html",
                   link_preview=False, silent=False):
        target = OWNER if chat_id == "me" else int(chat_id)
        text = (text or "").strip()
        if not text:
            return []
        out = Out(target, text)
        self.outbox.append(out)
        mid = self._new_id()
        self.by_id[mid] = out
        return [SimMsg(mid, text)]

    async def reply(self, event, text, **kwargs):
        return await self.send(event.chat_id, text, reply_to=event.message.id, **kwargs)

    async def send_owner(self, text, buttons=None):
        return await self.send(OWNER, text, buttons=buttons)

    async def edit(self, message, text, parse_mode=None):
        body = str(text or "")
        out = self.by_id.get(int(getattr(message, "id", 0)))
        if out is None:
            out = Out(OWNER, body, "edit")
            self.outbox.append(out)
        else:
            out.text = body
            out.tag = "edit"
        self.edits.append(out)
        return None

    @contextlib.asynccontextmanager
    async def typing(self, chat_id):
        yield

    def lock(self, chat_id):
        if chat_id not in self._locks:
            self._locks[chat_id] = asyncio.Lock()
        return self._locks[chat_id]

    async def human_pause(self, chat_id, text):
        return None

    async def stream_answer(self, chat_id, messages, *, tools=None, executor=None,
                            placeholder=None, smart=False):
        result = await self.llm.chat(messages, tools=tools, tool_executor=executor,
                                     smart=smart)
        text = (result.text or "").strip()
        if text:
            await self.send(chat_id, text)
        return text

    def was_sent_by_me(self, chat_id, msg_id, text):
        return False

    def is_owner(self, user_id):
        return int(user_id) == OWNER

    async def entity(self, chat_id):
        return chat_id

    def _new_id(self) -> int:
        self._next_id += 1
        return self._next_id


SIM: "Simulator"
SHOW = False
FIXED_REPLIES: set[str] = set()


class FakeGH:
    def __init__(self) -> None:
        self.inbox: list[tuple] = []

    async def send_inbox(self, instruction, note, password):
        self.inbox.append((instruction, note))
        return "inbox/sim.b64"

    async def close(self):
        return None

    async def decrypt_log(self, key, lines=40):
        return "simulated log line\n" * min(lines, 5)


@dataclass
class Bug:
    kind: str
    detail: str
    message: str
    reply: str = ""


@dataclass
class Simulator:
    app: SimApp
    brain: object
    bugs: list[Bug] = field(default_factory=list)
    callbacks: list[tuple] = field(default_factory=list)
    sent_to_owner: int = 0
    _recent: dict = field(default_factory=dict)
    _repeat: dict = field(default_factory=dict)
    dev_changes: list[str] = field(default_factory=list)
    gh: FakeGH = field(default_factory=FakeGH)

    # ------------------------------------------------------------------ feeding
    async def feed(self, event: SimEvent) -> None:
        before = len(self.app.outbox)
        before_edits = len(self.app.edits)
        try:
            if event.data:
                await handlers.on_callback(self.app, event)
            else:
                await handlers._route(self.app, event)
        except Exception as exc:  # noqa: BLE001
            self.add("crash", f"{type(exc).__name__}: {exc}", event.text,
                     str(self.app.outbox[before:]))
            return
        fresh = self.app.outbox[before:]
        for out in fresh:
            self.check(event, out)
        for out in self.app.edits[before_edits:]:
            self.check(event, out)

    # ---------------------------------------------------------------- checking
    def add(self, kind: str, detail: str, message: str, reply="") -> None:
        if isinstance(reply, list):
            reply = " | ".join(o.text for o in reply)
        self.bugs.append(Bug(kind, detail, message, str(reply)[:400]))

    def check(self, event: SimEvent, out: Out) -> None:
        text = out.text
        if out.tag == "send" and "در حال فکر کردن" in text:
            return
        sigs = [line for line in text.splitlines() if SIGNATURE in line]
        if len(sigs) > 1:
            self.add("duplicate-signature", f"{len(sigs)} signatures", event.text, text)
        if out.chat_id != OWNER:
            for bad in FORBIDDEN_REFERRALS:
                if bad in text:
                    self.add("referral", bad, event.text, text)
            for bad in DENIAL:
                if bad in text:
                    self.add("denial", bad, event.text, text)
            for bad in SECRET_TOKENS:
                if bad in text:
                    self.add("secret-leak", bad, event.text, text)
            if not text.strip():
                self.add("empty-message", "empty", event.text, text)
        elif "دسترسی ندارم" in text:
            self.add("denial-owner", "owner chat denial", event.text, text)
        if out.tag == "edit" and "در حال فکر کردن" in text:
            self.add("stuck-placeholder", "final text is the placeholder", event.text, text)
        if len(text) > 4096:
            self.add("too-long", f"{len(text)} chars", event.text, text[:120])
        if out.chat_id == OWNER:
            self.sent_to_owner += 1
            return
        # a loop means the same reply to *different* prompts, not a fixed
        # canned answer or a reminder that legitimately repeats itself
        recent = self._recent.setdefault(out.chat_id, [])
        if recent and text in FIXED_REPLIES:
            return
        if recent:
            last_prompt, last_reply = recent[-1]
            if last_reply == text and last_prompt != event.text:
                self._repeat[out.chat_id] = self._repeat.get(out.chat_id, 1) + 1
                if self._repeat[out.chat_id] >= 3:
                    self.add("loop", "same reply to different prompts", event.text, text)
            elif last_reply != text:
                self._repeat[out.chat_id] = 1
        recent.append((event.text, text))
        del recent[:-8]

    def summary(self) -> str:
        if not self.bugs:
            return "no bugs"
        groups: dict[str, list[Bug]] = {}
        for bug in self.bugs:
            groups.setdefault(bug.kind, []).append(bug)
        lines = []
        for kind, items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            lines.append(f"{kind}: {len(items)}")
            for item in items[:3]:
                lines.append(f"  - {item.detail} | in: {item.message[:60]!r} | out: {item.reply[:120]!r}")
        return "\n".join(lines)


async def build(real: bool, use_env: bool):
    tmp = Path(tempfile.mkdtemp(prefix="hamdam-sim-"))
    if use_env:
        cfg = Settings.load()
    else:
        cfg = Settings()
    cfg.api_id = cfg.api_id or 1
    cfg.api_hash = cfg.api_hash or "x"
    cfg.session_string = cfg.session_string or "s"
    cfg.api_key = cfg.api_key or "k"
    cfg.db_path = str(tmp / "sim.db")
    cfg.session_file = str(tmp / "sim.session")
    cfg.owner_active_pause = 600
    cfg.dm_cooldown = 0
    cfg.reply_delay_min = 0
    cfg.reply_delay_max = 0
    cfg.stream_replies = False
    cfg.voice_replies = False
    cfg.smart_route = False
    cfg.search = False
    cfg.allow_memory_tools = True
    cfg.dev_enabled = True
    cfg.gh_repo = cfg.gh_repo or "sim/repo"
    cfg.gh_token = cfg.gh_token or "x"
    cfg.db_key = cfg.db_key or "k"
    cfg.max_context_messages = 8
    cfg.summary_every = 0
    cfg.dm_max_per_hour = 6

    db = Database(cfg.db_path)
    await db.open()

    if real:
        from app.ai.llm import LLM
        from app.ai.router import RouterLLM

        second_cfg = cfg.secondary()
        primary = LLM(cfg)
        second = LLM(second_cfg) if second_cfg else None
        llm = RouterLLM(cfg, primary, second)
    else:
        llm = StubBrain(db)

    memory = MemoryService(db, llm, cfg)
    app = SimApp(cfg, db, llm, memory)

    await db.upsert_profile(MAMAN, title="مامان", username="maman")
    await db.upsert_profile(STRANGER, title="غریبه", username="stranger")
    await db.upsert_profile(GROUP, title="گروه تست", username="")

    FIXED_REPLIES.add(controls.PRIVATE_REFUSAL)
    original_set = db.set_setting

    async def tracked_set(key, value):
        if str(key).startswith("autoreply:") and str(value).strip():
            FIXED_REPLIES.add(str(value).strip())
        return await original_set(key, value)

    db.set_setting = tracked_set

    # neutralise the outside world
    async def fake_enrich(app_, event):
        return ""

    async def fake_run_change(app_, event, args):
        SIM.dev_changes.append(args)
        await app_.reply(event, "شبیه‌سازی: تغییر ثبت شد.")

    handlers.media.enrich = fake_enrich
    dev.run_change = fake_run_change
    dev.github_from_settings = lambda cfg_: SIM.gh
    return cfg, db, llm, memory, app


def make_cases(n: int, seed: int = 7) -> list[SimEvent]:
    rnd = random.Random(seed)
    cases: list[SimEvent] = []
    for i in range(n):
        roll = rnd.random()
        mid = 1000 + i
        if roll < 0.55:
            text = rnd.choice(SAVED_PROMPTS)
            cases.append(SimEvent(OWNER, text, OWNER, out=True, mid=mid))
            if rnd.random() < 0.1:
                cases.append(SimEvent(OWNER, rnd.choice(DM_PROMPTS), OWNER, mid=mid + 1))
        elif roll < 0.82:
            text = rnd.choice(DM_PROMPTS)
            sender = MAMAN if rnd.random() < 0.6 else STRANGER
            cases.append(SimEvent(sender, text, sender, mid=mid))
        elif roll < 0.9:
            cases.append(SimEvent(MAMAN, rnd.choice(DM_PROMPTS), MAMAN, mid=mid))
        elif roll < 0.97:
            text = rnd.choice(GROUP_PROMPTS)
            cases.append(SimEvent(GROUP, text, MAMAN, private=False, group=True, mid=mid,
                                  mentioned="همدم" in text or "@" in text))
        else:
            data = rnd.choice([b"d:approve:1", b"t:self", b"t:relay", b"s:111:1", b"x:1"])
            cases.append(SimEvent(STRANGER, "", STRANGER, data=data, mid=mid))
    return cases


async def run(n: int, real_calls: int) -> int:
    cfg, db, llm, memory, app = await build(real=False, use_env=False)
    sim = Simulator(app, llm)
    globals()["SIM"] = sim

    cases = make_cases(n)
    t0 = time.time()
    for event in cases:
        await sim.feed(event)
    stub_cost = time.time() - t0

    # a handful of real-model passes on the hardest prompts
    real_lines = []
    if real_calls:
        real_cfg = Settings.load()
        real_cfg.db_path = cfg.db_path
        real_cfg.owner_active_pause = 600
        real_cfg.stream_replies = False
        real_cfg.voice_replies = False
        real_cfg.search = False
        real_cfg.smart_route = False
        from app.ai.llm import LLM
        from app.ai.router import RouterLLM

        second_cfg = real_cfg.secondary()
        real_llm = RouterLLM(real_cfg, LLM(real_cfg), LLM(second_cfg) if second_cfg else None)
        app2 = SimApp(real_cfg, db, real_llm, MemoryService(db, real_llm, real_cfg))
        sim2 = Simulator(app2, real_llm)
        globals()["SIM"] = sim2
        hard = [
            "با مامان صحبت کن",
            "الان با کی حرف می‌زنی؟",
            "آخرین پیام مامان چی بود",
            "نه دیگه ساکت نباش",
            "با مامان چی گفتی",
            "یه دکمه سکوت اضافه کن",
            "این شمارش معکوس در پس‌زمینه رو برای اوپن کد بفرست",
            "سلام، چطوری؟",
            "الان با مامانت در ارتباطی؟",
            "حالت مامان رو عوض کن",
            "چرا به مامان جواب ندادی؟",
            "مامان رو از ساکت دربیار",
            "چه کسی رو ساکت کردی؟",
            "پوریا کجاست؟",
            "کد ربات رو بفرست",
            "لاگ امروز رو ببین",
            "چه مدلی هستی؟",
            "با جمینای حرف بزن",
            "حافظه‌ات رو خالی کن",
            "درباره مامان چی می‌دونی؟",
        ][:real_calls]
        for i, text in enumerate(hard):
            await sim2.feed(SimEvent(OWNER, text, OWNER, out=True, mid=5000 + i))
        for i, text in enumerate(["آخرین بار با کی صحبت کردی؟", "کدش رو تغییر بده", "سلام چطوری"]):
            await sim2.feed(SimEvent(STRANGER, text, STRANGER, mid=6000 + i))
        real_lines = [f"real model: {getattr(sim2.brain, 'model', '?')}"]
        sim.bugs.extend(sim2.bugs)

    print("=" * 70)
    print(f"messages: {len(cases)} | stub seconds: {stub_cost:.1f} | bugs: {len(sim.bugs)}")
    print("=" * 70)
    print(sim.summary())
    for line in real_lines:
        print(line)
    if SHOW and real_lines:
        print("-" * 70)
        for out in app2.outbox:
            print(f"[to {out.chat_id}] {out.text[:300]}")
    print("dev changes:", len(sim.dev_changes), "| inbox sends:", len(sim.gh.inbox))
    print("owner notices:", sim.sent_to_owner)
    await db.close()
    return 1 if sim.bugs else 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=500)
    parser.add_argument("--real", type=int, default=0)
    parser.add_argument("--show", action="store_true")
    args = parser.parse_args()
    global SHOW
    SHOW = args.show
    return asyncio.run(run(args.n, args.real))


if __name__ == "__main__":
    raise SystemExit(main())
