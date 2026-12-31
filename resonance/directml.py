"""Small binding to the pinned Windows x64 DirectML runtime.

Keep the regular Python ONNX Runtime and its CPU kernels unchanged. The
optional DLL has its own OrtApi table, no shared Python modules or handles.
Only the fixed-shape, single-input/single-output models below are supported.
"""

import ctypes as c
from contextlib import ExitStack, contextmanager
from functools import lru_cache

import numpy as np

_P = c.c_void_p
_I = c.c_int
_S = c.c_size_t
_B = c.c_char_p

# OrtApi v24, onnxruntime_c_api.h v1.24.4. Slots are append-only.
class _Runtime:
    def __init__(self, directml, onnx):
        self.dml = c.WinDLL(str(directml))
        self.lib = c.WinDLL(str(onnx))
        base = self.lib.OrtGetApiBase
        base.restype = c.POINTER(_P)
        table = c.WINFUNCTYPE(c.POINTER(_P), c.c_uint32)(base()[0])(24)
        if not table:
            raise RuntimeError("Incompatible DirectML runtime")

        def bind(index, result, *args):
            return c.WINFUNCTYPE(result, *args)(table[index])

        self.message = bind(2, _B, _P)
        self.release_status = bind(93, None, _P)

        def check(status, function, args):
            if status:
                try:
                    raise RuntimeError(self.message(status).decode("utf-8", errors="replace")[:300])
                finally:
                    self.release_status(status)

        def checked(index, *args):
            fn = bind(index, _P, *args)
            fn.errcheck = check
            return fn

        self.env = checked(3, _I, _B, _P)
        self.no_telemetry = checked(6, _P)
        self.session = checked(7, _P, c.c_wchar_p, _P, _P)
        self.run = checked(9, _P, _P, _P, _P, _S, _P, _S, _P)
        self.options = checked(10, _P)
        self.sequential = checked(13, _P, _I)
        self.no_mem_pattern = checked(17, _P)
        self.threads = checked(24, _P, _I)
        self.tensor = checked(49, _P, _P, _S, _P, _S, _I, _P)
        self.memory = checked(69, _I, _I, _P)
        self.config = checked(130, _P, _B, _B)
        self.provider = self.lib.OrtSessionOptionsAppendExecutionProvider_DML
        self.provider.argtypes = [_P, _I]
        self.provider.restype = _P
        self.provider.errcheck = check
        self.free_env = bind(92, None, _P)
        self.free_memory = bind(94, None, _P)
        self.free_session = bind(95, None, _P)
        self.free_tensor = bind(96, None, _P)
        self.free_options = bind(100, None, _P)


@lru_cache(maxsize=1)
def _runtime(directml, onnx):
    return _Runtime(directml, onnx)


_SHAPES = {
    "zh": ("x", "log_probs", (1, 700, 80), (1, 173, 1000)),
    "ja": ("input_values", "logits", (1, 112000), (1, 349, 47)),
    "en": ("input_values", "logits", (1, 112000), (1, 349, 32)),
    "vocals": ("input", "output", (1, 4, 2048, 256), (1, 4, 2048, 256)),
}


@contextmanager
def inference(libs, model, kind):
    """Yield one serial callable. The Mandarin worker can reuse it for a short burst."""
    name, output, shape, result_shape = _SHAPES[kind]
    rt = _runtime(*libs)
    with ExitStack() as scope:
        def create(stack, init, release, *args):
            handle = _P()
            init(*args, c.byref(handle))
            stack.callback(release, handle)
            return handle

        env = create(scope, rt.env, rt.free_env, 3, b"OTORA")
        rt.no_telemetry(env)
        opts = create(scope, rt.options, rt.free_options)
        rt.sequential(opts, 0)
        rt.no_mem_pattern(opts)
        rt.threads(opts, 1)
        rt.config(opts, b"session.intra_op.allow_spinning", b"0")
        rt.config(opts, b"session.disable_cpu_ep_fallback", b"1")
        rt.provider(opts, 0)
        native = create(scope, rt.session, rt.free_session, env, str(model), opts)
        memory = create(scope, rt.memory, rt.free_memory, 0, 0)
        names, outputs = (_B * 1)(name.encode()), (_B * 1)(output.encode())

        def run(array):
            if array.shape != shape or array.dtype != np.float32:
                raise ValueError("Invalid model input")
            data = np.ascontiguousarray(array)
            result = np.empty(result_shape, np.float32)
            with ExitStack() as call:
                def tensor(buffer):
                    dims = (c.c_int64 * buffer.ndim)(*buffer.shape)
                    return create(call, rt.tensor, rt.free_tensor, memory, buffer.ctypes.data,
                                  buffer.nbytes, dims, buffer.ndim, 1)

                src, dst = tensor(data), tensor(result)
                rt.run(native, None, names, c.byref(src), 1, outputs, 1, c.byref(dst))
            if not np.isfinite(result).all():
                raise ValueError("Non-finite GPU output")
            return result
        yield run
