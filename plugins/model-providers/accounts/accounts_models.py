"""Model settings (output length, sampling, NanoGPT provider) and NanoGPT's own model catalog.

Settings live in ``<hermes home>/plugin-data/accounts/model_settings.json``:

    {"version": 1,
     "default": {"max_output": null, "sampling": {}},           # every model
     "models": {"nanogpt|minimax/minimax-m4": {...}}}            # one model on one provider

A model's row wins over the default, field by field. Nothing is sent for a
field left out ("Default"): the provider's own default applies. The context
window is not kept here: a custom one is written to Hermes's own
``model_overrides`` (``context_window``) so compaction, the Desktop's
"Auto-detected" line and every other part of Hermes agree on it.

NanoGPT's catalog (``/api/v1/models?detailed=true``) gives each model's real
context window, output ceiling, reasoning levels, pricing and subscription
cover. It is public, so it is fetched without a key, cached for 12 hours, and
refreshed in the background: nothing on a request path waits for the network.
The providers serving one model (``/api/models/<id>/providers``) are fetched
only when the settings page asks for them.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import accounts_keystore as ks

logger = logging.getLogger(__name__)

NANOGPT = "nanogpt"
API_ROOT = "https://api.nano-gpt.com/api"
CATALOG_URL = f"{API_ROOT}/v1/models?detailed=true"
PROVIDERS_URL = f"{API_ROOT}/models/{{}}/providers"
CATALOG_TTL = 12 * 3600
PROVIDERS_TTL = 30 * 60
# Auto output budget for NanoGPT: the model's own ceiling, capped here. A budget near
# a model's full ceiling (minimax-m4: 524288) can make NanoGPT bill a subscription
# request as pay-as-you-go, and NanoGPT skips every provider whose ceiling is below
# the budget instead of lowering it. Some routes need a budget sent at all:
# minimax/minimax-m4 answers a request without one with HTTP 400 "The selected
# provider does not support the max_tokens parameter for this request".
AUTO_OUTPUT_CAP = 65536
UNKNOWN_MODEL_OUTPUT = 65536  # a model NanoGPT's catalog does not list (yet)
_UA = "hermes-accounts-plugin"

# name -> (low, high, type). Bounds are the widest any OpenAI-compatible API takes.
SAMPLING: dict[str, tuple[float, float, type]] = {
    "temperature": (0.0, 2.0, float),
    "top_p": (0.0, 1.0, float),
    "top_k": (1, 1000, int),
    "min_p": (0.0, 1.0, float),
    "presence_penalty": (-2.0, 2.0, float),
    "frequency_penalty": (-2.0, 2.0, float),
    "repetition_penalty": (0.0, 2.0, float),
    "seed": (0, 2**31 - 1, int),
}
# OpenAI-SDK keyword arguments; the rest go in extra_body on chat-completions routes.
_TOP_LEVEL = ("temperature", "top_p", "presence_penalty", "frequency_penalty", "seed")
# What each wire format accepts at all (others are dropped rather than sent and refused).
_BY_API_MODE = {
    "chat_completions": tuple(SAMPLING),
    "anthropic_messages": ("temperature", "top_p", "top_k"),
    "codex_responses": ("temperature", "top_p"),
}
_OUTPUT_KEYS = ("max_completion_tokens", "max_tokens", "max_output_tokens")
_MAX_OUTPUT = 4_000_000
_MAX_CONTEXT = 20_000_000

_lock = threading.RLock()
_settings_cache: dict[str, tuple[tuple, dict]] = {}
_catalog_mem: dict[str, Any] = {"at": 0.0, "models": {}, "loaded": False}
_refreshing = threading.Event()
_providers_mem: dict[str, tuple[float, dict]] = {}


class SettingsError(ValueError):
    pass


# ── Settings store ────────────────────────────────────────────────────────────


def _data_dir() -> Path:
    return ks._home() / "plugin-data" / "accounts"


def settings_path() -> Path:
    return _data_dir() / "model_settings.json"


def _empty() -> dict:
    return {"version": 1, "default": {}, "models": {}}


def load_settings() -> dict:
    path = settings_path()
    try:
        stat = path.stat()
    except OSError:
        return _empty()
    sig = (stat.st_mtime_ns, stat.st_size)
    with _lock:
        cached = _settings_cache.get(str(path))
        if cached and cached[0] == sig:
            return cached[1]
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return _empty()
        if not isinstance(data, dict):
            return _empty()
        data.setdefault("default", {})
        data.setdefault("models", {})
        _settings_cache[str(path)] = (sig, data)
        return data


def _save(data: dict) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
    with _lock:
        _settings_cache.pop(str(path), None)


def model_key(provider: str, model: str) -> str:
    return f"{(provider or '').strip().lower()}|{(model or '').strip()}"


def _row(data: dict, provider: str, model: str) -> dict:
    row = data.get("models", {}).get(model_key(provider, model))
    if isinstance(row, dict):
        return row
    # Model ids match case-insensitively, as Hermes's catalog lookups do.
    wanted = model_key(provider, model).lower()
    return next((r for k, r in data.get("models", {}).items() if k.lower() == wanted and isinstance(r, dict)), {})


def _clean_number(name: str, value: Any) -> int | float | None:
    if value is None or value == "":
        return None
    low, high, kind = SAMPLING[name]
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise SettingsError(f"{name} must be a number.") from None
    if not math.isfinite(number) or number < low or number > high:
        raise SettingsError(f"{name} must be between {low:g} and {high:g}.")
    if kind is int:
        if number != int(number):
            raise SettingsError(f"{name} must be a whole number.")
        return int(number)
    return round(number, 4)


def _clean_tokens(name: str, value: Any, high: int) -> int | None:
    if value is None or value == "":
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise SettingsError(f"{name} must be a whole number of tokens.") from None
    if number < 256 or number > high:
        raise SettingsError(f"{name} must be between 256 and {high:,} tokens.")
    return number


def _clean_routing(value: Any) -> dict | None:
    if not value:
        return None
    if not isinstance(value, dict):
        raise SettingsError("The NanoGPT provider setting is malformed.")
    pid = str(value.get("id") or "").strip()
    if not pid:
        return None
    if len(pid) > 80 or any(c.isspace() for c in pid):
        raise SettingsError("That is not a NanoGPT provider id.")
    return {"id": pid, "strict": bool(value.get("strict"))}


def save_settings(provider: str, model: str, scope: str, values: dict) -> dict:
    """Replace the settings at *scope* ("model": this provider+model, "default": every model)."""
    if scope not in ("model", "default"):
        raise SettingsError("scope must be 'model' or 'default'.")
    if scope == "model" and not (provider and model):
        raise SettingsError("Pick a model first.")
    sampling = {}
    for name, raw in (values.get("sampling") or {}).items():
        if name not in SAMPLING:
            raise SettingsError(f"Unknown setting: {name}.")
        cleaned = _clean_number(name, raw)
        if cleaned is not None:
            sampling[name] = cleaned
    row: dict[str, Any] = {}
    max_output = _clean_tokens("Max output", values.get("max_output"), _MAX_OUTPUT)
    if max_output is not None:
        row["max_output"] = max_output
    if sampling:
        row["sampling"] = sampling
    if scope == "model" and (provider or "").strip().lower() == NANOGPT:
        routing = _clean_routing(values.get("nanogpt_provider"))
        if routing:
            row["nanogpt_provider"] = routing
    data = json.loads(json.dumps(load_settings()))
    if scope == "default":
        data["default"] = row
    else:
        key = model_key(provider, model)
        for existing in [k for k in data["models"] if k.lower() == key.lower()]:
            data["models"].pop(existing)
        if row:
            data["models"][key] = row
    _save(data)
    return row


def saved(provider: str, model: str) -> tuple[dict, dict]:
    """(this model's row, the every-model row), as saved."""
    data = load_settings()
    default = data.get("default") if isinstance(data.get("default"), dict) else {}
    return dict(_row(data, provider, model)), dict(default)


# ── Context window: Hermes's own model_overrides ──────────────────────────────


def context_override(provider: str, model: str) -> int | None:
    try:
        from agent.models_dev import _override_context_window

        value = _override_context_window(provider, model)
        return value if isinstance(value, int) and value > 0 else None
    except Exception:
        return None


def clean_context(tokens: Any) -> int | None:
    value = _clean_tokens("Context window", tokens, _MAX_CONTEXT)
    if value is not None and value < 1024:
        raise SettingsError("Context window must be at least 1,024 tokens.")
    return value


def set_context_override(provider: str, model: str, tokens: Any) -> int | None:
    """Write (or clear, with None) ``model_overrides.<provider>.<model>.context_window`` in config.yaml."""
    value = clean_context(tokens)
    from hermes_cli.config import read_raw_config, save_config

    # The whole file as it is on disk, saved whole. A merging save cannot remove a key, so going back to
    # Auto would keep the old number.
    config = read_raw_config()
    overrides = config.get("model_overrides") if isinstance(config.get("model_overrides"), dict) else {}
    section = overrides.get(provider) if isinstance(overrides.get(provider), dict) else {}
    model = next((name for name in section if str(name).lower() == model.lower()), model)
    entry = section.get(model) if isinstance(section.get(model), dict) else {}
    if value is None:
        if "context_window" not in entry:
            return None
        entry.pop("context_window", None)
    else:
        entry["context_window"] = value
    if entry:
        section[model] = entry
    else:
        section.pop(model, None)
    if section:
        overrides[provider] = section
    else:
        overrides.pop(provider, None)
    if overrides:
        config["model_overrides"] = overrides
    else:
        config.pop("model_overrides", None)
    save_config(config)
    return value


def customised() -> list[dict]:
    """Every model with settings of its own (context windows set by hand in config.yaml included)."""
    found: dict[str, dict] = {}

    def entry(provider: str, model: str) -> dict:
        return found.setdefault(model_key(provider, model).lower(), {"provider": provider, "model": model})

    for key, row in load_settings().get("models", {}).items():
        provider, _, model = key.partition("|")
        if model and isinstance(row, dict) and row:
            entry(provider, model).update({k: row[k] for k in ("max_output", "sampling", "nanogpt_provider") if k in row})
    try:
        from hermes_cli.config import load_config

        overrides = load_config().get("model_overrides") or {}
    except Exception:
        overrides = {}
    for provider, models in (overrides.items() if isinstance(overrides, dict) else ()):
        for model, row in (models.items() if isinstance(models, dict) else ()):
            if isinstance(row, dict) and isinstance(row.get("context_window"), int) and not str(model).startswith("_"):
                entry(str(provider).lower(), str(model))["context_window"] = row["context_window"]
    return sorted(found.values(), key=lambda r: (r["provider"], r["model"].lower()))


# ── NanoGPT catalog ───────────────────────────────────────────────────────────


def _catalog_path() -> Path:
    return _data_dir() / "nanogpt_models.json"


def _get_json(url: str, timeout: float) -> Any:
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": _UA})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https host
        return json.loads(response.read().decode("utf-8"))


def _index(payload: Any) -> dict[str, dict]:
    rows = payload.get("data") if isinstance(payload, dict) else payload
    found: dict[str, dict] = {}
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        entry = {
            "id": row["id"],
            "name": row.get("name") or row["id"],
            "context": _positive(row.get("context_length")),
            "max_output": _positive(row.get("max_output_tokens")),
            "reasoning_efforts": [e for e in (row.get("reasoning_efforts") or []) if isinstance(e, str)],
            "reasoning": bool((row.get("capabilities") or {}).get("reasoning")),
            "vision": bool((row.get("capabilities") or {}).get("vision")),
            "tools": bool((row.get("capabilities") or {}).get("tool_calling")),
            "pricing": {k: row.get("pricing", {}).get(k) for k in ("prompt", "completion")
                        if isinstance(row.get("pricing"), dict) and isinstance(row["pricing"].get(k), (int, float))},
            "subscription": bool((row.get("subscription") or {}).get("included")),
        }
        found[row["id"]] = entry
        for alias in row.get("aliases") or ():
            if isinstance(alias, str):
                found.setdefault(alias, entry)
    return found


def _positive(value: Any) -> int | None:
    return int(value) if isinstance(value, (int, float)) and value > 0 else None


def _load_catalog_file() -> None:
    with _lock:
        if _catalog_mem["loaded"]:
            return
        _catalog_mem["loaded"] = True
        try:
            doc = json.loads(_catalog_path().read_text(encoding="utf-8"))
            _catalog_mem["models"] = doc.get("models") or {}
            _catalog_mem["at"] = float(doc.get("at") or 0)
        except (OSError, ValueError, AttributeError):
            pass


def refresh_catalog(timeout: float = 10.0) -> bool:
    """Fetch NanoGPT's public catalog now. False on any failure (the old copy stays)."""
    try:
        models = _index(_get_json(CATALOG_URL, timeout))
    except Exception as exc:  # noqa: BLE001 - a network blip must never break a request
        logger.info("accounts: NanoGPT model catalog not refreshed (%s)", exc)
        return False
    if not models:
        return False
    now = time.time()
    with _lock:
        _catalog_mem.update(models=models, at=now, loaded=True)
    try:
        path = _catalog_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"at": now, "models": models}), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass
    return True


def _refresh_in_background() -> None:
    if _refreshing.is_set():
        return
    _refreshing.set()

    def run():
        try:
            refresh_catalog()
        finally:
            _refreshing.clear()

    threading.Thread(target=run, name="accounts-nanogpt-catalog", daemon=True).start()


def catalog(*, stale_ok: bool = True) -> dict[str, dict]:
    """NanoGPT's models by id, from the cache. A stale or missing cache refreshes in the background."""
    _load_catalog_file()
    if time.time() - _catalog_mem["at"] > CATALOG_TTL:
        _refresh_in_background()
    return _catalog_mem["models"] if stale_ok else {}


def catalog_age() -> float | None:
    _load_catalog_file()
    return time.time() - _catalog_mem["at"] if _catalog_mem["at"] else None


def nanogpt_model(model: str) -> dict | None:
    """The catalog row for *model*: exact id, then case-insensitive, then without a ``:suffix``."""
    clean = (model or "").strip()
    if not clean:
        return None
    models = catalog()
    if clean in models:
        return models[clean]
    lower = clean.lower()
    hit = next((row for mid, row in models.items() if mid.lower() == lower), None)
    if hit is None and ":" in clean:
        return nanogpt_model(clean.rsplit(":", 1)[0])
    return hit


# ── What a request gets ───────────────────────────────────────────────────────


def _merged(provider: str, model: str) -> tuple[dict, dict, dict]:
    """(this model's row, every-model row, sampling merged with which scope each value came from)."""
    own, default = saved(provider, model)
    sampling = {name: (value, "default") for name, value in (default.get("sampling") or {}).items()}
    sampling.update({name: (value, "model") for name, value in (own.get("sampling") or {}).items()})
    return own, default, sampling


def auto_max_output(provider: str, model: str) -> int | None:
    """The output budget Auto sends: NanoGPT's ceiling for the model (capped); None elsewhere."""
    if (provider or "").strip().lower() != NANOGPT:
        return None
    row = nanogpt_model(model)
    if row is None or not row.get("max_output"):
        return UNKNOWN_MODEL_OUTPUT
    ceiling = row["max_output"]
    if row.get("context"):
        # Compaction keeps this much of the window free for the answer: a quarter at most.
        ceiling = min(ceiling, max(1024, row["context"] // 4))
    return min(ceiling, AUTO_OUTPUT_CAP)


def model_output_ceiling(provider: str, model: str) -> int | None:
    if (provider or "").strip().lower() != NANOGPT:
        return None
    row = nanogpt_model(model)
    return row.get("max_output") if row else None


def custom_max_output(provider: str, model: str) -> int | None:
    """A max output the user set (this model first, then every model), kept under the model's ceiling."""
    own, default, _ = _merged(provider, model)
    value = own.get("max_output") or default.get("max_output")
    if not value:
        return None
    ceiling = model_output_ceiling(provider, model)
    return min(value, ceiling) if ceiling else value


def max_output(provider: str, model: str) -> int | None:
    return custom_max_output(provider, model) or auto_max_output(provider, model)


def nanogpt_routing(model: str) -> dict | None:
    """The body ``provider`` object for a NanoGPT request, or None for Auto (NanoGPT chooses)."""
    own, _ = saved(NANOGPT, model)
    routing = own.get("nanogpt_provider")
    if not isinstance(routing, dict) or not routing.get("id"):
        return None
    if routing.get("strict"):
        return {"only": [routing["id"]], "allow_fallbacks": False}
    return {"order": [routing["id"]]}


def _rejects_temperature(provider: str, model: str) -> bool:
    try:
        from agent.models_dev import get_model_info

        info = get_model_info(provider, model)
    except Exception:
        return False
    return info is not None and info.temperature is False


def apply_to_request(request: dict, *, provider: str, model: str, api_mode: str) -> dict | None:
    """The request with the saved sampling values (and, off NanoGPT, a custom max output); None if unchanged."""
    provider = (provider or "").strip().lower()
    _, _, sampling = _merged(provider, model)
    custom_output = custom_max_output(provider, model) if provider != NANOGPT else None
    if not sampling and not custom_output:
        return None
    allowed = _BY_API_MODE.get(api_mode or "chat_completions")
    if allowed is None:
        return None
    out = dict(request)
    changed = False
    skip_default_temp = any(scope == "default" for _, scope in sampling.values()) and _rejects_temperature(provider, model)
    for name, (value, scope) in sampling.items():
        if name not in allowed:
            continue
        if scope == "default" and skip_default_temp and name in ("temperature", "top_p"):
            continue  # the every-model value never goes to a model that refuses it; a per-model one does
        if api_mode in (None, "", "chat_completions") and name not in _TOP_LEVEL:
            extra = dict(out.get("extra_body") or {})
            extra[name] = value
            out["extra_body"] = extra
        else:
            out[name] = value
        changed = True
    if custom_output:
        key = next((k for k in _OUTPUT_KEYS if k in out), None)
        if key is None:
            key = "max_output_tokens" if api_mode == "codex_responses" else "max_tokens"
        out[key] = custom_output
        changed = True
    return out if changed else None


def request_middleware(request: Any = None, **context: Any) -> dict | None:
    """``llm_request`` middleware: the saved model settings on every main-chat request, any provider."""
    if not isinstance(request, dict):
        return None
    try:
        updated = apply_to_request(request, provider=str(context.get("provider") or ""),
                                   model=str(context.get("model") or request.get("model") or ""),
                                   api_mode=str(context.get("api_mode") or ""))
    except Exception:  # noqa: BLE001 - a settings problem must never block a request
        logger.warning("accounts: model settings not applied to this request", exc_info=True)
        return None
    if updated is None:
        return None
    return {"request": updated, "source": "accounts", "reason": "model settings"}


# ── NanoGPT providers for one model (on request only) ─────────────────────────


def nanogpt_providers(model: str, *, refresh: bool = False, timeout: float = 8.0) -> dict:
    """Who serves *model* on NanoGPT, with prices, limits and speed. Public endpoint, no key sent."""
    clean = (model or "").strip()
    if not clean:
        raise SettingsError("Pick a model first.")
    cached = _providers_mem.get(clean)
    if cached and not refresh and time.time() - cached[0] < PROVIDERS_TTL:
        return cached[1]
    payload = _get_json(PROVIDERS_URL.format(urllib.parse.quote(clean, safe="")), timeout)
    rows = []
    for row in payload.get("providers") or () if isinstance(payload, dict) else ():
        if not isinstance(row, dict) or not isinstance(row.get("provider"), str):
            continue
        pricing = row.get("pricing") if isinstance(row.get("pricing"), dict) else {}
        uptime = row.get("uptime") if isinstance(row.get("uptime"), dict) else {}
        rows.append({
            "id": row["provider"],
            "available": row.get("available") is not False,
            "context": _positive(row.get("maxInputTokens")),
            "max_output": _positive(row.get("maxOutputTokens")),
            "quantization": row.get("quantization") if isinstance(row.get("quantization"), str) else None,
            "tps": row.get("tps") if isinstance(row.get("tps"), (int, float)) else None,
            "ttft_ms": row.get("ttftMs") if isinstance(row.get("ttftMs"), (int, float)) else None,
            "uptime": uptime.get("uptimePct") if isinstance(uptime.get("uptimePct"), (int, float)) else None,
            # USD per 1,000 tokens, selection markup included -> per million for the page.
            "input_per_m": _per_million(pricing.get("inputPer1kTokens")),
            "output_per_m": _per_million(pricing.get("outputPer1kTokens")),
        })
    default = payload.get("defaultPrice") if isinstance(payload, dict) and isinstance(payload.get("defaultPrice"), dict) else {}
    result = {
        "model": clean,
        "supported": bool(payload.get("supportsProviderSelection")) if isinstance(payload, dict) else False,
        "default_input_per_m": _per_million(default.get("inputPer1kTokens")),
        "default_output_per_m": _per_million(default.get("outputPer1kTokens")),
        "providers": rows,
        "fetched_at": time.time(),
    }
    _providers_mem[clean] = (time.time(), result)
    return result


def _per_million(value: Any) -> float | None:
    return round(float(value) * 1000, 4) if isinstance(value, (int, float)) else None
