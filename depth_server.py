"""UniDepthV2 small on the Jetson's GPU (TensorRT), as a program of its own: align.py's Depth starts it and talks to it
through its standard input and output. In: a picture, HEIGHT x WIDTH x 3 bytes, BGR. Out: the depth of every pixel in
metres, HEIGHT x WIDTH 32-bit floats. It ends when its input closes. Runs in ~/.local/share/path-depth/venv, which has
tensorrt-cu13 and cuda-python; the camera app's own Python needs neither.

    depth_server.py ENGINE FX FY CX CY      the colour camera's matrix for the WIDTH x HEIGHT picture

UniDepth's code and weights are CC BY-NC 4.0: not for commercial use. They are not in this repo.
"""
import os
import sys

import numpy as np
import tensorrt
from cuda.bindings import runtime as cuda

WIDTH, HEIGHT = 518, 392  # Of the pictures the engine takes


def call(function, *args):  # A CUDA call: (error, results...) -> the result, or an exception
    error, *results = function(*args)
    if error != cuda.cudaError_t.cudaSuccess:
        raise RuntimeError(f"{function.__name__}: {error}")
    return results[0] if results else None


def main(engine_file, *numbers):
    fx, fy, cx, cy = map(float, numbers)
    answers = os.fdopen(os.dup(1), "wb", buffering=0)
    os.dup2(2, 1)  # Whatever the libraries print must not get between the answers
    engine = tensorrt.Runtime(tensorrt.Logger(tensorrt.Logger.ERROR)).deserialize_cuda_engine(open(engine_file, "rb").read())
    if engine is None:
        sys.exit("the engine does not load on this machine")
    context = engine.create_execution_context()
    stream = call(cuda.cudaStreamCreate)

    across, down = np.meshgrid(np.arange(WIDTH) + 0.5, np.arange(HEIGHT) + 0.5)  # UniDepth counts from the corner of a pixel
    rays = np.stack([(across - cx) / fx, (down - cy) / fy, np.ones_like(across)])
    rays = (rays / np.linalg.norm(rays, axis=0))[None].astype(np.float32)
    picture = np.empty((1, 3, HEIGHT, WIDTH), np.float32)
    depth = np.empty((1, 1, HEIGHT, WIDTH), np.float32)
    places = {}
    for name, array in (("picture", picture), ("rays", rays), ("depth", depth)):
        places[name] = call(cuda.cudaMalloc, array.nbytes)
        context.set_tensor_address(name, int(places[name]))
    to_gpu, from_gpu = cuda.cudaMemcpyKind.cudaMemcpyHostToDevice, cuda.cudaMemcpyKind.cudaMemcpyDeviceToHost
    call(cuda.cudaMemcpy, places["rays"], rays.ctypes.data, rays.nbytes, to_gpu)

    size = WIDTH * HEIGHT * 3
    while True:
        data = sys.stdin.buffer.read(size)
        if len(data) < size:  # The app closed it
            return
        bgr = np.frombuffer(data, np.uint8).reshape(HEIGHT, WIDTH, 3)
        picture[0] = bgr[:, :, ::-1].transpose(2, 0, 1)
        call(cuda.cudaMemcpy, places["picture"], picture.ctypes.data, picture.nbytes, to_gpu)
        if not context.execute_async_v3(stream):
            sys.exit("the engine did not run")
        call(cuda.cudaStreamSynchronize, stream)
        call(cuda.cudaMemcpy, depth.ctypes.data, places["depth"], depth.nbytes, from_gpu)
        view = memoryview(depth).cast("B")
        while view:  # A pipe may take only part of it
            view = view[answers.write(view):]


if __name__ == "__main__":
    main(*sys.argv[1:])
