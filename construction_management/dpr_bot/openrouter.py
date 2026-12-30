# Copyright (c) 2026, Construction Management
# License: MIT

"""OpenRouter: one question to the AI model chosen in DPR Bot Settings, answered as JSON of a fixed shape."""

from __future__ import annotations

import json

import frappe
import requests
from frappe import _
from frappe.utils import cint

SETTINGS = "DPR Bot Settings"
URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "anthropic/claude-haiku-5.5"
TIMEOUT = 150
MAX_TOKENS = 24000  # the longest daily reports, with the model's own thinking


class AIError(Exception):
	"""The AI service gave no usable answer. The text is safe to show and to log."""


def has_key() -> bool:
	return bool(frappe.get_single(SETTINGS).get_password("openrouter_api_key", raise_exception=False))


def complete(system: str, content, schema: dict, name: str = "answer", model: str | None = None, reasoning: str | None = None) -> dict:
	"""``content``: a text, or a list of parts such as a recording."""
	settings = frappe.get_single(SETTINGS)
	provider = {"require_parameters": True, "data_collection": "deny"}
	if cint(settings.ai_zero_retention):
		provider["zdr"] = True
	status, body = _post(
		{
			"model": model or (settings.ai_model or DEFAULT_MODEL).strip(),
			"messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
			"response_format": {"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}},
			"provider": provider,
			"max_tokens": MAX_TOKENS,
			**({"reasoning": {"effort": reasoning}} if reasoning else {}),
		}
	)
	error = body.get("error")
	if status != 200 or error:
		reason = _reason(error)
		raise AIError(f"OpenRouter {status or ''}: {str(reason or _('no answer'))[:300]}")
	choice = (body.get("choices") or [{}])[0]
	if choice.get("finish_reason") == "length":
		raise AIError(_("The AI answer was cut off."))
	try:
		answer = json.loads((choice.get("message") or {}).get("content") or "")
	except ValueError:
		answer = None
	if not isinstance(answer, dict) or set(schema["required"]) - set(answer):
		raise AIError(_("The AI answer was not in the expected form."))
	return answer


def _reason(error) -> str:
	"""The provider's own words when OpenRouter passes them on."""
	if not isinstance(error, dict):
		return error
	raw = (error.get("metadata") or {}).get("raw")
	try:
		raw = json.loads(raw)["error"]["message"]
	except (TypeError, ValueError, KeyError):
		raw = None
	return " - ".join(str(part) for part in (error.get("message"), raw) if part)


def _post(payload: dict) -> tuple[int, dict]:
	"""(HTTP status, body). Never raises, so the key cannot end up in an Error Log."""
	key = frappe.get_single(SETTINGS).get_password("openrouter_api_key", raise_exception=False)
	if not key:
		return 0, {"error": _("No OpenRouter API key is set in DPR Bot Settings.")}
	try:
		response = requests.post(URL, json=payload, headers={"Authorization": f"Bearer {key.strip()}"}, timeout=TIMEOUT)
	except requests.RequestException as e:
		return 0, {"error": _("Could not reach OpenRouter ({0}).").format(type(e).__name__)}
	try:
		body = response.json()
	except ValueError:
		body = None
	return response.status_code, body if isinstance(body, dict) else {"error": _("Unreadable answer.")}
