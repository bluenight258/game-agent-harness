"""Generate a single local Kit. The model never chooses the target, scope or an operation."""
from __future__ import annotations

import json
import re

from .studio import StudioValidationError
from .ueh_kit import compile_kit_blueprint

# Ollama's R1 models can produce valid JSON with invented keys or inconsistent
# parent-relative coordinates. Let the model choose the design and supports,
# then compute exact face contact before running the same Kit validators.
_LAYER_INSTRUCTIONS = """你是 3D 造型设计师。只输出 {"layers":[...]}，按从下到上列出 1 至 8 个部件。
每件选择 shape（box 方块、cylinder 圆柱、sphere 球、cone 锥）、size（XYZ 全长，厘米）、color（#RRGGBB）。
圆柱和圆锥的 size 必须为 [直径,直径,高度]，球体为 [直径,直径,直径]。
第一件落地，后续默认放在上一件顶面。可选 on 为 base（底座顶面）、ground（地面）或 previous（上一件顶面）。
可选 offset_xy 为相对支撑中心的水平偏移，默认 [0,0]。可选 glow 为发光颜色 #RRGGBB。
尺寸尽量充满 envelope_cm，但任何一轴都不可超出。叠放总高不可超过可用高度。保留未要求改变的细节。
禁止输出指令、坐标路径和说明文字。"""


def layer_response_format():
    def vector(n):
        return dict(type="array", items=dict(type="number"), minItems=n, maxItems=n)

    color = dict(type="string", pattern="^#[0-9a-fA-F]{6}$")
    item = dict(type="object", additionalProperties=False, required=["shape", "size", "color"],
                properties=dict(shape=dict(type="string", enum=["box", "cylinder", "sphere", "cone"]),
                                size=vector(3), color=color,
                                on=dict(type="string", enum=["previous", "base", "ground"]),
                                offset_xy=vector(2), glow=color))
    schema = dict(type="object", additionalProperties=False, required=["layers"],
                  properties=dict(layers=dict(type="array", minItems=1, maxItems=8, items=item)))
    return {"type": "json_schema", "json_schema": {"name": "sculpt", "schema": schema}}


def _layers_to_parts(layers):
    if not isinstance(layers, list) or not 1 <= len(layers) <= 8:
        raise ValueError("Invalid layer count")
    parts = []
    for index, row in enumerate(layers):
        if (not isinstance(row, dict) or not {"shape", "size", "color"} <= row.keys()
                or row.keys() - {"shape", "size", "color", "on", "offset_xy", "glow"}):
            raise ValueError("Invalid layer")
        if row["shape"] not in ("box", "cylinder", "sphere", "cone") or any(
            not isinstance(row[key], str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", row[key])
            for key in ("color", "glow") if key in row
        ):
            raise ValueError("Invalid layer shape or color")
        dims, offset = row["size"], row.get("offset_xy", [0, 0])
        if (not isinstance(dims, list) or len(dims) != 3 or not isinstance(offset, list) or len(offset) != 2
                or not all(type(v) in (int, float) and -1e6 <= v <= 1e6 for v in dims + offset)
                or min(dims) <= 0):
            raise ValueError("Invalid dimensions")
        if ((row["shape"] in ("cylinder", "cone") and dims[0] != dims[1])
                or (row["shape"] == "sphere" and len(set(dims)) != 1)):
            raise StudioValidationError(
                f"第 {index + 1} 件的尺寸 {dims} 不符合造型。圆柱和圆锥的前两轴必须相等，球体三轴必须相等。",
                code="SCULPT_INVALID_DIAMETER",
            )
        support = row.get("on", "previous")
        if support not in ("ground", "base", "previous"):
            raise ValueError("Invalid support")
        part = dict(part_id=f"layer_{index}", shape=row["shape"], size=dims, material={"color": row["color"]})
        z = dims[2] / 2
        if index and support != "ground":
            below = parts[0 if support == "base" else -1]
            part["parent"] = below["part_id"]
            z += below["size"][2] / 2
        part["location"] = [*offset, z]
        if "glow" in row:
            part["material"].update(emissive=row["glow"], emissive_strength=3)
        parts.append(part)
    return parts


_INSTRUCTIONS = """你是 3D 造型设计师。根据用户指令与风格设计一件物体，已有部件时尽量保留未要求改变的细节。
只返回一个完整 JSON 对象 {"parts":[...]}。不要代码、工具、解释、路径、操作或坐标系外的内容。
每件用唯一英文 part_id，shape 选 box、cylinder、sphere、cone。size 是 XYZ 全长，location 是中心坐标，单位厘米。
原点在包络底面中心，X、Y 关于 0 对称，Z 向上。所有部件必须在 envelope_cm 内。根部件中心 Z 为自身高度的一半。
上层部件必须用 parent 指向支撑件，location 相对父件中心。上下叠放时子件 Z = (父高 + 子高) / 2。
零件须接触支撑件且不可互穿。优先 3 至 8 个部件。材料用 material.color、emissive（#RRGGBB）、metallic、roughness（0 至 1）。
例子仅说明格式，尺寸请按实际包络设计：
{"parts":[{"part_id":"base","shape":"box","size":[80,60,10],"location":[0,0,5],"material":{"color":"#293446"}},
{"part_id":"lamp","parent":"base","shape":"cylinder","size":[20,20,40],"location":[0,0,25],
"material":{"color":"#206677","emissive":"#35DFFF","emissive_strength":3},"light":{"intensity":120,"radius":150}}]}"""


def _compact_part(part):
    # Input comes from the validated Kit. Strip names, notes and compiler defaults.
    result = {k: v for k, v in part.items() if v and k not in ("group", "role", "material")}
    if not any(result["rotation"]):
        del result["rotation"]
    mat = part["material"]
    result["material"] = {key: mat[key] for key in ("color", "metallic", "roughness")}
    if mat["emissive_strength"]:
        result["material"].update(emissive=mat["emissive"], emissive_strength=mat["emissive_strength"])
    if mat["opacity"] < 1:
        result["material"]["opacity"] = mat["opacity"]
    return result


def _unique_object(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("Duplicate keys")
    return obj


def _decode(text, uid, layered):
    if len(text) > 65536:
        raise ValueError("Reply too large")
    text = re.sub(r"^\s*<think>.*?</think>", "", text, count=1, flags=re.I | re.S).strip()
    block = re.fullmatch(r"```(?:json)?\s*(.+?)\s*```", text, re.I | re.S)
    raw = json.loads(block[1] if block else text, object_pairs_hook=_unique_object)
    if not isinstance(raw, dict):
        raise ValueError("Expected an object")
    if layered:
        if raw.keys() != {"layers"}:
            raise ValueError("Expected layers only")
        raw = {"parts": _layers_to_parts(raw["layers"])}
    # Never overwrite a mismatched UID. The Kit validator must reject it.
    return {"version": 1, "entity_uid": uid, **raw}


def generate_kit(complete, *, uid, size, style, prompt, current, layered=False):
    if (not isinstance(prompt, str) or len(prompt) > 1500 or not isinstance(style, str)
            or len(style) > 100 or not (style.strip() or prompt.strip())):
        raise StudioValidationError("请指定风格或输入 1500 字以内的精修指令。", code="INVALID_SCULPT_PROMPT")
    context = dict(envelope_cm=size, style=style.strip(), prompt=prompt.strip())
    if current:
        context["current_parts"] = [_compact_part(part) for part in current["parts"]]
    request = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    if len(request) > 12000:
        raise StudioValidationError("当前实体的部件过多，请先简化再精修。", code="SCULPT_CONTEXT_TOO_LARGE")
    instructions = _LAYER_INSTRUCTIONS if layered else _INSTRUCTIONS
    messages = [{"role": "system", "content": instructions}, {"role": "user", "content": request}]
    for attempt in (1, 2):
        text = complete(messages)
        try:
            blueprint = _decode(text, uid, layered)
            compile_kit_blueprint(blueprint, target_entity_uid=uid, envelope=size)
            return blueprint, attempt
        except StudioValidationError as exc:
            reason = exc.code
            hint = str(exc).replace(uid, "target")[:240]
            if attempt == 1 and not layered:
                previous = json.dumps({"parts": blueprint.get("parts")}, ensure_ascii=False)
                if len(previous) < 5000 and uid not in previous:
                    messages.append({"role": "assistant", "content": previous})
        except (ValueError, RecursionError):
            reason = "INVALID_JSON"
            hint = '只返回有效的 layers 结构。' if layered else '只返回完整的 {"parts":[...]}，不得出现重复字段。'
        messages.append({"role": "user", "content": f"未通过校验。{hint} 请简化造型并重新生成完整 JSON。"})
    raise StudioValidationError(f"两次模型提案均未通过校验（{reason}）。请调整指令或改用本地模板。",
                                code="SCULPT_INVALID_REPLY", details={"reason": reason, "attempts": 2})
