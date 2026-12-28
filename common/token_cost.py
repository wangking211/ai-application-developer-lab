"""粗略 token 与费用估算教学示例。不是 tokenizer，不能用于精确计费。"""
def estimate_tokens(text: str, chars_per_token: float = 2.0) -> int:
    if chars_per_token <= 0:
        raise ValueError("chars_per_token must be positive")
    return max(1, int(len(text) / chars_per_token + 0.999)) if text else 0

def estimate_cost(input_tokens: int, output_tokens: int, input_rate: float, output_rate: float) -> float:
    values = (input_tokens, output_tokens, input_rate, output_rate)
    if any(v < 0 for v in values):
        raise ValueError("cost inputs must be non-negative")
    return input_tokens * input_rate + output_tokens * output_rate
