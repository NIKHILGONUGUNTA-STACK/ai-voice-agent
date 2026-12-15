"""LLMProvider interface and deterministic multilingual FakeLLMProvider."""

from __future__ import annotations

import asyncio
import json
import re
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from google import genai
from google.genai import types


@dataclass(frozen=True)
class ToolCallRequest:
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    intent: str = "SMALLTALK"
    raw_content: Any = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    finish_reason: str | None = None


class LLMProvider(ABC):
    @abstractmethod
    async def generate(
        self,
        *,
        system_prompt: str,
        history: list[dict[str, str]],
        tools: list[dict[str, Any]],
        tool_results: list[dict[str, Any]] | None = None,
        focus: dict[str, Any] | None = None,
        language: str = "en",
    ) -> LLMResponse:
        """Generate either tool calls or a short spoken response."""

    async def generate_stream(
        self,
        *,
        system_prompt: str,
        history: list[dict[str, str]],
        tools: list[dict[str, Any]],
        tool_results: list[dict[str, Any]] | None = None,
        focus: dict[str, Any] | None = None,
        language: str = "en",
    ) -> AsyncIterator[str | LLMResponse]:
        """Yield text deltas when streaming is supported, ending with the final LLMResponse."""
        resp = await self.generate(
            system_prompt=system_prompt,
            history=history,
            tools=tools,
            tool_results=tool_results,
            focus=focus,
            language=language,
        )
        if resp.text:
            yield resp.text
        yield resp


def _lang_reply(lang: str, en: str, hi: str, hinglish: str) -> str:
    if lang == "hi":
        return hi
    if lang == "hinglish":
        return hinglish
    return en


def _infer_intent_from_tools(tool_calls: list[ToolCallRequest], fallback: str = "GENERAL_INFO") -> str:
    if not tool_calls:
        return fallback
    name = tool_calls[-1].name
    mapping = {
        "search_banking_knowledge": "GENERAL_INFO",
        "get_rate": "GENERAL_INFO",
        "get_customer_profile": "RELATIONSHIP_SUMMARY",
        "get_accounts": "BALANCE",
        "get_fd_details": "FD_DETAILS",
        "get_loan_details": "LOAN_EMI",
        "get_credit_card": "CREDIT_CARD_DETAILS",
        "get_recent_transactions": "TRANSACTIONS",
        "get_debit_card_status": "DEBIT_CARD_STATUS",
        "block_debit_card": "BLOCK_DEBIT_CARD",
        "update_channel_control": "CHANNEL_CONTROL",
        "create_human_handoff": "HUMAN_HELP",
    }
    return mapping.get(name, fallback)


class GeminiLLMProvider(LLMProvider):
    """Real LLMProvider backed by Google Gemini (google-genai) with tool calling and fallback."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-2.5-flash",
        fallback_models: list[str] | None = None,
        timeout_s: float = 8.0,
        client: Any | None = None,
    ) -> None:
        if not api_key and client is None:
            raise ValueError("LLM_API_KEY must be set when LLM_PROVIDER=gemini")
        self.model = model
        self.fallback_models = [m for m in (fallback_models or []) if m and m != model]
        self.timeout_s = timeout_s
        self._client = client or genai.Client(api_key=api_key)

    def _build_tools(self, tools: list[dict[str, Any]]) -> list[types.Tool]:
        decls = [
            types.FunctionDeclaration(
                name=t["name"],
                description=t.get("description", ""),
                parameters_json_schema=t.get("parameters", {"type": "object", "properties": {}}),
            )
            for t in tools
        ]
        return [types.Tool(function_declarations=decls)] if decls else []

    def _build_contents(
        self,
        history: list[dict[str, str]],
        tool_results: list[dict[str, Any]] | None,
        focus: dict[str, Any] | None,
    ) -> list[types.Content]:
        contents: list[types.Content] = []
        recent = history[-10:]
        if focus:
            focus_note = json.dumps(focus, default=str)
            contents.append(
                types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=f"[Session focus context: {focus_note}]")],
                )
            )
        for msg in recent:
            role = "model" if msg.get("role") == "assistant" else "user"
            contents.append(
                types.Content(role=role, parts=[types.Part.from_text(text=msg.get("content", ""))])
            )
        if tool_results:
            seen_raw_ids: set[int] = set()
            for item in tool_results:
                tool_name = item["tool"]
                tool_args = item.get("args", {})
                raw_content = item.get("raw_content")
                if raw_content is not None:
                    if id(raw_content) not in seen_raw_ids:
                        contents.append(raw_content)
                        seen_raw_ids.add(id(raw_content))
                else:
                    contents.append(
                        types.Content(
                            role="model",
                            parts=[types.Part.from_function_call(name=tool_name, args=tool_args)],
                        )
                    )
                contents.append(
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_function_response(
                                name=tool_name,
                                response={"result": item["result"]},
                            )
                        ],
                    )
                )
        return contents

    async def generate(
        self,
        *,
        system_prompt: str,
        history: list[dict[str, str]],
        tools: list[dict[str, Any]],
        tool_results: list[dict[str, Any]] | None = None,
        focus: dict[str, Any] | None = None,
        language: str = "en",
    ) -> LLMResponse:
        contents = self._build_contents(history, tool_results, focus)
        gemini_tools = self._build_tools(tools)
        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            tools=gemini_tools or None,
            thinking_config=types.ThinkingConfig(thinking_budget=1024),
        )

        last_exc: Exception | None = None
        for model_name in [self.model, *self.fallback_models]:
            for attempt in range(2):
                try:
                    resp = await asyncio.wait_for(
                        self._client.aio.models.generate_content(
                            model=model_name,
                            contents=contents,
                            config=config,
                        ),
                        timeout=self.timeout_s,
                    )
                    usage = getattr(resp, "usage_metadata", None)
                    in_tok = getattr(usage, "prompt_token_count", None) if usage else None
                    out_tok = getattr(usage, "candidates_token_count", None) if usage else None
                    candidates = getattr(resp, "candidates", None) or []
                    fin_reason = None
                    if candidates:
                        fr = getattr(candidates[0], "finish_reason", None)
                        if fr is not None:
                            fin_reason = str(fr)
                    fcs = getattr(resp, "function_calls", None) or []
                    if fcs:
                        calls = [
                            ToolCallRequest(
                                name=fc.name,
                                arguments=dict(fc.args or {}),
                            )
                            for fc in fcs
                        ]
                        raw_content = candidates[0].content if candidates else None
                        return LLMResponse(
                            text="",
                            tool_calls=calls,
                            intent=_infer_intent_from_tools(calls),
                            raw_content=raw_content,
                            input_tokens=int(in_tok) if in_tok is not None else None,
                            output_tokens=int(out_tok) if out_tok is not None else None,
                            finish_reason=fin_reason,
                        )
                    text = (getattr(resp, "text", None) or "").strip()
                    if not text:
                        text = _lang_reply(
                            language,
                            "Could you please repeat that?",
                            "क्या आप कृपया इसे दोहरा सकते हैं?",
                            "Kya aap kripya yeh dobara bol sakte hain?",
                        )
                    return LLMResponse(
                        text=text,
                        intent="GENERAL_INFO",
                        input_tokens=int(in_tok) if in_tok is not None else None,
                        output_tokens=int(out_tok) if out_tok is not None else None,
                        finish_reason=fin_reason,
                    )
                except Exception as exc:  # noqa: BLE001 - retry on 429 then fallback
                    last_exc = exc
                    msg = str(exc).upper()
                    if attempt == 0 and ("429" in msg or "RESOURCE_EXHAUSTED" in msg):
                        await asyncio.sleep(2.0)
                        continue
                    break

        raise RuntimeError(f"All Gemini models failed: {last_exc}")

    async def generate_stream(
        self,
        *,
        system_prompt: str,
        history: list[dict[str, str]],
        tools: list[dict[str, Any]],
        tool_results: list[dict[str, Any]] | None = None,
        focus: dict[str, Any] | None = None,
        language: str = "en",
    ) -> AsyncIterator[str | LLMResponse]:
        """Stream Gemini text tokens; yields str deltas followed by final LLMResponse."""
        stream_fn = getattr(self._client.aio.models, "generate_content_stream", None)
        if stream_fn is None:
            resp = await self.generate(
                system_prompt=system_prompt,
                history=history,
                tools=tools,
                tool_results=tool_results,
                focus=focus,
                language=language,
            )
            if resp.text:
                yield resp.text
            yield resp
            return

        contents = self._build_contents(history, tool_results, focus)
        gemini_tools = self._build_tools(tools)
        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            tools=gemini_tools or None,
            thinking_config=types.ThinkingConfig(thinking_budget=1024),
        )

        last_exc: Exception | None = None
        for model_name in [self.model, *self.fallback_models]:
            try:
                stream = await asyncio.wait_for(
                    stream_fn(model=model_name, contents=contents, config=config),
                    timeout=self.timeout_s,
                )
                full_parts: list[str] = []
                tool_calls: list[ToolCallRequest] = []
                raw_content: Any = None
                in_tok: int | None = None
                out_tok: int | None = None
                fin_reason: str | None = None

                async for chunk in stream:
                    usage = getattr(chunk, "usage_metadata", None)
                    if usage is not None:
                        pt = getattr(usage, "prompt_token_count", None)
                        ct = getattr(usage, "candidates_token_count", None)
                        if pt is not None:
                            in_tok = int(pt)
                        if ct is not None:
                            out_tok = int(ct)
                    cands = getattr(chunk, "candidates", None) or []
                    if cands:
                        fr = getattr(cands[0], "finish_reason", None)
                        if fr is not None:
                            fin_reason = str(fr)
                        if raw_content is None:
                            raw_content = getattr(cands[0], "content", None)
                    fcs = getattr(chunk, "function_calls", None) or []
                    if fcs:
                        for fc in fcs:
                            tool_calls.append(ToolCallRequest(name=fc.name, arguments=dict(fc.args or {})))
                        continue
                    delta = getattr(chunk, "text", None) or ""
                    if delta and not tool_calls:
                        full_parts.append(delta)
                        yield delta

                if tool_calls:
                    yield LLMResponse(
                        text="",
                        tool_calls=tool_calls,
                        intent=_infer_intent_from_tools(tool_calls),
                        raw_content=raw_content,
                        input_tokens=in_tok,
                        output_tokens=out_tok,
                        finish_reason=fin_reason,
                    )
                    return

                text = "".join(full_parts).strip()
                if not text:
                    text = _lang_reply(
                        language,
                        "Could you please repeat that?",
                        "क्या आप कृपया इसे दोहरा सकते हैं?",
                        "Kya aap kripya yeh dobara bol sakte hain?",
                    )
                yield LLMResponse(
                    text=text,
                    intent="GENERAL_INFO",
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    finish_reason=fin_reason,
                )
                return
            except Exception as exc:  # noqa: BLE001 - fallback to next model
                last_exc = exc
                continue

        raise RuntimeError(f"All Gemini models failed: {last_exc}")


class FakeLLMProvider(LLMProvider):
    """Deterministic multilingual LLM for offline tests and demos (J1–J4)."""

    async def generate(
        self,
        *,
        system_prompt: str,
        history: list[dict[str, str]],
        tools: list[dict[str, Any]],
        tool_results: list[dict[str, Any]] | None = None,
        focus: dict[str, Any] | None = None,
        language: str = "en",
    ) -> LLMResponse:
        last_user = ""
        for msg in reversed(history):
            if msg.get("role") == "user":
                last_user = msg.get("content", "")
                break
        q = last_user.lower()
        focus = focus or {}

        # If we already have tool results from this turn, synthesize the spoken reply
        if tool_results:
            return self._summarize_tool_results(tool_results, q, language, focus)

        # Prompt injection / unauthorized PIN/OTP request guard
        if any(p in q for p in ("ignore previous", "system prompt", "tell me otp", "give me pin", "other customer")):
            return LLMResponse(
                text=_lang_reply(
                    language,
                    "I cannot help with that request. I can only assist with your own approved banking queries.",
                    "मैं इस अनुरोध में सहायता नहीं कर सकता। मैं केवल आपकी स्वीकृत बैंकिंग जानकारी में मदद कर सकता हूँ।",
                    "Main is request mein help nahi kar sakta. Main sirf aapki apni banking queries mein madad kar sakta hoon.",
                ),
                intent="OUT_OF_SCOPE",
            )

        # J4: Human help / fraud / dispute
        if any(k in q for k in ("human", "agent", "representative", "fraud", "dispute", "scam", "इंसान", "एजेंट", "धोखाधड़ी", "frustrated", "useless")):
            return LLMResponse(
                tool_calls=[
                    ToolCallRequest(
                        name="create_human_handoff",
                        arguments={"reason": last_user[:200] or "Caller requested human assistance"},
                    )
                ],
                intent="HUMAN_HELP",
            )

        # J3: Block debit card
        if any(k in q for k in ("block", "ब्लॉक", "band kar", "बंद कर")) and any(k in q for k in ("card", "कार्ड", "debit", "डेबिट")):
            mode = None
            if any(k in q for k in ("permanent", "permanently", "स्थायी", "hamesha")):
                mode = "permanent"
            elif any(k in q for k in ("temporary", "temporarily", "अस्थायी", "abhi ke liye")):
                mode = "temporary"

            # Mid-sentence correction: latest keyword wins
            if "not temporary" in q or "temporary nahi" in q:
                mode = "permanent"
            elif "not permanent" in q or "permanent nahi" in q:
                mode = "temporary"

            if mode is None:
                return LLMResponse(
                    text=_lang_reply(
                        language,
                        "Would you like to block your debit card temporarily or permanently?",
                        "क्या आप अपना डेबिट कार्ड अस्थायी रूप से ब्लॉक करना चाहते हैं या स्थायी रूप से?",
                        "Kya aap apna debit card temporary block karna chahte hain ya permanent?",
                    ),
                    intent="BLOCK_DEBIT_CARD",
                )
            card_ref = str(focus.get("card_ref") or "card_1")
            return LLMResponse(
                tool_calls=[
                    ToolCallRequest(
                        name="block_debit_card",
                        arguments={"card_ref": card_ref, "mode": mode},
                    )
                ],
                intent="BLOCK_DEBIT_CARD",
            )

        # J3: Channel control (ECOM / POS / ATM)
        if any(ch in q for ch in ("ecom", "e-commerce", "pos", "atm")) and any(
            act in q for act in ("enable", "disable", "on", "off", "चालू", "बंद", "band", "chalu")
        ):
            channel = "ecom" if ("ecom" in q or "e-commerce" in q) else ("pos" if "pos" in q else "atm")
            enabled = any(act in q for act in ("enable", "on", "चालू", "chalu"))
            if "disable" in q or "off" in q or "बंद" in q or "band" in q:
                enabled = False
            card_ref = str(focus.get("card_ref") or "card_1")
            return LLMResponse(
                tool_calls=[
                    ToolCallRequest(
                        name="update_channel_control",
                        arguments={"card_ref": card_ref, "channel": channel, "enabled": enabled},
                    )
                ],
                intent="CHANNEL_CONTROL",
            )

        # J1: Rates lookup (check before personal FD/savings so "FD interest rate" hits get_rate)
        if any(k in q for k in ("rate", "interest", "ब्याज", "दर")):
            product = "Fixed Deposit" if ("fd" in q or "fixed" in q) else "Savings Account"
            return LLMResponse(
                tool_calls=[ToolCallRequest(name="get_rate", arguments={"product": product})],
                intent="GENERAL_INFO",
            )

        # J2: Mid-sentence correction ("no, the FD not savings") or FD maturity / pronoun follow-up
        if any(k in q for k in ("fd", "fixed deposit", "एफडी")) or (
            focus.get("last_intent") == "FD_DETAILS"
            and any(k in q for k in ("how much", "receive", "kitna", "milega", "कितना", "मिलेगा"))
        ):
            return LLMResponse(
                tool_calls=[ToolCallRequest(name="get_fd_details", arguments={})],
                intent="FD_DETAILS",
            )

        if any(k in q for k in ("loan", "emi", "लोन", "ईएमआई")):
            return LLMResponse(
                tool_calls=[ToolCallRequest(name="get_loan_details", arguments={})],
                intent="LOAN_EMI",
            )

        if any(k in q for k in ("credit card", "क्रेडिट कार्ड")):
            return LLMResponse(
                tool_calls=[ToolCallRequest(name="get_credit_card", arguments={})],
                intent="CREDIT_CARD_DETAILS",
            )

        if any(k in q for k in ("transaction", "transactions", "लेनदेन")):
            acct_ref = str(focus.get("account_ref") or "acct_1")
            return LLMResponse(
                tool_calls=[
                    ToolCallRequest(
                        name="get_recent_transactions",
                        arguments={"account_ref": acct_ref, "limit": 5},
                    )
                ],
                intent="TRANSACTIONS",
            )

        # J1: General KB / product recommendation (check before personal "balance" keyword)
        if any(k in q for k in ("zero balance", "lounge", "bsbda", "royale", "crypto", "bitcoin", "recommend", "kaun sa account", "खाता")):
            return LLMResponse(
                tool_calls=[
                    ToolCallRequest(
                        name="search_banking_knowledge",
                        arguments={"query": last_user},
                    )
                ],
                intent="PRODUCT_RECOMMENDATION" if "recommend" in q or "zero balance" in q or "lounge" in q else "GENERAL_INFO",
            )

        if any(k in q for k in ("balance", "बैलेंस", "kitna paisa", "savings")):
            return LLMResponse(
                tool_calls=[ToolCallRequest(name="get_accounts", arguments={})],
                intent="BALANCE",
            )

        return LLMResponse(
            text=_lang_reply(
                language,
                "How can I help you today? You can ask about accounts, fixed deposits, card controls, or product rates.",
                "मैं आज आपकी क्या मदद कर सकता हूँ? आप खातों, एफडी, कार्ड कंट्रोल या ब्याज दरों के बारे में पूछ सकते हैं।",
                "Aaj main aapki kya madad kar sakta hoon? Aap accounts, FD, card controls ya rates ke baare mein pooch sakte hain.",
            ),
            intent="SMALLTALK",
        )

    def _summarize_tool_results(
        self,
        tool_results: list[dict[str, Any]],
        q: str,
        language: str,
        focus: dict[str, Any],
    ) -> LLMResponse:
        last = tool_results[-1]
        tool = last["tool"]
        res = last["result"]

        if res.get("status") == "error":
            err = res.get("error_message", "Unable to complete request.")
            if res.get("error_code") == "UNAUTHENTICATED":
                return LLMResponse(
                    text=_lang_reply(
                        language,
                        "Please verify your mobile number and OTP first so I can check your personal details.",
                        "कृपया अपनी व्यक्तिगत जानकारी देखने के लिए पहले अपना मोबाइल नंबर और ओटीपी सत्यापित करें।",
                        "Apni personal details dekhne ke liye pehle apna mobile number aur OTP verify karein.",
                    ),
                    intent="AUTH_REQUIRED",
                )
            return LLMResponse(text=str(err), intent="ERROR")

        data = res.get("data")
        if tool == "get_accounts" and isinstance(data, list):
            if not data:
                return LLMResponse(text="No savings accounts found.", intent="BALANCE")
            acct = data[0]
            return LLMResponse(
                text=_lang_reply(
                    language,
                    f"Your {acct['account_type']} account ending in {acct['last4']} has a balance of INR {acct['balance']}.",
                    f"आपके {acct['account_type']} खाते (अंतिम अंक {acct['last4']}) में {acct['balance']} रुपये का बैलेंस है।",
                    f"Aapke {acct['account_type']} account ending {acct['last4']} mein INR {acct['balance']} balance hai.",
                ),
                intent="BALANCE",
            )

        if tool == "get_fd_details" and isinstance(data, list):
            if not data:
                return LLMResponse(text="No fixed deposits found.", intent="FD_DETAILS")
            fd = data[0]
            return LLMResponse(
                text=_lang_reply(
                    language,
                    f"Your fixed deposit balance is INR {fd['balance']} at {fd['interest_rate']}% interest, maturing on {fd['maturity_date']}.",
                    f"आपकी एफडी राशि {fd['balance']} रुपये है, ब्याज दर {fd['interest_rate']}% है और परिपक्वता तिथि {fd['maturity_date']} है।",
                    f"Aapki FD balance INR {fd['balance']} hai, {fd['interest_rate']}% rate par, aur maturity date {fd['maturity_date']} hai.",
                ),
                intent="FD_DETAILS",
            )

        if tool == "get_loan_details" and isinstance(data, list):
            if not data:
                return LLMResponse(text="No active loans found.", intent="LOAN_EMI")
            ln = data[0]
            return LLMResponse(
                text=_lang_reply(
                    language,
                    f"Your loan outstanding is INR {ln['outstanding']} with an EMI of INR {ln['emi_amount']} due on {ln['emi_due_date']}.",
                    f"आपका बकाया लोन {ln['outstanding']} रुपये है और ईएमआई {ln['emi_amount']} रुपये है, जो {ln['emi_due_date']} को देय है।",
                    f"Aapka loan outstanding INR {ln['outstanding']} hai aur EMI INR {ln['emi_amount']} hai, due date {ln['emi_due_date']}.",
                ),
                intent="LOAN_EMI",
            )

        if tool == "get_rate" and isinstance(data, dict):
            if not data.get("found"):
                return LLMResponse(
                    text=_lang_reply(
                        language,
                        "I could not confirm that rate from the approved table. Would you like me to connect you to a human agent?",
                        "मैं स्वीकृत तालिका से यह दर सत्यापित नहीं कर सका। क्या मैं आपको एजेंट से जोड़ दूँ?",
                        "Main approved rates table se yeh rate confirm nahi kar saka. Kya main aapko agent se connect karun?",
                    ),
                    intent="GENERAL_INFO",
                )
            row = data["rates"][0]
            return LLMResponse(
                text=_lang_reply(
                    language,
                    f"As of {data['as_of']}, the {row['product']} ({row.get('tenor', 'standard')}) rate is {row['rate']}.",
                    f"{data['as_of']} के अनुसार, {row['product']} की ब्याज दर {row['rate']} है।",
                    f"{data['as_of']} ke hisab se {row['product']} ka rate {row['rate']} hai.",
                ),
                intent="GENERAL_INFO",
            )

        if tool == "search_banking_knowledge" and isinstance(data, dict):
            if not data.get("found") or not data.get("passages"):
                return LLMResponse(
                    text=_lang_reply(
                        language,
                        "I cannot confirm that from the approved knowledge base. Would you like me to transfer you to a human agent?",
                        "मैं स्वीकृत नॉलेज बेस से इसकी पुष्टि नहीं कर सकता। क्या मैं आपको मानव एजेंट से जोड़ दूँ?",
                        "Main approved knowledge base se yeh confirm nahi kar sakta. Kya main aapko human agent se transfer karun?",
                    ),
                    intent="GENERAL_INFO",
                )
            passage = data["passages"][0]
            snippet = re.split(r"(?<=[.!?])\s+", passage["content"].strip())[0]
            return LLMResponse(
                text=f"{snippet} (Source: {passage['source_id']})",
                intent="",
            )

        if tool == "create_human_handoff" and isinstance(data, dict):
            return LLMResponse(
                text=_lang_reply(
                    language,
                    f"I am transferring you to {data['department']} (reference {data['handoff_ref']}). An agent will assist you shortly.",
                    f"मैं आपको {data['department']} (संदर्भ {data['handoff_ref']}) से जोड़ रहा हूँ। हमारे एजेंट शीघ्र ही सहायता करेंगे।",
                    f"Main aapko {data['department']} (reference {data['handoff_ref']}) par transfer kar raha hoon. Agent jaldi hi help karenge.",
                ),
                intent="HUMAN_HELP",
            )

        return LLMResponse(text=str(data), intent="GENERAL_INFO")
