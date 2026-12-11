"""DeepSeek ba'zan vosita chaqiruvini tool_calls o'rniga matn ichida DSML belgilari bilan qaytaradi:

    <｜DSML｜function_calls>
    <｜DSML｜invoke name="read_telegram_channel">
    <｜DSML｜parameter name="channel" string="true">n8n</｜DSML｜parameter>
    </｜DSML｜invoke>
    </｜DSML｜function_calls>

Bu modul shunday matndan chaqiruvlarni ajratib oladi va foydalanuvchiga xom belgilarni yubormaslik
uchun matnni tozalaydi.
"""

import json
import re
import uuid

# "｜" (to'liq kenglikdagi) yoki oddiy "|" belgilari, bir yoki bir nechta, bo'shliqlar bilan
_BAR = r"\s*[｜|]+\s*"
_TAG = rf"<{_BAR}DSML{_BAR}"
_END = rf"</{_BAR}DSML{_BAR}"

_INVOKE_RE = re.compile(
    rf'{_TAG}invoke\s+name\s*=\s*"([^"]+)"\s*>(.*?){_END}invoke\s*>', re.S
)
_PARAM_RE = re.compile(
    rf'{_TAG}parameter\s+name\s*=\s*"([^"]+)"(?:\s+string\s*=\s*"(true|false)")?\s*>(.*?){_END}parameter\s*>',
    re.S,
)
# Har qanday DSML teg (ochuvchi yoki yopuvchi)
_ANY_TAG_RE = re.compile(rf"</?{_BAR}DSML{_BAR}[^>]*>", re.S)
_BLOCK_RE = re.compile(rf"{_TAG}(?:function_)?calls\s*>.*?(?:{_END}(?:function_)?calls\s*>|$)", re.S)


def has_markup(text: str | None) -> bool:
    return bool(text) and "DSML" in text and bool(_ANY_TAG_RE.search(text))


def _value(raw: str, is_string: str | None):
    raw = raw.strip()
    if is_string == "true":
        return raw
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def parse_calls(text: str) -> list[dict]:
    """Matndagi DSML chaqiruvlarini OpenAI formatidagi tool_calls ro'yxatiga aylantiradi."""
    calls = []
    for name, body in _INVOKE_RE.findall(text or ""):
        args = {p: _value(v, s) for p, s, v in _PARAM_RE.findall(body)}
        calls.append(
            {
                "id": f"call_{uuid.uuid4().hex[:12]}",
                "type": "function",
                "function": {"name": name.strip(), "arguments": json.dumps(args, ensure_ascii=False)},
            }
        )
    return calls


def strip_markup(text: str | None) -> str:
    """DSML bloklari va qolgan teglarni olib tashlaydi."""
    if not text:
        return ""
    text = _BLOCK_RE.sub("", text)
    text = _ANY_TAG_RE.sub("", text)
    return text.strip()


_START_RE = re.compile(r"<\s*[｜|]")


def visible_prefix(text: str) -> str:
    """Oqim (streaming) paytida: DSML belgilari boshlangan joygacha bo'lgan matn.

    "<｜" yoki "<|" ko'rinsa, undan keyingi qism foydalanuvchiga ko'rsatilmaydi.
    """
    m = _START_RE.search(text)
    return text[: m.start()] if m else text
