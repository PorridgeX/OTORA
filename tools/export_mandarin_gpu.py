"""Export OTORA's fixed seven-second Mandarin DirectML graph.

Developer tool only. Use onnx==1.24.0 and onnxruntime==1.32.0.
Run with the verified urktv-align-cmn-small-v2.site.int8.onnx as the argument.
The small graph references the installed model's weights by byte offset.
"""

import argparse
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import onnx
import onnxruntime as ort
from onnx import TensorProto as T
from onnx import helper as h
from onnx import numpy_helper as nh

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "urktv-align-cmn-small-v2.site.int8.onnx"
DIGEST = "b436acb4bd4ace2f05c1332dbbaf894240b68c537a59f3d7a69760bcfb19f02a"


def _cpu(model, save=None):
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.log_severity_level = 3
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
    if save:
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
        options.optimized_model_filepath = str(save)
    return ort.InferenceSession(model.SerializeToString(), sess_options=options,
                                providers=["CPUExecutionProvider"])


def _specialize(raw, stage):
    # All temporal sizes and padding depend on x_lens, never on the content
    # of the filter bank. Resolve Shape once, then fold the fixed-size branches.
    model = onnx.load_model_from_string(raw)
    g = model.graph
    del g.input[:], g.output[:]
    g.input.append(h.make_tensor_value_info("x", T.FLOAT, [1, 700, 80]))
    g.output.append(h.make_tensor_value_info("log_probs", T.FLOAT, [1, 173, 1000]))
    g.initializer.append(nh.from_array(np.array([700], np.int64), "x_lens"))
    shapes = [n.output[0] for n in g.node if n.op_type == "Shape"]
    g.output.extend(h.make_tensor_value_info(name, T.INT64, [None]) for name in shapes)
    sizes = _cpu(model).run(shapes, {"x": np.zeros((1, 700, 80), np.float32)})
    del g.output[1:], g.value_info[:]
    keep = [n for n in g.node if n.op_type != "Shape"]
    del g.node[:]
    g.node.extend(keep)
    g.initializer.extend(nh.from_array(size, name) for name, size in zip(shapes, sizes))
    _cpu(model, stage)
    return onnx.load(stage)


def _float_linears(graph):
    # Replace per-activation DynamicQuantizeLinear / MatMulInteger / Cast /
    # rescale with a float MatMul. The input checkpoint uses symmetric INT8
    # weights. Cast and scale are constants folded when the session opens.
    producer = {name: n for n in graph.node for name in n.output}
    constants = {t.name: t for t in graph.initializer}
    nodes = []
    replaced = 0

    def op(kind, *inputs, final=None, **attributes):
        name = final or "gen" + str(len(nodes))
        nodes.append(h.make_node(kind, inputs, [name], **attributes))
        return name

    for node in graph.node:
        cast = producer.get(node.input[0]) if node.op_type == "Mul" else None
        mat = producer.get(cast.input[0]) if cast and cast.op_type == "Cast" else None
        if not mat or mat.op_type != "MatMulInteger":
            nodes.append(node)
            continue
        quant = producer[mat.input[0]]
        scale = producer[node.input[1]]
        if (quant.op_type != "DynamicQuantizeLinear" or scale.op_type != "Mul"
                or scale.input[0] != quant.output[1] or mat.input[2] != quant.output[2]
                or np.any(nh.to_array(constants[mat.input[3]]))):
            raise ValueError("Unsupported quantized layer")
        weights = op("Mul", op("Cast", mat.input[1], to=T.FLOAT), scale.input[1])
        op("MatMul", quant.input[0], weights, final=node.output[0])
        replaced += 1
    if replaced != 580:
        raise ValueError("Unexpected encoder architecture")

    required = {"log_probs"}
    keep = []
    for n in reversed(nodes):
        if required.intersection(n.output):
            keep.append(n)
            required.update(n.input)
    return keep[::-1]


def _offsets(raw):
    # Decode only the pinned original protobuf. Match each serialized tensor
    # in file order, including scalar scales stored as packed float_data.
    offsets = {}
    numeric = {}
    pos = 0
    for t in onnx.load_model_from_string(raw).graph.initializer:
        chunk = t.SerializeToString()
        start = raw.index(chunk, pos)
        data = nh.to_array(t).tobytes()
        offsets[t.name] = start + chunk.index(data), len(data)
        # ORT may rename numeric tensors when inlining a constant branch.
        if t.name.isdigit():
            numeric[data] = offsets[t.name]
        pos = start + len(chunk)
    return offsets, numeric


def _external_graph(graph, raw):
    offsets, numeric = _offsets(raw)
    names = {}

    def name(key):
        if key in ("x", "log_probs", ""):
            return key
        return names.setdefault(key, "v" + str(len(names)))

    nodes = []
    constants = {t.name: t for t in graph.initializer}
    producer = {k: n for n in graph.node for k in n.output}
    for node in _float_linears(graph):
        if node.op_type == "If":
            # The seven relative-position tables are already long enough.
            # Each selected table lives inside the original model's subgraph.
            cond = producer[node.input[0]]
            branch = next(a.g for a in node.attribute if a.name == "then_branch")
            if (cond.op_type != "GreaterOrEqual" or len(branch.node) or len(branch.initializer) != 1
                    or nh.to_array(constants[cond.input[0]]) < nh.to_array(constants[cond.input[1]])):
                raise ValueError("Unresolved positional embedding")
            t = branch.initializer[0]
            t.name = node.output[0]
            constants[t.name] = t
            offsets[t.name] = raw.index(t.raw_data), len(t.raw_data)
        elif node.op_type != "GreaterOrEqual":
            node.name = ""
            node.input[:] = [name(k) for k in node.input]
            node.output[:] = [name(k) for k in node.output]
            nodes.append(node)

    initializers, generators = [], []
    for key, tensor in sorted(constants.items()):
        if key not in names:
            continue
        data = nh.to_array(tensor)
        if key.isdigit():
            offsets[key] = numeric[data.tobytes()]
        if key in offsets:
            offset, size = offsets[key]
            if raw[offset:offset + size] != data.tobytes():
                raise ValueError(f"Unexpected weight at {key}")
            ref = T(name=name(key), dims=tensor.dims, data_type=tensor.data_type, data_location=T.EXTERNAL)
            for field, value in [("location", SOURCE), ("offset", offset), ("length", size)]:
                ref.external_data.add(key=field, value=str(value))
            initializers.append(ref)
        elif data.nbytes > 1024 and "ConstantOfShape" in key and not data.any():
            # These zeros feed broadcastable Max and Sub operations.
            initializers.append(nh.from_array(np.array(0., np.float32), name(key)))
        elif data.nbytes > 1024 and data.ndim == 2 and data.dtype == np.int64:
            # Reconstruct attention indices from row and column offsets.
            a, b = data[:, :1], data[:1, :] - data[0, 0]
            if not np.array_equal(data, a + b):
                raise ValueError(f"Unexpected attention indices at {key}")
            initializers.extend([nh.from_array(a, name(key) + "a"), nh.from_array(b, name(key) + "b")])
            generators.append(h.make_node("Add", [name(key) + "a", name(key) + "b"], [name(key)]))
        else:
            if data.nbytes >= 1024:
                raise ValueError(f"Unexpected inline tensor at {key}")
            initializers.append(nh.from_array(data, name(key)))
    result = h.make_graph(generators + nodes, "OTORA Mandarin", graph.input, graph.output, initializers)
    return h.make_model(result, ir_version=7, opset_imports=[h.make_opsetid("", 13)])


def build(source, target):
    if source.name != SOURCE or source.stat().st_size != 62_667_212:
        raise ValueError("Unexpected checkpoint")
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        raise ValueError("Unexpected checkpoint")
    if target.resolve() == source.resolve():
        raise ValueError("Refusing to overwrite the checkpoint")
    with TemporaryDirectory(prefix="otora-export-") as tmp:
        workspace = Path(tmp)
        graph = _specialize(raw, workspace / "fixed.onnx").graph
        result = _external_graph(graph, raw).SerializeToString()
        (workspace / SOURCE).write_bytes(raw)
        (workspace / "zh.onnx").write_bytes(result)
        onnx.checker.check_model(str(workspace / "zh.onnx"))
    target.write_bytes(result)
    print(target, len(result), hashlib.sha256(result).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, default=ROOT / "assets/gpu/zh.onnx")
    args = parser.parse_args()
    build(args.source, args.output)
