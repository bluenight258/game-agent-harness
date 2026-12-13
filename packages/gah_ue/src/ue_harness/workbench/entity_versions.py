"""Durable history for confirmed Studio entities. Restore previews are read-only."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
import hashlib
import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .semantic_fusion import valid_entity_uid
from .studio import StudioStore, StudioValidationError
from .ueh_kit import COMPILER_VERSION, normalize_kit_blueprint


# Share the read/check/replace critical section across Workbench store instances.
_LOCK = threading.RLock()
_GEOMETRY = {
    "kind", "shape", "floor_id", "x", "y", "z", "x1", "x2", "y1", "y2",
    "width", "height", "depth", "radius", "points", "vertices", "path", "holes",
    "location", "position", "rotation", "scale", "size", "steps", "clockwise",
}
_CONTENT = ("kind", "primitive_snapshot", "kit_blueprint", "kit_hash", "compiler_version")


def _checked_uid(value):
    uid = valid_entity_uid(value)
    if not uid:
        raise StudioValidationError("Invalid entity UUID", code="INVALID_ENTITY_UID")
    return uid


def _index(version):
    return {p["id"]: p for p in version["primitive_snapshot"]}


def _find(history, version_id):
    for record in history["versions"]:
        if record["version_id"] == version_id:
            return record
    raise StudioValidationError("Unknown entity version", code="VERSION_NOT_FOUND")


def _head(history):
    versions = history["versions"]
    return versions[-1]["version_id"] if versions else None


def _restore_target(history, version_id, expected_head):
    actual = _head(history)
    if not expected_head or expected_head != actual:
        raise StudioValidationError(
            "VERSION_HEAD_CONFLICT: entity history has changed", code="VERSION_HEAD_CONFLICT",
            details={"expected_head": expected_head, "head_version_id": actual},
        )
    return _find(history, version_id)


def _append(history, snapshot, label, source):
    if not isinstance(label, str) or len(label) > 128:
        raise StudioValidationError("Invalid version label", code="INVALID_LABEL")
    versions = history["versions"]
    # Member order is incidental. Only compare with the head so older states
    # can be restored without moving the head backwards.
    if versions and _index(versions[-1]) == _index(snapshot) and versions[-1]["kit_hash"] == snapshot["kit_hash"]:
        return versions[-1]
    number = versions[-1]["rev_num"] + 1 if versions else 1
    record = {
        "version_id": str(uuid.uuid4()), "rev_num": number, "label": label or f"V{number}",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "parent_version_id": _head(history), "source": source, **snapshot,
    }
    versions.append(record)
    return record


class EntityVersionStore:
    """One workspace/backend/world/prefix/floor scope. Writes return the saved record."""

    def __init__(self, studio: StudioStore | Path | str, *, world: str, prefix: str,
                 backend_mode: str, floor_id: str = "all", workspace: str | None = None):
        self.studio = studio if isinstance(studio, StudioStore) else StudioStore(studio)
        root = self.studio.root_dir
        self.key = dict(workspace=str(workspace or root.resolve()), backend_mode=backend_mode,
                        world=world, prefix=prefix, floor_id=floor_id)
        if not all(isinstance(v, str) and v.strip() for v in self.key.values()):
            raise StudioValidationError("Empty version scope", code="INVALID_SCOPE")
        raw = json.dumps(self.key, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        self.ws_hash = hashlib.sha256(raw.encode()).hexdigest()
        self.directory = root / "entity_versions" / "v1" / self.ws_hash

    def _load(self, uid):
        path = self.directory / f"{uid}.json"
        try:
            with _LOCK:
                data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return dict(version=1, key=self.key, entity_uid=uid, versions=[], idempotency_keys={})
        except (ValueError, OSError) as exc:
            raise StudioValidationError("Unreadable version history", code="INVALID_HISTORY") from exc
        if (not isinstance(data, dict) or data.get("version") != 1 or data.get("key") != self.key
                or data.get("entity_uid") != uid or not isinstance(data.get("versions"), list)
                or not isinstance(data.get("idempotency_keys"), dict)):
            raise StudioValidationError("Invalid version history", code="INVALID_HISTORY")
        ids = set()
        for record in data["versions"]:
            if (not isinstance(record, dict) or not all(k in record for k in _CONTENT)
                    or not isinstance(record.get("version_id"), str) or not record["version_id"]
                    or record["version_id"] in ids or type(record.get("rev_num")) is not int
                    or not isinstance(record.get("label"), str) or not isinstance(record.get("source"), dict)
                    or not isinstance(record.get("created_at_utc"), str) or "parent_version_id" not in record
                    or record["kind"] not in ("whitebox", "kit")
                    or (record["kind"] == "kit" and (not isinstance(record["kit_blueprint"], dict)
                        or not isinstance(record["kit_blueprint"].get("parts"), list)))
                    or not isinstance(record["primitive_snapshot"], list) or not record["primitive_snapshot"]
                    or any(not isinstance(p, dict) or not isinstance(p.get("id"), str)
                           or p.get("entity_uid") != uid for p in record["primitive_snapshot"])):
                raise StudioValidationError("Invalid version record", code="INVALID_HISTORY")
            ids.add(record["version_id"])
        if any(not isinstance(v, str) or v not in ids for v in data["idempotency_keys"].values()):
            raise StudioValidationError("Invalid version references", code="INVALID_HISTORY")
        return data

    def _save(self, history):
        path = self.directory / (history["entity_uid"] + ".json")
        versions = history["versions"]
        if len(versions) > 200:
            del versions[1:-199]
        retained = {v["version_id"] for v in versions}
        keys = [(k, v) for k, v in history["idempotency_keys"].items() if v in retained]
        history["idempotency_keys"] = dict(keys[-256:])
        self.studio._atomic_write_json(path, history)

    def _check_floor(self, member):
        floor = self.key["floor_id"]
        if floor != "all" and member.get("floor_id", floor) != floor:
            raise StudioValidationError("Member outside version scope", code="INVALID_SCOPE")

    def _snapshot(self, uid, members, kit):
        # JSON round-trip detaches caller data and normalizes tuples from the compiler.
        members, kit = json.loads(json.dumps([members, kit], allow_nan=False))
        if not isinstance(members, list) or not members:
            raise StudioValidationError("Missing entity members", code="INVALID_MEMBERS")
        seen = set()
        host = None
        for p in members:
            if not isinstance(p, dict) or valid_entity_uid(p.get("entity_uid")) != uid:
                raise StudioValidationError("Foreign entity member", code="INVALID_MEMBERS")
            self._check_floor(p)
            pid = p.get("id")
            if not isinstance(pid, str) or not pid.strip() or pid in seen:
                raise StudioValidationError("Missing or duplicate member id", code="INVALID_MEMBERS")
            seen.add(pid)
            p["entity_uid"] = uid
            if p.get("kit_blueprint") is not None:
                if host is not None:
                    raise StudioValidationError("Multiple Kit hosts", code="INVALID_MEMBERS")
                host = p
            else:
                p.pop("kit_blueprint", None)
                p.pop("kit_hash", None)

        if kit is None and host is not None:
            kit = host["kit_blueprint"]
        digest = compiler = None
        if kit is not None:
            if not isinstance(kit, dict) or valid_entity_uid(kit.get("entity_uid")) != uid:
                raise StudioValidationError("Wrong Kit owner", code="KIT_OWNERSHIP_VIOLATION")
            if host is None:
                host = next((p for p in members if p.get("entity_primary")), members[0])
            normalized = normalize_kit_blueprint(
                kit, target_entity_uid=uid, envelope=(1, 1, 1), budget=None,
            )
            digest, compiler = normalized.kit_hash, COMPILER_VERSION
            kit = dict(version=normalized.version, entity_uid=uid, parts=[asdict(p) for p in normalized.parts])
            kit = json.loads(json.dumps(kit, allow_nan=False))
            host.update(kit_blueprint=kit, kit_hash=digest)
        return dict(kind="kit" if kit else "whitebox", primitive_snapshot=members,
                    kit_blueprint=kit, kit_hash=digest, compiler_version=compiler)

    def ensure_initial(self, entity_uid, members):
        uid = _checked_uid(entity_uid)
        with _LOCK:
            history = self._load(uid)
            if not history["versions"]:
                _append(history, self._snapshot(uid, members, None), "", {"type": "initial"})
                self._save(history)

    def list_versions(self, entity_uid):
        uid = _checked_uid(entity_uid)
        history = self._load(uid)
        summaries = [{k: v for k, v in r.items() if k not in ("primitive_snapshot", "kit_blueprint")}
                     for r in history["versions"]]
        return dict(entity_uid=uid, versions=summaries, head_version_id=_head(history), total=len(summaries))

    def get_version(self, entity_uid, version_id):
        return _find(self._load(_checked_uid(entity_uid)), version_id)

    def record_transition(self, entity_uid, *, before_members, after_members, before_kit=None,
                          after_kit=None, label="", source=None, idempotency_key=None):
        """Persist both sides of the first confirmed change in one atomic replace."""
        uid = _checked_uid(entity_uid)
        with _LOCK:
            history = self._load(uid)
            keys = history["idempotency_keys"]
            if idempotency_key is not None:
                if not isinstance(idempotency_key, str) or not idempotency_key.strip():
                    raise StudioValidationError("Invalid plan key", code="INVALID_IDEMPOTENCY_KEY")
                if idempotency_key in keys:
                    return _find(history, keys[idempotency_key])
            head = _head(history)
            if head is None:
                initial = self._snapshot(uid, before_members, before_kit)
                _append(history, initial, "", {"type": "initial"})
            after = self._snapshot(uid, after_members, after_kit)
            result = _append(history, after, label, source if source is not None else {"type": "transition"})
            if idempotency_key is not None:
                keys[idempotency_key] = result["version_id"]
            if head != _head(history) or idempotency_key is not None:
                self._save(history)
            return result

    def save_manual_snapshot(self, entity_uid, *, members, kit_blueprint=None, label="", source=None):
        uid = _checked_uid(entity_uid)
        snapshot = self._snapshot(uid, members, kit_blueprint)
        with _LOCK:
            history = self._load(uid)
            head = _head(history)
            result = _append(history, snapshot, label, source if source is not None else {"type": "manual"})
            if head != _head(history):
                self._save(history)
            return result

    def diff_versions(self, entity_uid, from_version_id, to_version_id):
        history = self._load(_checked_uid(entity_uid))
        before, after = (_find(history, vid) for vid in (from_version_id, to_version_id))
        left, right = _index(before), _index(after)
        geometry, attributes = {}, {}
        for pid in sorted(left.keys() & right.keys()):
            a, b = left[pid], right[pid]
            for field in sorted((a.keys() | b.keys()) - {"kit_blueprint", "kit_hash"}):
                if field in a and field in b and a[field] == b[field]:
                    continue
                changes = geometry if field in _GEOMETRY or field.endswith(("_cm", "_deg")) else attributes
                changes.setdefault(pid, {})[field] = {"before": a.get(field), "after": b.get(field)}
        n, m = (len((r["kit_blueprint"] or {}).get("parts", [])) for r in (before, after))
        return dict(from_version_id=from_version_id, to_version_id=to_version_id,
                    added_member_ids=sorted(right.keys() - left.keys()),
                    removed_member_ids=sorted(left.keys() - right.keys()),
                    geometry_changes=geometry, attribute_changes=attributes,
                    kit_hash_changed=before["kit_hash"] != after["kit_hash"],
                    kit_hash=dict(before=before["kit_hash"], after=after["kit_hash"]),
                    part_count=dict(before=n, after=m, delta=m - n))

    def build_restore_patch(self, entity_uid, *, version_id, expected_head, current_sketch):
        """Return a canvas patch without editing the sketch or advancing history."""
        uid = _checked_uid(entity_uid)
        target = _restore_target(self._load(uid), version_id, expected_head)
        members = target["primitive_snapshot"]
        ids = set()
        for p in members:
            if valid_entity_uid(p.get("entity_uid")) != uid:
                raise StudioValidationError("Foreign restore member", code="INVALID_HISTORY")
            self._check_floor(p)
            ids.add(p["id"])
            if target["kit_blueprint"] is None:
                p.pop("kit_blueprint", None)
                p.pop("kit_hash", None)
        # Canvas merge deletes by UID or primitive id, then upserts by primitive id.
        for p in current_sketch["primitives"]:
            if valid_entity_uid(p.get("entity_uid")) == uid:
                self._check_floor(p)
            elif p.get("id") in ids or p.get("id") == uid:
                raise StudioValidationError("Restore would affect another entity", code="MEMBER_ID_CONFLICT")
        return {"delete_uids": [uid], "upsert": members}

    def commit_restore_version(self, entity_uid, *, version_id, expected_head, label=""):
        """Call only after successful execution. Recheck the head and reuse the archived Kit."""
        uid = _checked_uid(entity_uid)
        with _LOCK:
            history = self._load(uid)
            target = _restore_target(history, version_id, expected_head)
            snapshot = deepcopy({k: target[k] for k in _CONTENT})
            result = _append(history, snapshot, label, {"type": "restore", "restored_from": version_id})
            if _head(history) != expected_head:
                self._save(history)
            return result
