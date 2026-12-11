"""Ishonchli manbalardan internetda qidirish (Tavily API).

Bot faqat TRUSTED_DOMAINS ro'yxatidagi saytlardan qidiradi va faqat shu saytlarning
sahifalarini o'qiydi. TAVILY_API_KEY bo'lmasa, qidiruv o'chiq turadi.
"""

import json
import logging
import os
from urllib.parse import urlparse

import httpx
from dotenv import load_dotenv

load_dotenv()

log = logging.getLogger("genty.search")

TAVILY_API_KEY = os.getenv("TAVILY_API_KEY", "")
TAVILY_URL = "https://api.tavily.com"

DEFAULT_TRUSTED_DOMAINS = [
    # Ensiklopediya va ma'lumotnoma
    "wikipedia.org", "britannica.com",
    # O'zbekiston: rasmiy va yangiliklar
    "gov.uz", "lex.uz", "president.uz", "stat.uz", "cbu.uz", "uza.uz",
    "kun.uz", "gazeta.uz", "daryo.uz", "podrobno.uz",
    # Xalqaro yangiliklar
    "reuters.com", "apnews.com", "bbc.com", "aljazeera.com",
    # Xalqaro tashkilotlar va fan
    "who.int", "un.org", "worldbank.org", "imf.org", "nature.com", "nih.gov",
    # Texnologiya
    "github.com", "stackoverflow.com", "developer.mozilla.org", "python.org",
]

TRUSTED_DOMAINS = [
    d.strip().lower()
    for d in os.getenv("TRUSTED_DOMAINS", ",".join(DEFAULT_TRUSTED_DOMAINS)).split(",")
    if d.strip()
]

MAX_PAGE_CHARS = 8000

ENABLED = bool(TAVILY_API_KEY)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "Ishonchli saytlardan internetda qidiradi. Yangiliklar, narxlar, sanalar, "
                "qonunlar, so'nggi voqealar va o'zing aniq bilmagan faktlar uchun ishlat."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Qidiruv so'rovi"},
                    "news": {
                        "type": "boolean",
                        "description": "So'nggi yangiliklar kerak bo'lsa true",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_page",
            "description": "Qidiruvda topilgan sahifaning to'liq matnini o'qiydi (faqat ishonchli saytlar).",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string", "description": "Sahifa manzili"}},
                "required": ["url"],
            },
        },
    },
]

_client = httpx.AsyncClient(
    timeout=30, headers={"Authorization": f"Bearer {TAVILY_API_KEY}"}
)


def is_trusted(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in TRUSTED_DOMAINS)


async def search_domains(query: str, domains: list[str], max_results: int = 10) -> list[dict]:
    """Berilgan saytlar ichida qidirish (masalan, Telegram kanal kataloglari)."""
    r = await _client.post(
        f"{TAVILY_URL}/search",
        json={"query": query, "max_results": max_results, "include_domains": domains},
    )
    r.raise_for_status()
    return r.json().get("results", [])


async def web_search(query: str, news: bool = False) -> dict:
    r = await _client.post(
        f"{TAVILY_URL}/search",
        json={
            "query": query,
            "topic": "news" if news else "general",
            "max_results": 5,
            "include_domains": TRUSTED_DOMAINS,
        },
    )
    r.raise_for_status()
    results = [
        {
            "title": x.get("title"),
            "url": x.get("url"),
            "snippet": x.get("content"),
            "published": x.get("published_date"),
        }
        for x in r.json().get("results", [])
        if is_trusted(x.get("url", ""))  # ikki marta tekshiramiz
    ]
    return {"results": results} if results else {"results": [], "note": "Ishonchli saytlarda hech narsa topilmadi"}


async def open_page(url: str) -> dict:
    if not is_trusted(url):
        return {"error": "Bu sayt ishonchli manbalar ro'yxatida emas, uni ochib bo'lmaydi."}
    r = await _client.post(f"{TAVILY_URL}/extract", json={"urls": [url]})
    r.raise_for_status()
    results = r.json().get("results", [])
    if not results:
        return {"error": "Sahifani o'qib bo'lmadi."}
    text = results[0].get("raw_content") or ""
    return {"url": url, "content": text[:MAX_PAGE_CHARS]}


async def run_tool(name: str, arguments: str) -> str:
    """Model chaqirgan vositani bajaradi va natijani JSON matn sifatida qaytaradi."""
    try:
        args = json.loads(arguments or "{}")
        if name == "web_search":
            result = await web_search(str(args["query"]), bool(args.get("news", False)))
        elif name == "open_page":
            result = await open_page(str(args["url"]))
        else:
            result = {"error": f"Noma'lum vosita: {name}"}
    except (json.JSONDecodeError, KeyError) as e:
        result = {"error": f"Noto'g'ri argumentlar: {e}"}
    except httpx.HTTPError as e:
        log.warning("Qidiruv xatosi: %s", e)
        result = {"error": "Qidiruv xizmati javob bermadi."}
    return json.dumps(result, ensure_ascii=False)
