"""The sole budget algorithm, shared by perception and the final wire guard."""

import json
import math

import httpx

from backend.contracts.model_context import RequestBudget, RequestEstimate
from backend.contracts.schemas.core import PortError
from backend.adapters.llm.endpoint_policy import pinned_async_transport


class ModelBudget:
    def __init__(self, settings, *, provider=None, role="main"):
        self.settings, self.policy, self.role = settings, settings.context_policy, role
        self.capability = settings.model_capabilities.get(settings.model.name)
        if self.capability is None or (
            provider and self.capability.provider != provider
        ):
            raise PortError(settings.error("model_profile_invalid"))
        self.deployment = settings.deployment_limits.get(settings.model.name)

    def plan(self, *, purpose="main", output_tokens=None, mode: str | None = None) -> RequestBudget:
        cap, policy, deployment = self.capability, self.policy, self.deployment
        raw = cap.raw_context_tokens
        effective = raw or cap.conservative_context_tokens
        maximum = cap.max_generation_tokens or cap.conservative_generation_tokens
        if effective is None or maximum is None:
            raise PortError(self.settings.error("model_profile_invalid"))
        thinking = self.settings.model.thinking_enabled and purpose not in {"review", "compaction"}
        if thinking and not cap.generation_includes_thinking:
            raise PortError(self.settings.error("context_configuration"))
        if deployment and deployment.total_tokens:
            effective = min(effective, deployment.total_tokens)
        inputs = min(effective, cap.input_limit_tokens or effective)
        if deployment:
            inputs = min(inputs, deployment.input_tokens or inputs)
            maximum = min(maximum, deployment.output_tokens or maximum)
        if output_tokens is not None:
            requested = output_tokens
        elif purpose == "review":
            requested = policy.review_output_tokens
        elif purpose == "compaction":
            requested = policy.summary_output_tokens
        elif mode == "work":
            from backend.domains.agent.policies.budget import resolve_effective_output_tokens

            requested = resolve_effective_output_tokens(
                settings=self.settings,
                mode="work",
                thinking_mode=self.settings.model.thinking_mode,
                model_max_output=maximum,
            )
        else:
            requested = self.settings.model.generation_mode.output_tokens
        reserved = min(requested, maximum)
        safety = math.ceil(effective * policy.safety_ratio)
        hard = min(inputs, effective - reserved - safety)
        if hard <= 0:
            raise PortError(self.settings.error("context_configuration"))
        target = min(math.floor(effective * policy.target_ratio), hard)
        return RequestBudget(
            model_id=cap.model_id,
            purpose=purpose,
            raw_tokens=raw,
            effective_tokens=effective,
            input_limit=inputs,
            output_reserved=reserved,
            safety_tokens=safety,
            hard=hard,
            target=target,
            warning=min(math.floor(effective * policy.warning_ratio), hard),
            low=min(math.floor(effective * policy.low_ratio), target),
            counting_method=cap.counting_method,
            assumed_capacity=raw is None,
        )

    def estimate(self, packet: dict) -> RequestEstimate:
        """UTF-8 bytes are a deliberately pessimistic text estimate, not base64 tokens.

        Includes serialized tools, envelopes, hidden continuation and protocol padding.
        Image capacity uses a separately verified per-image bound. Unknown media fail.
        """
        images = 0

        def project(value):
            nonlocal images
            if isinstance(value, dict):
                if value.get("type") in {"image_url", "input_image", "image"} or "inlineData" in value:
                    if (
                        self.capability.image_transport == "none"
                        or not self.capability.image_token_upper_bound
                    ):
                        raise PortError(self.settings.error("model_image_unsupported"))
                    images += 1
                    return {"type": "image", "capacity_accounted_separately": True}
                return {key: project(item) for key, item in value.items()}
            if isinstance(value, list):
                return [project(item) for item in value]
            if isinstance(value, str) and value.startswith("data:image/"):
                # Raw images must have been encoded as typed media before counting.
                raise PortError(self.settings.error("model_image_unsupported"))
            return value

        wire = project(packet)
        tokens = len(
            json.dumps(wire, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )
        tokens += self.policy.protocol_tokens
        tokens += images * (self.capability.image_token_upper_bound or 0)
        return RequestEstimate(
            tokens=tokens, method=self.capability.counting_method, image_count=images
        )

    def allocate_tool_context(self, used_tokens, call_count, image_count=0):
        budget = self.plan()
        available = max(
            0,
            budget.warning
            - used_tokens
            - self.policy.tool_envelope_tokens * max(1, call_count)
            - image_count * (self.capability.image_token_upper_bound or 0),
        )
        per_call = available // max(1, call_count)
        return {
            "tokens": per_call,
            "chars": min(
                self.policy.tool_resource_chars,
                per_call // self.policy.tool_char_token_bound,
            ),
        }

    def check(self, packet, *, purpose=None, enforce_warning=True, mode: str | None = None):
        purpose = purpose or ("main" if packet.get("tools") else "review")
        protocol = getattr(self.settings.model, "protocol", "deepseek_chat_completions")
        if protocol == "google_generative_language":
            output = (packet.get("generationConfig") or {}).get("maxOutputTokens")
        else:
            output = packet.get("max_output_tokens", packet.get("max_tokens"))
        budget = self.plan(purpose=purpose, output_tokens=output, mode=mode)
        if output is None or output != budget.output_reserved:
            raise PortError(self.settings.error("context_configuration"))
        # Gemini puts the model in the URL path rather than the JSON body.
        if protocol != "google_generative_language" and packet.get("model") != self.capability.model_id:
            raise PortError(self.settings.error("model_profile_invalid"))
        estimate = self.estimate(packet)
        if (
            self.capability.max_images
            and estimate.image_count > self.capability.max_images
        ):
            raise PortError(self.settings.error("model_image_unsupported"))
        if (
            self.capability.max_request_bytes
            and len(json.dumps(packet, ensure_ascii=False).encode("utf-8"))
            > self.capability.max_request_bytes
        ):
            raise PortError(self.settings.error("context_budget_exceeded"))
        if estimate.tokens > budget.hard or (
            enforce_warning and estimate.tokens > budget.warning
        ):
            raise PortError(self.settings.error("context_budget_exceeded"))
        return budget, estimate


class BudgetTransport(httpx.AsyncBaseTransport):
    """Guard even direct client users, including the existing RAG reviewer."""

    def __init__(self, budget, inner=None):
        self.budget = budget
        self.inner = inner or pinned_async_transport()

    async def handle_async_request(self, request):
        configured = httpx.URL(self.budget.settings.model.endpoint)
        protocol = self.budget.settings.model.protocol
        allowed = {configured}
        if protocol == "google_generative_language":
            model_path = f"/models/{self.budget.capability.model_id}:generateContent"
            if not configured.path.endswith(model_path):
                raise PortError(self.budget.settings.error("model_profile_invalid"))
            allowed.add(httpx.URL(str(configured).removesuffix(":generateContent") + ":streamGenerateContent?alt=sse"))
        if request.url not in allowed:
            raise PortError(self.budget.settings.error("invalid_endpoint"))
        packet = json.loads(request.content)
        # Reviewer uses the authenticated client directly. Apply its own model/mode
        # and output policy here, before counting its complete encoded request.
        purpose = request.headers.get("x-zhouxu-purpose") or ("main" if packet.get("tools") else "review")
        mode = request.headers.get("x-zhouxu-mode") or None
        plan = self.budget.plan(purpose=purpose, mode=mode)
        if protocol == "openai_responses":
            packet["max_output_tokens"] = plan.output_reserved
        elif protocol == "google_generative_language":
            packet.setdefault("generationConfig", {})["maxOutputTokens"] = plan.output_reserved
        else:
            packet["max_tokens"] = plan.output_reserved
        if protocol == "deepseek_chat_completions":
            packet["thinking"] = {
                "type": "enabled"
                if self.budget.settings.model.thinking_enabled
                and purpose not in {"review", "compaction"}
                else "disabled"
            }
        self.budget.check(packet, purpose=purpose, mode=mode)
        forwarded = httpx.Request(
            request.method,
            request.url,
            headers={
                k: v
                for k, v in request.headers.items()
                if k.lower() not in {"content-length", "x-zhouxu-purpose", "x-zhouxu-mode"}
            },
            json=packet,
            extensions=request.extensions,
        )
        return await self.inner.handle_async_request(forwarded)

    async def aclose(self):
        await self.inner.aclose()
