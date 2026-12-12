"""向量编解码测试：float32 little-endian 往返。"""

import numpy as np

from tagplatform.capabilities.vectors import decode_vector, encode_vector


def test_vector_roundtrip():
    v = np.array([0.1, 0.2, 0.3], dtype=np.float32)
    assert np.allclose(decode_vector(encode_vector(v)), v)
