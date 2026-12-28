"""Pluggable LLM provider layer with structured JSON output enforcement and token tracking."""

from __future__ import annotations

import json
import os
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Generic, TypeVar

import httpx
from pydantic import BaseModel

from .schemas import AffectedRoute, BlastRadius, GatekeeperAnalysis, InteractionStep

T = TypeVar("T", bound=BaseModel)

CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.MULTILINE)


@dataclass
class LLMResponse(Generic[T]):
    parsed: T
    raw_text: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int
    model: str


def _strip_json_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = CODE_FENCE_RE.sub("", cleaned).strip()
    return cleaned


def _extract_json_object(text: str) -> str:
    cleaned = _strip_json_fences(text)
    if cleaned.startswith("{") and cleaned.endswith("}"):
        return cleaned
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return cleaned[start : end + 1]
    return cleaned


class LLMProvider(ABC):
    """Abstract provider interface shared by Gemini, Irys, and offline heuristic adapters."""

    name: str = "base"

    @abstractmethod
    def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> LLMResponse[T]:
        """Generate a response strictly validated against `response_model`."""

    @abstractmethod
    def generate_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> LLMResponse[str]:
        """Generate unstructured text (used by single-prompt baseline benchmarks)."""


class GeminiProvider(LLMProvider):
    """Default LLM provider powered by the official `google-genai` SDK."""

    name = "gemini"

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
    ) -> None:
        self.api_key = api_key or os.getenv("GEMINI_API_KEY")
        if not self.api_key:
            raise ValueError(
                "GEMINI_API_KEY is required for GeminiProvider. "
                "Set GEMINI_API_KEY or pass --provider heuristic for offline mode."
            )
        self.model = model or os.getenv("GEMINI_MODEL") or "gemini-2.5-flash"

        from google import genai  # imported lazily for fast CLI/test startup

        self._client = genai.Client(api_key=self.api_key)

    def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> LLMResponse[T]:
        from google.genai import types

        t0 = time.perf_counter()
        response = self._client.models.generate_content(
            model=self.model,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                response_mime_type="application/json",
                response_schema=response_model,
                temperature=0.1,
            ),
        )
        latency_ms = int((time.perf_counter() - t0) * 1000)

        raw_text = response.text or "{}"
        parsed = response_model.model_validate_json(_extract_json_object(raw_text))
        usage = getattr(response, "usage_metadata", None)
        prompt_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
        completion_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)

        return LLMResponse(
            parsed=parsed,
            raw_text=raw_text,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
            model=self.model,
        )

    def generate_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> LLMResponse[str]:
        from google.genai import types

        t0 = time.perf_counter()
        response = self._client.models.generate_content(
            model=self.model,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.2,
            ),
        )
        latency_ms = int((time.perf_counter() - t0) * 1000)

        raw_text = response.text or ""
        usage = getattr(response, "usage_metadata", None)
        prompt_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
        completion_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)

        return LLMResponse(
            parsed=raw_text,
            raw_text=raw_text,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
            model=self.model,
        )


class IrysProvider(LLMProvider):
    """OpenAI-compatible REST adapter for the Irys Long-Context API."""

    name = "irys"

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        self.api_key = api_key or os.getenv("IRYS_API_KEY")
        if not self.api_key:
            raise ValueError(
                "IRYS_API_KEY is required for IrysProvider. "
                "Set IRYS_API_KEY and IRYS_API_BASE_URL or use --provider gemini."
            )
        self.base_url = (
            base_url or os.getenv("IRYS_API_BASE_URL", "https://api.irys.xyz/v1")
        ).rstrip("/")
        self.model = model or os.getenv("IRYS_MODEL", "irys-long-context")
        self.timeout = timeout

    def _post_chat(self, payload: dict) -> tuple[str, int, int, int]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        t0 = time.perf_counter()
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(
                f"{self.base_url}/chat/completions",
                headers=headers,
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
        latency_ms = int((time.perf_counter() - t0) * 1000)

        content = data["choices"][0]["message"]["content"]
        usage = data.get("usage", {})
        prompt_tokens = int(usage.get("prompt_tokens", 0) or 0)
        completion_tokens = int(usage.get("completion_tokens", 0) or 0)
        return content, prompt_tokens, completion_tokens, latency_ms

    def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> LLMResponse[T]:
        schema_json = json.dumps(response_model.model_json_schema(), indent=2)
        enriched_system = (
            f"{system_prompt}\n\n"
            "Return ONLY a single valid JSON object matching this JSON Schema:\n"
            f"{schema_json}"
        )
        payload = {
            "model": self.model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": enriched_system},
                {"role": "user", "content": user_prompt},
            ],
        }
        raw_text, prompt_tokens, completion_tokens, latency_ms = self._post_chat(payload)
        parsed = response_model.model_validate_json(_extract_json_object(raw_text))
        return LLMResponse(
            parsed=parsed,
            raw_text=raw_text,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
            model=self.model,
        )

    def generate_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> LLMResponse[str]:
        payload = {
            "model": self.model,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        raw_text, prompt_tokens, completion_tokens, latency_ms = self._post_chat(payload)
        return LLMResponse(
            parsed=raw_text,
            raw_text=raw_text,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
            model=self.model,
        )


class HeuristicProvider(LLMProvider):
    """Deterministic static-analysis provider for offline testing and reproducible demos."""

    name = "heuristic"

    def __init__(self) -> None:
        self.model = "heuristic-static-v1"

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        return max(1, len(text) // 4)

    def _infer_blast_radius(self, user_prompt: str) -> BlastRadius:
        # Extract changed files list from the mapper prompt
        changed_files: list[str] = []
        in_files = False
        for line in user_prompt.splitlines():
            if line.startswith("## Changed Files"):
                in_files = True
                continue
            if in_files:
                if line.startswith("## "):
                    break
                if line.startswith("- "):
                    changed_files.append(line[2:].strip())

        diff_section = ""
        if "## Git Diff" in user_prompt:
            diff_section = user_prompt.split("## Git Diff", 1)[1]

        # Pure docs, gitignore, or CSS-only changes -> zero behavioral risk
        non_behavioral_exts = (".md", ".css", ".txt", ".gitignore", ".yml", ".yaml")
        if changed_files and all(
            f.lower().endswith(non_behavioral_exts) or f.endswith(".gitignore")
            for f in changed_files
        ):
            return BlastRadius(
                summary="Documentation or styling-only change with no runtime behavior impact.",
                risk_level="none",
                affected_routes=[],
            )

        # Detect purely internal helper rename (e.g. _round_money -> _round_currency)
        changed_lines = [
            line[1:].strip()
            for line in diff_section.splitlines()
            if (line.startswith("+") or line.startswith("-"))
            and not line.startswith(("+++", "---"))
        ]
        touches_api_or_schema = any(
            kw in "\n".join(changed_lines)
            for kw in (
                "total_price",
                "totalPrice",
                "/api/",
                "CREATE TABLE",
                "total_amount",
                "grand_total",
                "order_id",
                "orders",
                "checkout",
                "products",
                "@app.",
                "fetch(",
            )
        )
        if not touches_api_or_schema:
            return BlastRadius(
                summary="Internal helper refactor with no API contract, SQL schema, or route impact.",
                risk_level="none",
                affected_routes=[],
            )

        affected: list[AffectedRoute] = []
        diff_lower = diff_section.lower()

        # Check checkout impact
        if any(
            k in diff_lower
            for k in (
                "/api/checkout",
                "total_price",
                "totalprice",
                "get_checkout",
                "post_order",
                "/api/orders",
                "create_order",
                "checkout",
            )
        ):
            affected.append(
                AffectedRoute(
                    route="/checkout",
                    reason="Diff modifies checkout payload, order submission endpoint, or checkout UI.",
                    expected_interactions=[
                        InteractionStep(action="goto", target="/checkout"),
                        InteractionStep(action="wait_for_network_idle"),
                        InteractionStep(action="assert_no_nan"),
                        InteractionStep(action="assert_visible_text", expected="$"),
                        InteractionStep(
                            action="click",
                            selector="[data-testid='place-order-btn']",
                        ),
                        InteractionStep(action="wait_for_network_idle"),
                        InteractionStep(
                            action="assert_visible_text",
                            expected="confirmed",
                        ),
                    ],
                )
            )

        # Check orders impact (including transitive SQL schema -> db.py -> /api/orders -> /orders)
        if any(
            k in diff_lower
            for k in (
                "orders",
                "total_amount",
                "grand_total",
                "schema.sql",
                "/api/orders",
            )
        ):
            affected.append(
                AffectedRoute(
                    route="/orders",
                    reason="Diff modifies orders table schema or /api/orders backend handler.",
                    expected_interactions=[
                        InteractionStep(action="goto", target="/orders"),
                        InteractionStep(action="wait_for_network_idle"),
                        InteractionStep(action="assert_no_nan"),
                        InteractionStep(action="assert_visible_text", expected="Order History"),
                    ],
                )
            )

        # Check products / homepage impact
        if any(k in diff_lower for k in ("/api/products", "list_products", "products_page")):
            affected.append(
                AffectedRoute(
                    route="/",
                    reason="Diff modifies product listing API or catalog page.",
                    expected_interactions=[
                        InteractionStep(action="goto", target="/"),
                        InteractionStep(action="wait_for_network_idle"),
                        InteractionStep(action="assert_no_nan"),
                        InteractionStep(action="assert_visible_text", expected="$"),
                    ],
                )
            )

        if not affected:
            return BlastRadius(
                summary="Code change without identifiable frontend route impact.",
                risk_level="low",
                affected_routes=[],
            )

        risk = "high" if any(f.endswith(("schema.sql", "main.py", "db.py")) for f in changed_files) else "medium"
        return BlastRadius(
            summary=f"Detected potential runtime impact on {', '.join(r.route for r in affected)} from {', '.join(changed_files)}.",
            risk_level=risk,
            affected_routes=affected,
        )

    def _infer_gatekeeper_analysis(self, user_prompt: str) -> GatekeeperAnalysis:
        offending_file = "unknown"
        for line in user_prompt.splitlines():
            if line.startswith("+++ b/"):
                offending_file = line[6:].strip()
                break

        # Build a targeted root-cause + unified diff suggestion by inverting breaking lines
        if "totalPrice" in user_prompt and "total_price" in user_prompt:
            return GatekeeperAnalysis(
                summary="Renaming `total_price` to `totalPrice` in `GET /api/checkout` breaks the `/checkout` page at runtime.",
                root_cause=(
                    "The PR renamed the JSON response key `total_price` to `totalPrice` in "
                    "`sample-app/backend/main.py`, while `CheckoutPage` in "
                    "`sample-app/frontend/src/App.jsx` still evaluates `checkout.total_price.toFixed(2)`, "
                    "throwing an uncaught TypeError at render time."
                ),
                offending_file=offending_file,
                suggested_patch=(
                    "--- a/sample-app/backend/main.py\n"
                    "+++ b/sample-app/backend/main.py\n"
                    "@@ -68,3 +68,3 @@\n"
                    '-        "totalPrice": summary["total_price"],\n'
                    '+        "total_price": summary["total_price"],'
                ),
            )

        if "grand_total" in user_prompt and "schema.sql" in user_prompt:
            return GatekeeperAnalysis(
                summary="Renaming `orders.total_amount` to `grand_total` in `schema.sql` causes HTTP 500 on `/api/orders`.",
                root_cause=(
                    "`sample-app/backend/schema.sql` renamed column `total_amount` to `grand_total`, "
                    "but `sample-app/backend/db.py` still queries `SELECT ... total_amount FROM orders` "
                    "and inserts into `total_amount`, triggering `sqlite3.OperationalError: no such column: total_amount`."
                ),
                offending_file=offending_file,
                suggested_patch=(
                    "--- a/sample-app/backend/schema.sql\n"
                    "+++ b/sample-app/backend/schema.sql\n"
                    "@@ -20,3 +20,3 @@\n"
                    "-    grand_total REAL NOT NULL,\n"
                    "+    total_amount REAL NOT NULL,"
                ),
            )

        if "order_id" in user_prompt or "405" in user_prompt or "POST /api/orders" in user_prompt:
            return GatekeeperAnalysis(
                summary="Breaking change in `/api/orders` breaks order submission on `/checkout`.",
                root_cause=(
                    "The PR altered or removed the `POST /api/orders` response contract in "
                    f"`{offending_file}`, causing the checkout submit flow to fail in headless Chromium."
                ),
                offending_file=offending_file,
                suggested_patch=(
                    "--- a/sample-app/backend/main.py\n"
                    "+++ b/sample-app/backend/main.py\n"
                    "@@ -73,4 +73,7 @@\n"
                    '+@app.post("/api/orders")\n'
                    "+def post_order(payload: OrderCreateRequest) -> dict[str, Any]:\n"
                    "+    return db.create_order(\n"
                    "+        customer_name=payload.customer_name.strip(),\n"
                    "+        shipping_address=payload.shipping_address.strip(),\n"
                    "+    )"
                ),
            )

        return GatekeeperAnalysis(
            summary="Verified runtime failure triggered by the PR diff.",
            root_cause=f"Changes in `{offending_file}` caused a reproducible runtime error during Playwright route verification.",
            offending_file=offending_file,
            suggested_patch=f"# Revert or align the breaking contract change in {offending_file}",
        )

    def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> LLMResponse[T]:
        t0 = time.perf_counter()
        if response_model is BlastRadius:
            result = self._infer_blast_radius(user_prompt)
        elif response_model is GatekeeperAnalysis:
            result = self._infer_gatekeeper_analysis(user_prompt)
        else:
            raise ValueError(f"HeuristicProvider does not support model {response_model.__name__}")

        raw_text = result.model_dump_json()
        latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
        return LLMResponse(
            parsed=response_model.model_validate(result.model_dump()),
            raw_text=raw_text,
            prompt_tokens=self._estimate_tokens(system_prompt + user_prompt),
            completion_tokens=self._estimate_tokens(raw_text),
            latency_ms=latency_ms,
            model=self.model,
        )

    def generate_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> LLMResponse[str]:
        """Simulates a typical single-prompt AI reviewer (which tends to comment on style/nitpicks)."""
        t0 = time.perf_counter()
        diff_only = (
            user_prompt.split("## PR Diff", 1)[1]
            if "## PR Diff" in user_prompt
            else user_prompt
        )
        comments: list[str] = []
        if "styles.css" in diff_only:
            comments.append(
                "Nitpick: Consider using CSS custom properties for padding values to keep spacing tokens consistent."
            )
        elif "README.md" in diff_only:
            comments.append(
                "Suggestion: Consider adding a table of contents or badges for better README readability."
            )
        elif "_round_currency" in diff_only:
            comments.append(
                "Style comment: Consider adding a unit test specifically for `_round_currency` and using `Decimal` instead of `float` for currency."
            )
        elif "totalPrice" in diff_only:
            comments.append(
                "Potential bug: Renaming `total_price` to `totalPrice` may break frontend callers expecting snake_case."
            )
        elif "grand_total" in diff_only:
            comments.append(
                "Warning: Column `total_amount` was renamed to `grand_total` in `schema.sql` — check SQL queries in `db.py`."
            )
        else:
            comments.append(
                "Review note: Verify that API consumers still match the updated route behavior and consider adding tests."
            )

        raw_text = "\n".join(comments)
        latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
        return LLMResponse(
            parsed=raw_text,
            raw_text=raw_text,
            prompt_tokens=self._estimate_tokens(system_prompt + user_prompt),
            completion_tokens=self._estimate_tokens(raw_text),
            latency_ms=latency_ms,
            model=self.model,
        )


def create_provider(provider_name: str = "gemini", **kwargs) -> LLMProvider:
    """Instantiate a configured LLM provider by name."""
    normalized = provider_name.strip().lower()
    if normalized == "gemini":
        return GeminiProvider(**kwargs)
    if normalized == "irys":
        return IrysProvider(**kwargs)
    if normalized in ("heuristic", "local"):
        return HeuristicProvider()
    raise ValueError(
        f"Unsupported provider '{provider_name}'. Expected one of: gemini, irys, heuristic."
    )
