"""Build small external-data graphs from the two verified FP32 checkpoints.

Developer tool only. Install onnx==1.24.0 separately. No weights are copied.
Both base encoders use the same unmasked seven-second architecture. Fixed
input sizes eliminate the dynamic masking/shape operators unsupported by DML.
"""

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
from onnx import TensorProto as T
from onnx import helper as h
from onnx import numpy_helper as nh


def build(path, lang):
    with path.open("rb") as f:
        size = int.from_bytes(f.read(8), "little")
        tensors = json.loads(f.read(size))
    p = "hubert" if lang == "ja" else "wav2vec2"
    nodes = []
    initializers = []
    names = set()

    def w(name):
        name = name if name.startswith("lm_head.") else p + "." + name
        if name in names:
            return name
        x = tensors[name]
        assert x["dtype"] == "F32"
        a, b = x["data_offsets"]
        t = T(name=name, dims=x["shape"], data_type=T.FLOAT, data_location=T.EXTERNAL)
        for key, value in [
            ("location", path.name),
            ("offset", 8 + size + a),
            ("length", b - a),
        ]:
            t.external_data.add(key=key, value=str(value))
        initializers.append(t)
        names.add(name)
        return name

    def op(typ, *args, output=None, **attrs):
        name = output or "v" + str(len(nodes))
        nodes.append(h.make_node(typ, args, [name], **attrs))
        return name

    def val(x):
        t = nh.from_array(
            np.array(x, dtype=np.float32 if type(x) is float else np.int64),
            name="vC" + str(len(initializers)),
        )
        initializers.append(t)
        return t.name

    def swap(x):
        return op("Transpose", x, perm=[0, 2, 1])

    def norm(x, base):
        return op(
            "LayerNormalization",
            x,
            w(base + ".weight"),
            w(base + ".bias"),
            epsilon=1e-5,
            axis=-1,
        )

    def linear(x, base, output=None):
        a = op("MatMul", x, op("Transpose", w(base + ".weight"), perm=[1, 0]))
        return op("Add", a, w(base + ".bias"), output=output)

    def gelu(x):
        er = op("Erf", op("Div", x, val(2.0**0.5)))
        return op("Mul", op("Mul", x, op("Add", er, val(1.0))), val(0.5))

    x = op("Unsqueeze", "input_values", val([1]))
    for i in range(7):
        base = "feature_extractor.conv_layers." + str(i)
        x = op("Conv", x, w(base + ".conv.weight"), strides=[5 if i == 0 else 2])
        if i == 0:
            x = op(
                "InstanceNormalization",
                x,
                w(base + ".layer_norm.weight"),
                w(base + ".layer_norm.bias"),
                epsilon=1e-5,
            )
        x = gelu(x)
    x = linear(
        norm(swap(x), "feature_projection.layer_norm"), "feature_projection.projection"
    )
    base = "encoder.pos_conv_embed.conv."
    scale = w(
        base + ("parametrizations.weight.original0" if lang == "ja" else "weight_g")
    )
    vec = w(
        base + ("parametrizations.weight.original1" if lang == "ja" else "weight_v")
    )
    kernel = op(
        "Mul", vec, op("Div", scale, op("ReduceL2", vec, axes=[0, 1], keepdims=1))
    )
    y = op("Conv", swap(x), kernel, w(base + "bias"), pads=[64, 64], group=16)
    y = op("Slice", y, val([0]), val([349]), val([2]))
    x = norm(op("Add", x, swap(gelu(y))), "encoder.layer_norm")
    for i in range(12):
        b = f"encoder.layers.{i}."

        def att(kind, x=x, b=b):
            a = linear(x, b + "attention." + kind + "_proj")
            a = op("Reshape", a, val([1, 349, 12, 64]))
            if kind != "v":
                a = op("Mul", a, val(0.3535533905932738))
            return op(
                "Transpose", a, perm=[0, 2, 3, 1] if kind == "k" else [0, 2, 1, 3]
            )

        q, k, v = map(att, "qkv")
        attention = op("Softmax", op("MatMul", q, k), axis=-1)
        y = op(
            "Reshape",
            op("Transpose", op("MatMul", attention, v), perm=[0, 2, 1, 3]),
            val([1, 349, 768]),
        )
        x = norm(op("Add", x, linear(y, b + "attention.out_proj")), b + "layer_norm")
        y = linear(
            gelu(linear(x, b + "feed_forward.intermediate_dense")),
            b + "feed_forward.output_dense",
        )
        x = norm(op("Add", x, y), b + "final_layer_norm")
    linear(x, "lm_head", "logits")
    vocab = 47 if lang == "ja" else 32
    g = h.make_graph(
        nodes,
        p,
        [h.make_tensor_value_info("input_values", T.FLOAT, [1, 112000])],
        [h.make_tensor_value_info("logits", T.FLOAT, [1, 349, vocab])],
        initializer=initializers,
    )
    m = h.make_model(g, ir_version=8, opset_imports=[h.make_opsetid("", 17)])
    target = path.with_suffix(".onnx")
    target.write_bytes(m.SerializeToString())
    print(
        lang,
        "graph",
        target.stat().st_size,
        "remaining",
        set(tensors) - names,
        flush=True,
    )


if __name__ == "__main__":
    for path in map(Path, sys.argv[1:]):
        expected = {
            "ja": "f958c23c16a54d9cca9fcc6e453e4f9054b47bcfe3c1d9313cbeb17975483caf",
            "en": "8aa76ab2243c81747a1f832954586bc566090c83a0ac167df6f31f0fa917d74a",
        }
        with path.open("rb") as source:
            if (
                path.name != f"{path.stem}.safetensors"
                or hashlib.file_digest(source, "sha256").hexdigest()
                != expected[path.stem]
            ):
                raise ValueError("Unexpected checkpoint")
        build(path, path.stem)
