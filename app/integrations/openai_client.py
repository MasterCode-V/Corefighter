"""OpenAI integration: image analysis, article generation and embeddings.

All responses that must be structured are requested as JSON and parsed
defensively so a malformed model response surfaces as a job failure/retry
rather than corrupting the database.
"""
from __future__ import annotations

import base64
import json
from typing import Any, List, Optional

from openai import AsyncOpenAI, BadRequestError
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)


class UsageMeter:
    """Adds up tokens and web-search calls for one job (cost tracking)."""

    def __init__(self) -> None:
        self.by_model: dict[str, dict[str, int]] = {}
        self.web_searches = 0

    def add(self, model: str, input_tokens: int, output_tokens: int, searches: int = 0) -> None:
        row = self.by_model.setdefault(model, {"input_tokens": 0, "output_tokens": 0, "calls": 0})
        row["input_tokens"] += int(input_tokens or 0)
        row["output_tokens"] += int(output_tokens or 0)
        row["calls"] += 1
        self.web_searches += int(searches or 0)

    def summary(self) -> dict:
        return {"by_model": self.by_model, "web_searches": self.web_searches}


class OpenAIClient:
    def __init__(self) -> None:
        self._client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY)

    # ------------------------------------------------------------------
    # Image analysis (workflow 4)
    # ------------------------------------------------------------------
    @retry(stop=stop_after_attempt(2), wait=wait_exponential(multiplier=1, min=2, max=10))
    async def analyze_images(
        self,
        images: List[bytes],
        content_types: List[str],
        hint: Optional[str] = None,
    ) -> dict:
        """Extract structured product information from product images."""
        system = (
            "あなたは日本のリユースショップ（買取店）の商品登録アシスタントです。"
            "渡された商品写真を解析し、商品情報を構造化して抽出します。"
            "回答はJSONのみで返してください。"
        )
        instruction = (
            "商品情報を抽出してください。分からない項目は null にします。"
            "次のキーを持つJSONで回答してください："
            "manufacturer, product_name, model_number, category, condition, "
            "characteristics（短い文字列の配列）, products（配列）。"
            "products の各要素は次のキーを持ちます：manufacturer, product_name, "
            "model_number, category, condition, quantity（整数）, quantity_unit"
            "（点・台・本・巻などの日本語の助数詞）, characteristics（短い文字列の配列）。\n"
            "【最重要】1枚の写真に複数の商品が写っている場合：\n"
            "- 別々の商品が複数写っている場合は、商品ごとに必ず products の要素を1つずつ返します。1つの要素にまとめないこと。\n"
            "- 電線・ケーブルは、メーカーと商品の種類が同じに見えても、サイズや芯数が違えば別の商品です。"
            "例：同じ写真に 2×1.6mm と 3×1.6mm がある → products は2要素"
            "（どちらにもメーカー、商品名、サイズ・規格、それぞれの数量を入れる）。"
            "2×2.0 と 3×2.0、並んでいる VVF / VCTF / IV / CV の巻なども同じです。\n"
            "- すべての巻・箱・束のラベルと印字を読み、種類ごとに分けて数えます（quantity は種類ごとの数量）。\n"
            "- 商品が1つだけ写っている場合は、1要素の配列を返します。\n"
            "- 最上位の項目には最初の（主な）商品の内容を入れます。その場合も products には写っている商品をすべて入れます。\n"
            "- 悪い例（禁止）：product_name を「VVFケーブル 2×1.6 / 3×1.6」として1要素にまとめる、サイズの違うものの数量を合計する。\n"
            "- 良い例（2巻写っている場合）：\n"
            '  "products": [\n'
            '    {"manufacturer":"富士電線","product_name":"VVFケーブル",'
            '"model_number":"2×1.6mm","category":"VVFケーブル",'
            '"quantity":1,"quantity_unit":"巻","characteristics":[]},\n'
            '    {"manufacturer":"富士電線","product_name":"VVFケーブル",'
            '"model_number":"3×1.6mm","category":"VVFケーブル",'
            '"quantity":1,"quantity_unit":"巻","characteristics":[]}\n'
            "  ]\n"
            "product_name と category は必ず日本語で書きます（記事タイトルと検索キーワードが日本語のため）："
            "例 コンディショナー、電動ドライバ、VVFケーブル。パッケージに印字された英単語をそのまま使わないこと。"
            "category の書き方では 電線 / VVFケーブル / VCTF / IV / CV / ケーブル を同じ電線の仲間として扱いますが、"
            "サイズが違うものは別の商品に分けます。"
            "manufacturer と model_number は印字されているとおりに書きます。"
        )
        if hint:
            instruction += f"\nスタッフからの補足情報：{hint}"

        content: List[dict[str, Any]] = [{"type": "text", "text": instruction}]
        for data, ctype in zip(images, content_types):
            b64 = base64.b64encode(data).decode()
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{ctype or 'image/jpeg'};base64,{b64}"},
                }
            )

        response = await self._client.chat.completions.create(
            model=settings.OPENAI_VISION_MODEL,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": content},
            ],
            response_format={"type": "json_object"},
            temperature=0.2,
        )
        return _parse_json(response.choices[0].message.content)

    # ------------------------------------------------------------------
    # Article generation (workflows 5 & 8)
    # ------------------------------------------------------------------
    @retry(stop=stop_after_attempt(2), wait=wait_exponential(multiplier=1, min=2, max=10))
    async def generate_article(self, system_prompt: str, user_prompt: str) -> dict:
        """Generate buyersbox-style article body JSON.

        Temperature is kept moderate so structure matches live EXPERIENCE
        articles while still allowing persona flavour.
        """
        response = await self._client.chat.completions.create(
            model=settings.OPENAI_TEXT_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format={"type": "json_object"},
            temperature=settings.OPENAI_TEMPERATURE,
            max_tokens=settings.OPENAI_MAX_TOKENS,
            top_p=settings.OPENAI_TOP_P,
            frequency_penalty=settings.OPENAI_FREQUENCY_PENALTY,
            presence_penalty=settings.OPENAI_PRESENCE_PENALTY,
        )
        return _parse_json(response.choices[0].message.content)

    # ------------------------------------------------------------------
    # Embeddings (workflows 7 & 15)
    # ------------------------------------------------------------------
    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=10))
    async def embed(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        response = await self._client.embeddings.create(
            model=settings.OPENAI_EMBEDDING_MODEL,
            input=texts,
        )
        return [item.embedding for item in response.data]


    # ------------------------------------------------------------------
    # NEWS research (Phase 3): Responses API + web_search tool
    # ------------------------------------------------------------------
    @retry(
        stop=stop_after_attempt(2),
        wait=wait_exponential(multiplier=2, min=4, max=20),
        # Ordinary errors only. A cancellation (the job's time limit, the
        # worker stopping) is not an ``Exception``: retrying it would keep the
        # job alive and pay for a second search nobody waits for.
        retry=retry_if_exception(
            lambda exc: isinstance(exc, Exception) and not isinstance(exc, BadRequestError)),
    )
    async def web_research(self, instructions: str, prompt: str,
                           meter: Optional[UsageMeter] = None,
                           domains: tuple[str, ...] = (), query: str = "") -> tuple[dict, list[dict]]:
        """Run a web-search-backed research prompt.

        ``query``: the words to search for. A model without reasoning hands its
        whole input to the search engine, so with a query the prompt (rules,
        names to leave out, output format) goes with the instructions instead.

        Returns ``(parsed_json, citations)`` where citations are the
        ``url_citation`` annotations ``[{url, title}]`` from the answer. JSON
        mode is not combined with the search tool (not supported on every
        model), so the JSON is requested in the prompt and parsed leniently.
        """
        if query:
            instructions, prompt = f"{instructions}\n\n{prompt}", query
        tool_type = settings.OPENAI_WEB_SEARCH_TOOL or "web_search"
        if domains and tool_type != "web_search":
            raise ValueError("domains need the web_search tool")
        try:
            response = await self._create_research(instructions, prompt, tool_type, domains=domains)
        except BadRequestError as exc:
            if "tool_choice" in str(exc):
                logger.warning("tool_choice=required rejected (%s); searching with auto", exc)
                response = await self._create_research(
                    instructions, prompt, tool_type, force=False, domains=domains)
            elif domains or tool_type == "web_search_preview" or "web_search" not in str(exc):
                raise
            else:
                logger.warning("web_search rejected (%s); retrying with web_search_preview", exc)
                response = await self._create_research(instructions, prompt, "web_search_preview")

        citations: list[dict] = []
        searches = sum(1 for item in response.output or [] if getattr(item, "type", "") == "web_search_call")
        if meter is not None and response.usage is not None:
            meter.add(response.model or settings.OPENAI_RESEARCH_MODEL, response.usage.input_tokens,
                      response.usage.output_tokens, searches)
        logger.info("web_research: %s searches for %r, usage=%s", searches, prompt[:120], response.usage)
        for item in response.output or []:
            if getattr(item, "type", "") != "message":
                continue
            for content in getattr(item, "content", None) or []:
                for ann in getattr(content, "annotations", None) or []:
                    if getattr(ann, "type", "") == "url_citation" and getattr(ann, "url", ""):
                        citations.append({"url": ann.url, "title": getattr(ann, "title", "") or ""})
        return _parse_json(response.output_text), citations

    async def _create_research(self, instructions: str, prompt: str, tool_type: str,
                               force: bool = True, domains: tuple[str, ...] = ()):
        # force: the model must actually search (otherwise it may answer from
        # memory and return candidates without any source page).
        return await self._client.responses.create(
            model=settings.OPENAI_RESEARCH_MODEL,
            instructions=instructions,
            input=prompt,
            tools=[{
                "type": tool_type,
                # A search limited to a few sites is a quick lookup.
                **({"filters": {"allowed_domains": list(domains)}} if domains else {}),
                "search_context_size": "low" if domains else "medium",
                "user_location": {
                    "type": "approximate",
                    "country": "JP",
                    "region": "Hokkaido",
                    "city": "Sapporo",
                    "timezone": "Asia/Tokyo",
                },
            }],
            tool_choice="required" if force else "auto",
            max_output_tokens=8000,
            timeout=300,
        )

    @retry(stop=stop_after_attempt(2), wait=wait_exponential(multiplier=1, min=2, max=10))
    async def chat_json(self, system_prompt: str, user_prompt: str, *,
                        temperature: float = 0.5, max_tokens: int = 1800,
                        meter: Optional[UsageMeter] = None) -> dict:
        """Plain JSON-mode chat completion (NEWS writer, same-property check)."""
        response = await self._client.chat.completions.create(
            model=settings.OPENAI_TEXT_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format={"type": "json_object"},
            temperature=temperature,
            max_tokens=max_tokens,
        )
        if meter is not None and response.usage is not None:
            meter.add(response.model or settings.OPENAI_TEXT_MODEL, response.usage.prompt_tokens,
                      response.usage.completion_tokens)
        return _parse_json(response.choices[0].message.content)

    @retry(
        stop=stop_after_attempt(2),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        # Asking again would get the same answer for a request the service
        # rejects (400) or a picture the model declines to describe.
        retry=retry_if_exception(
            lambda exc: isinstance(exc, Exception) and not isinstance(exc, (BadRequestError, AIRefused))),
    )
    async def vision_json(self, system_prompt: str, user_prompt: str, images: List[bytes],
                          content_types: List[str], *, temperature: float = 0.2,
                          max_tokens: int = 3000, detail: str = "high",
                          meter: Optional[UsageMeter] = None) -> dict:
        """JSON-mode chat completion that looks at pictures (NEWS staff blog)."""
        content: List[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
        for data, ctype in zip(images, content_types):
            b64 = base64.b64encode(data).decode()
            content.append({
                "type": "image_url",
                "image_url": {"url": f"data:{ctype or 'image/jpeg'};base64,{b64}", "detail": detail},
            })
        response = await self._client.chat.completions.create(
            model=settings.OPENAI_VISION_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": content},
            ],
            response_format={"type": "json_object"},
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=180,
        )
        if meter is not None and response.usage is not None:
            meter.add(response.model or settings.OPENAI_VISION_MODEL, response.usage.prompt_tokens,
                      response.usage.completion_tokens)
        message = response.choices[0].message
        if getattr(message, "refusal", None) and not message.content:
            raise AIRefused(str(message.refusal))
        return _parse_json(message.content)


class AIRefused(ValueError):
    """The model declined to answer (for example a photo it will not describe)."""


def _parse_json(raw: Optional[str]) -> dict:
    if not raw:
        raise ValueError("OpenAIからの応答が空でした")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # Research answers may wrap the JSON in prose or a ```json fence.
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end != -1:
            return json.loads(raw[start : end + 1])
        raise


openai_client = OpenAIClient()
