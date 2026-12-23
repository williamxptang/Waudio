"""Pictures as the page readers take them: PNG or JPEG bytes -> an H x W x 3 uint8 array in BGR order (OpenCV's, which
engine/ocr expects). OpenCV where it is installed (the OCR worker's own library), else Pillow.
(The model server's own copy of the app's engine/images.py (server split phase 3): the server runs without the app's code.)
"""
import io

import numpy as np


def decode(data):
    """-> the BGR array, or ValueError when the bytes aren't a picture either library reads."""
    try:
        import cv2
    except ImportError:
        cv2 = None
    if cv2 is not None:
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
        if img is None:
            raise ValueError("the image can't be read (send PNG or JPEG)")
        return img
    try:
        from PIL import Image
        return np.ascontiguousarray(np.asarray(Image.open(io.BytesIO(data)).convert("RGB"))[:, :, ::-1])
    except Exception:
        raise ValueError("the image can't be read (send PNG or JPEG)") from None
