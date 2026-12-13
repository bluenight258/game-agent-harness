"""Read-only, single-mesh proposals for the Studio inspector."""
from __future__ import annotations

import re

from .sculpt_preview import scene_kit
from .semantic_fusion import cluster_semantic_entities, valid_entity_uid
from .studio import StudioValidationError, compile_sketch_specs, kit_world_frame, persisted_kit_blueprint
from .studio_collab import validate_and_filter_studio_ops
from .ueh_kit import compile_kit_blueprint
from .ueh_kit.edit import edit_kit_mesh


def _check_changes(changes):
    if not isinstance(changes, dict) or not changes or changes.keys() - {"size", "location", "rotation", "color"}:
        raise StudioValidationError("请只提交要修改的尺寸、位置、旋转或颜色。", code="INVALID_KIT_EDIT")
    for key in ("location", "size", "rotation"):
        if key not in changes:
            continue
        values = changes[key]
        lo = .1 if key == "size" else -1e9
        if (not isinstance(values, list) or len(values) != 3
                or not all(type(v) in (int, float) and lo <= v <= 1e9 for v in values)):
            raise StudioValidationError("位置、旋转和尺寸需提供三个有限数值，尺寸不得小于 0.1 cm。",
                                        code="INVALID_KIT_EDIT", details={"field": key})
    if "color" in changes and (not isinstance(changes["color"], str)
                               or not re.fullmatch(r"#[a-fA-F0-9]{6}", changes["color"])):
        raise StudioValidationError("颜色需使用 #RRGGBB 格式。", code="INVALID_KIT_EDIT")


def build_kit_edit(body):
    uid, pid = valid_entity_uid(body.get("entity_uid")), body.get("part_id")
    if not uid:
        raise StudioValidationError("无效的实体标识。", code="INVALID_UID")
    if not isinstance(pid, str) or not pid:
        raise StudioValidationError("请指定一个部件。", code="INVALID_KIT_EDIT")
    if body.get("proposal_mode", True) is not True:
        raise StudioValidationError("部件编辑只允许生成提案。", code="INVALID_PROPOSAL_MODE")
    changes = body.get("changes")
    _check_changes(changes)
    if "rotation" in changes:
        # Scene meshes expose RPY. The Kit compiler expects UE's pitch, yaw, roll.
        roll, pitch, yaw = changes["rotation"]
        changes = dict(changes, rotation=(pitch, yaw, roll))
    sketch = compile_sketch_specs(body)["sketch"]
    host = next((p for p in sketch["primitives"] if p["entity_uid"] == uid and "kit_blueprint" in p), None)
    if host is None:
        raise StudioValidationError("未找到对应的精修实体。", code="NOT_FOUND")
    entity = next(e for e in cluster_semantic_entities(sketch) if e["entity_uid"] == uid)
    if entity["lock"] == "locked":
        raise StudioValidationError("目标实体已锁定。", code="TARGET_LOCKED")
    size, anchor = kit_world_frame(sketch, entity, host)
    blueprint, edited_id, expanded = edit_kit_mesh(host["kit_blueprint"], uid, size, pid, changes)
    compiled = compile_kit_blueprint(blueprint, target_entity_uid=uid, envelope=size, anchor=anchor)
    op = dict(op="update_primitive", id=host["id"], fields=dict(kit_blueprint=persisted_kit_blueprint(compiled)))
    patch = validate_and_filter_studio_ops([op], dict(sketch, proposal_mode=True))
    if patch["ops"] != [op]:
        raise StudioValidationError("部件提案未通过画板校验。", code="INVALID_KIT_EDIT",
                                    details={"blocked": patch["blocked_ops"]})
    patch.update(target_entity_uid=uid, member_ids=entity["member_ids"], lock=entity["lock"],
                 edited_part_id=edited_id, expanded_parts=expanded)
    if expanded:
        patch["summary"] += "。相关联的阵列、镜像或复合结构已拆为独立部件。"
    return dict(studio_patch=patch, scene_kits=[scene_kit(compiled, entity, host, size, anchor)])
