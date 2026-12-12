"""Bounded image attachments for authenticated demand snapshots."""

import base64
import binascii
import hashlib

MAX_IMAGES = 10
MAX_IMAGE = 1024 * 1024
MAX_SNAPSHOT = 15 * 1024 * 1024
MEDIA_SIGNATURES = {
    "image/png": b"\x89PNG\r\n\x1a\n",
    "image/jpeg": b"\xff\xd8\xff",
}


def validate_images(images):
    if not isinstance(images, list) or not 1 <= len(images) <= MAX_IMAGES:
        raise ValueError("需求需要 1–10 张 PNG 或 JPEG 图片。")
    records = []
    for image in images:
        if not isinstance(image, dict) or set(image) != {"media_type", "body"}:
            raise ValueError("图片附件格式无效。")
        media, body = image["media_type"], image["body"]
        if not isinstance(media, str) or media not in MEDIA_SIGNATURES or not isinstance(body, str):
            raise ValueError("图片附件仅支持 PNG 或 JPEG。")
        if len(body) > 4 * ((MAX_IMAGE + 2) // 3):
            raise ValueError("单张图片最大 1 MiB。")
        try:
            raw = base64.b64decode(body, validate=True)
        except (ValueError, binascii.Error) as error:
            raise ValueError("图片无法解码。") from error
        if len(raw) > MAX_IMAGE or not raw.startswith(MEDIA_SIGNATURES[media]):
            raise ValueError("图片格式与内容不一致或超过 1 MiB。")
        records.append({"media_type": media, "body": base64.b64encode(raw).decode("ascii"),
                        "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)})
    return records


def image_metadata(images):
    return [{key: value for key, value in image.items() if key != "body"} for image in images]
