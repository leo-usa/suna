from types import SimpleNamespace

from core.billing.credits.calculator import (
    cache_write_tokens_from_usage,
    cached_tokens_from_usage,
)
from core.services.openrouter import cache_tokens_from_generation


def test_cached_tokens_come_from_provider_usage():
    assert cached_tokens_from_usage({"prompt_tokens_details": {"cached_tokens": 7903}}) == 7903
    assert cached_tokens_from_usage({"cache_read_input_tokens": 50860}) == 50860
    assert cached_tokens_from_usage({"prompt_tokens": 18000}) == 0


def test_cache_write_tokens_come_from_prompt_tokens_details():
    assert cache_write_tokens_from_usage(
        {"prompt_tokens_details": {"cache_write_tokens": 6022}}
    ) == 6022
    assert cache_write_tokens_from_usage({"cache_creation_input_tokens": 1200}) == 1200
    assert cache_write_tokens_from_usage(
        SimpleNamespace(
            prompt_tokens_details=SimpleNamespace(cache_write_tokens=88, cached_tokens=0),
            cache_creation_input_tokens=None,
        )
    ) == 88


def test_cache_tokens_from_generation_metadata():
    assert cache_tokens_from_generation(
        {"native_tokens_cached": 5000, "native_tokens_cache_write": 100}
    ) == {"cached_tokens": 5000, "cache_write_tokens": 100}
    assert cache_tokens_from_generation(None) == {
        "cached_tokens": 0,
        "cache_write_tokens": 0,
    }
