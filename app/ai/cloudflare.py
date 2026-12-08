"""عميل Cloudflare Workers AI لتنسيق وقراءة الردود.

استدعاء واحد كحد أقصى لكل طلب، مع بدائل موديلات وعدّاد حصة يومي،
ويعمل فقط عند تفعيل ``USE_CF_FORMAT=1`` أو عند طلبه صراحةً.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

import httpx

from app.ai import http as shared_http
from app.ai.prompts import EXECUTIVE_ANALYST_SYSTEM_PROMPT, formatting_prompt
from app.config import Settings
from app.storage.state import StateManager

logger = logging.getLogger(__name__)


class CloudflareAIClient:
    """واجهة Cloudflare Workers AI مع بدائل موديلات وحصة يومية."""

    def __init__(self, settings: Settings, state: StateManager) -> None:
        self.settings = settings
        self.state = state
        self.account_id = settings.cloudflare_account_id
        self.token = settings.cloudflare_ai_token
        self.models = list(settings.cloudflare_models)

    @property
    def configured(self) -> bool:
        """هل الحساب والتوكن والموديلات مضبوطة؟"""
        return bool(self.account_id and self.token and self.models)

    async def synthesize(
        self,
        query: str,
        archive_bundle: str,
        ext: Optional[Dict[str, Any]],
        force_run: bool = False,
    ) -> Optional[str]:
        """ينسّق الرد اعتماداً على الأرشيف والبحث الخارجي فقط."""
        if not self.configured or not (self.settings.use_cf_format or force_run):
            return None
        prompt = formatting_prompt(query, archive_bundle, ext)
        est_neurons = max(120, len(prompt) // 4 + 250)
        if not await self.state.acan_use_cloudflare(est_neurons):
            return None
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }
        client = shared_http.get_client()
        for model in self.models:
            url = (
                "https://api.cloudflare.com/client/v4/accounts/"
                f"{self.account_id}/ai/run/{model}"
            )
            try:
                response = await client.post(
                    url,
                    headers=headers,
                    json={
                        "messages": [
                            {"role": "system", "content": EXECUTIVE_ANALYST_SYSTEM_PROMPT},
                            {"role": "user", "content": prompt},
                        ],
                        "max_tokens": 900,
                    },
                )
                if response.status_code != 200:
                    continue
                result = (response.json() or {}).get("result") or {}
                text = (result.get("response") or "").strip()
                if not text and isinstance(result.get("choices"), list) and result["choices"]:
                    message = result["choices"][0].get("message") or {}
                    text = (message.get("content") or "").strip()
                if text:
                    await self.state.arecord_cloudflare_usage(est_neurons)
                    return text
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("CF model %s failed: %s", model, type(exc).__name__)
        return None


__all__ = ["CloudflareAIClient"]
