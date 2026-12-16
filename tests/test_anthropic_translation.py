from gateway.providers.anthropic import to_anthropic
from gateway.schemas import ChatRequest


def test_system_moves_out_and_same_roles_merge():
    req = ChatRequest.model_validate({"model": "x", "temperature": 1.5, "stop": "END", "messages": [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "Hi"},
        {"role": "user", "content": [{"type": "text", "text": "Still there?"}]},
        {"role": "assistant", "content": "Yes"},
    ]})
    p = to_anthropic(req, "claude-x", 100, stream=False)
    assert p["system"] == "Be brief."
    assert p["messages"] == [{"role": "user", "content": "Hi\n\nStill there?"},
                             {"role": "assistant", "content": "Yes"}]
    assert p["temperature"] == 1.0 and p["stop_sequences"] == ["END"] and p["max_tokens"] == 100
