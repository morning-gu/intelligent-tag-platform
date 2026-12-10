"""向量编解码：float32 little-endian 字节往返。

向量一律 L2 归一化（Embedder 契约保证）。
"""

import numpy as np

# 统一 little-endian float32：BLOB 字节格式不随平台字节序漂移
_VECTOR_DTYPE = "<f4"


def encode_vector(vec: np.ndarray) -> bytes:
    """float32 little-endian 序列化为 bytes（DB BLOB 存储格式）。"""
    return np.asarray(vec, dtype=_VECTOR_DTYPE).tobytes()


def decode_vector(blob: bytes) -> np.ndarray:
    """bytes 反序列化为一维 float32 向量。

    frombuffer 结果只读且与入参共享内存，拷贝一份交出可写独立数组。
    """
    return np.frombuffer(blob, dtype=_VECTOR_DTYPE).copy()
