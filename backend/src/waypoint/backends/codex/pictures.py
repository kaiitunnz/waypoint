"""Where Codex thread items hold pictures."""

from collections.abc import Mapping
from typing import Any

from waypoint.backends.codex.normalize import extract_item
from waypoint.backends.pictures import (
    InlinePicture,
    PictureReader,
    PictureSplit,
    data_url_picture,
    split_blocks,
)

# How base64 starts for a PNG, a JPEG, a GIF, a WebP and an SVG.
_BASE64_SIGNATURES = ("iVBOR", "/9j/", "R0lGOD", "UklGR", "PHN2Zy", "PD94bW")
# The fields of an MCP result a server fills as it likes.
_FREE_RESULT_FIELDS = ("structuredContent", "_meta")


def split_result_pictures(
    text: str, metadata: Mapping[str, Any]
) -> PictureSplit | None:
    """Take the pictures out of the item kept in ``metadata["payload"]``. The
    event's text only ever names them."""
    payload = metadata.get("payload")
    if not isinstance(payload, dict) or not isinstance(payload.get("item"), dict):
        return None
    split = _split_item(extract_item(payload))
    if split is None:
        return None
    item, pictures = split
    return PictureSplit(
        text, {**metadata, "payload": {**payload, "item": item}}, pictures
    )


def _split_item(
    item: dict[str, Any],
) -> tuple[dict[str, Any], list[InlinePicture]] | None:
    match item.get("type"):
        case "mcpToolCall":
            return _split_mcp(item)
        case "dynamicToolCall":
            return _split_field(item, "contentItems", _dynamic_picture, "inputText")
        case "functionCallOutput":
            return _split_field(item, "output", _function_picture, "input_text")
        case "imageGeneration":
            # Events stored with the generated image still on the item.
            result = item.get("result")
            if isinstance(result, str) and result.startswith(_BASE64_SIGNATURES):
                return {**item, "result": ""}, [InlinePicture(result, "image/png")]
    return None


def _split_field(
    holder: dict[str, Any], key: str, picture_of: PictureReader, text_type: str
) -> tuple[dict[str, Any], list[InlinePicture]] | None:
    blocks = holder.get(key)
    if not isinstance(blocks, list):
        return None
    kept, pictures = split_blocks(blocks, picture_of, text_type)
    if not pictures:
        return None
    return {**holder, key: kept}, pictures


def _split_mcp(
    item: dict[str, Any],
) -> tuple[dict[str, Any], list[InlinePicture]] | None:
    result = item.get("result")
    if not isinstance(result, dict):
        return None
    content = result.get("content")
    pictures: list[InlinePicture] = []
    if isinstance(content, list):
        content, pictures = split_blocks(content, _mcp_picture, "text")
    held = {picture.encoded for picture in pictures}
    free: dict[str, Any] = {}
    found = len(pictures)
    for name in _FREE_RESULT_FIELDS:
        if result.get(name) is not None:
            free[name], repeated = _without(result[name], held, pictures)
            found += repeated
    if not found:
        return None
    result = {**result, **free}
    if isinstance(content, list):
        result["content"] = content
    return {**item, "result": result}, pictures


def _without(
    value: Any, held: set[str], pictures: list[InlinePicture]
) -> tuple[Any, int]:
    """``value`` with every picture in it named instead, and how many there were.
    A picture not ``held`` yet is added to ``pictures``."""
    picture = None
    if isinstance(value, str):
        if value in held:
            return "[image]", 1
        picture = data_url_picture(value)
        if picture and not picture.mime.startswith("image/"):
            picture = None
    elif isinstance(value, dict):
        picture = _mcp_picture(value)
        if picture and not picture.encoded.startswith(_BASE64_SIGNATURES):
            picture = None
    if picture is not None:
        if picture.encoded not in held:
            held.add(picture.encoded)
            pictures.append(picture)
        return "[image]", 1
    if isinstance(value, dict):
        entries = {key: _without(item, held, pictures) for key, item in value.items()}
        return (
            {key: item for key, (item, _) in entries.items()},
            sum(count for _, count in entries.values()),
        )
    if isinstance(value, list):
        items = [_without(item, held, pictures) for item in value]
        return [item for item, _ in items], sum(count for _, count in items)
    return value, 0


def _mcp_picture(block: dict[str, Any]) -> InlinePicture | None:
    match block.get("type"):
        case "image":
            data, mime = block.get("data"), block.get("mimeType")
        case "resource" if isinstance(resource := block.get("resource"), dict):
            data, mime = resource.get("blob"), resource.get("mimeType")
            if not (isinstance(mime, str) and mime.startswith("image/")):
                return None
        case _:
            return None
    if not isinstance(data, str) or not data:
        return None
    return InlinePicture(data, mime if isinstance(mime, str) else "")


def _dynamic_picture(block: dict[str, Any]) -> InlinePicture | None:
    if block.get("type") != "inputImage":
        return None
    return data_url_picture(block.get("imageUrl"))


def _function_picture(block: dict[str, Any]) -> InlinePicture | None:
    if block.get("type") != "input_image":
        return None
    return data_url_picture(block.get("image_url"))
