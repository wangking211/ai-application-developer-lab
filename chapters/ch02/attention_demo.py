"""Dependency-free scaled dot-product attention teaching demo (not a full Transformer)."""
import math


def dot(a, b):
    if not a or len(a) != len(b):
        raise ValueError("vectors must have the same non-zero dimension")
    return sum(x * y for x, y in zip(a, b))


def softmax(values):
    if not values:
        raise ValueError("softmax requires values")
    peak = max(values)
    exps = [math.exp(v - peak) for v in values]
    total = sum(exps)
    return [v / total for v in exps]


def scaled_dot_product_attention(query, keys, values):
    if not query or not keys or len(keys) != len(values):
        raise ValueError("query, keys and values must be non-empty and aligned")
    dim = len(query)
    if any(len(key) != dim for key in keys):
        raise ValueError("all keys must match query dimension")
    if not values[0] or any(len(value) != len(values[0]) for value in values):
        raise ValueError("all value vectors must have same non-zero dimension")
    weights = softmax([dot(query, key) / math.sqrt(dim) for key in keys])
    context = [sum(w * v[i] for w, v in zip(weights, values)) for i in range(len(values[0]))]
    return weights, context


def main():
    query = [1.0, 0.0, 1.0]
    keys = [[1.0, 0.0, 0.8], [0.0, 1.0, 0.0], [0.8, 0.1, 1.0]]
    values = [[1.0, 0.0], [0.0, 1.0], [0.8, 0.2]]
    weights, context = scaled_dot_product_attention(query, keys, values)
    print("Attention weights:", [round(x, 4) for x in weights])
    print("Weight sum:", round(sum(weights), 6))
    print("Context vector:", [round(x, 4) for x in context])


if __name__ == "__main__":
    main()
