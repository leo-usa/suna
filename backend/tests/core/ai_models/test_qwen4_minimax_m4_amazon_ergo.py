from core.ai_models.models import ModelCapability, ModelProvider
from core.ai_models.registry import registry


def test_qwen_4_max_is_registered():
    model = registry.get("dobby/qwen4-max")
    alias = registry.get("qwen/qwen4-max")
    generic = registry.get("qwen")

    assert model is not None
    assert alias is model
    assert generic is model
    assert model.name == "Qwen4 Max"
    assert model.provider == ModelProvider.OPENROUTER
    assert model.litellm_model_id == "openrouter/qwen/qwen4-max"
    assert model.context_window == 1_000_000
    assert model.tier_availability == ["free", "paid"]
    assert ModelCapability.VISION in model.capabilities
    assert ModelCapability.THINKING in model.capabilities
    assert ModelCapability.PROMPT_CACHING in model.capabilities
    assert model.pricing is not None
    assert model.pricing.input_cost_per_million_tokens == 1.425
    assert model.pricing.output_cost_per_million_tokens == 4.275
    assert model.pricing.cached_read_cost_per_million_tokens == 0.07125


def test_minimax_m4_is_registered():
    model = registry.get("dobby/minimax-m4")
    alias = registry.get("minimax/minimax-m4")

    assert model is not None
    assert alias is model
    assert model.name == "MiniMax M4"
    assert model.provider == ModelProvider.OPENROUTER
    assert model.litellm_model_id == "openrouter/minimax/minimax-m4"
    assert model.context_window == 1_000_000
    assert model.tier_availability == ["free", "paid"]
    assert ModelCapability.VISION in model.capabilities
    assert ModelCapability.THINKING in model.capabilities
    assert ModelCapability.PROMPT_CACHING in model.capabilities
    assert model.config is not None
    assert model.config.reasoning is not None
    assert model.config.reasoning.enabled is True
    assert model.pricing is not None
    assert model.pricing.input_cost_per_million_tokens == 0.80
    assert model.pricing.output_cost_per_million_tokens == 3.10
    assert model.pricing.cached_read_cost_per_million_tokens == 0.05


def test_amazon_ergo_is_registered():
    model = registry.get("dobby/amazon-ergo")
    alias = registry.get("amazon/ergo-1.0")
    short = registry.get("ergo")

    assert model is not None
    assert alias is model
    assert short is model
    assert model.name == "Amazon Ergo"
    assert model.provider == ModelProvider.OPENROUTER
    assert model.litellm_model_id == "openrouter/amazon/ergo-1.0"
    assert model.context_window == 1_048_576
    assert model.tier_availability == ["free", "paid"]
    assert ModelCapability.THINKING in model.capabilities
    assert ModelCapability.PROMPT_CACHING in model.capabilities
    assert ModelCapability.VISION not in model.capabilities
    assert model.pricing is not None
    assert model.pricing.input_cost_per_million_tokens == 1.00
    assert model.pricing.output_cost_per_million_tokens == 3.00
    assert model.pricing.cached_read_cost_per_million_tokens == 0.03
