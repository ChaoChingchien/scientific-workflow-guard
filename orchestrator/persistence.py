#!/usr/bin/env python3
"""Atomic state snapshots, content hashes and external-action idempotency."""

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path


class StaleSnapshotError(ValueError):
    pass


class PayloadMismatchError(ValueError):
    pass


def canonical_hash(data):
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class StateStore:
    def __init__(self, root, task_contract, task_graph):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.contract_hash = canonical_hash(task_contract)
        self.graph_hash = canonical_hash(task_graph)
        self.snapshot_path = self.root / "state_snapshot.json"
        self.checkpoint_dir = self.root / "checkpoints"
        self.checkpoint_dir.mkdir(exist_ok=True)
        self.idempotency_path = self.root / "idempotency_records.json"

    def _read_json(self, path, default):
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8"))

    def _write_json(self, path, data):
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(temporary, path)

    def latest(self):
        if not self.snapshot_path.exists():
            return None
        snapshot = self._read_json(self.snapshot_path, {})
        if snapshot.get("contract_hash") != self.contract_hash or snapshot.get("graph_hash") != self.graph_hash:
            raise StaleSnapshotError("Task contract or task graph changed; old checkpoint is invalid")
        if canonical_hash(snapshot.get("state")) != snapshot.get("state_hash"):
            raise StaleSnapshotError("Checkpoint state hash mismatch")
        return snapshot

    def save(self, state):
        previous = self.latest()
        revision = (previous or {}).get("revision", 0) + 1
        payload = {
            "version": "1.0",
            "revision": revision,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "contract_hash": self.contract_hash,
            "graph_hash": self.graph_hash,
            "state": state,
        }
        payload["state_hash"] = canonical_hash(state)
        self._write_json(self.snapshot_path, payload)
        history = self.checkpoint_dir / ("revision-{0:06d}.json".format(revision))
        self._write_json(history, payload)
        return payload

    def artifact_manifest(self, paths):
        records = []
        for raw_path in paths:
            path = Path(raw_path).resolve()
            path.relative_to(self.root)
            records.append({
                "path": str(path.relative_to(self.root)),
                "sha256": file_hash(path),
                "bytes": path.stat().st_size,
            })
        return {"artifacts": records, "manifest_hash": canonical_hash(records)}

    def verify_artifacts(self, expected_manifest):
        for record in expected_manifest.get("artifacts", []):
            path = (self.root / record["path"]).resolve()
            path.relative_to(self.root)
            if not path.is_file() or file_hash(path) != record["sha256"]:
                raise StaleSnapshotError("Artifact missing or changed: " + record["path"])
        return True

    def _idempotency_records(self):
        return self._read_json(self.idempotency_path, {"version": "1.0", "records": []})

    def external_action(self, key, payload):
        """Return the existing action decision or create an in-flight record."""
        data = self._idempotency_records()
        payload_hash = canonical_hash(payload)
        for record in data["records"]:
            if record["idempotency_key"] == key:
                if record["payload_hash"] != payload_hash:
                    raise PayloadMismatchError("Idempotency key was reused with different content")
                if record["status"] == "succeeded":
                    return {"decision": "reuse", "record": record}
                if record["status"] in ("started", "unknown"):
                    return {"decision": "reconcile_before_retry", "record": record}
                return {"decision": "retry_allowed_after_review", "record": record}
        record = {
            "idempotency_key": key,
            "payload_hash": payload_hash,
            "status": "started",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        data["records"].append(record)
        self._write_json(self.idempotency_path, data)
        return {"decision": "allow_once", "record": record}

    def complete_external_action(self, key, payload, status, result=None):
        data = self._idempotency_records()
        payload_hash = canonical_hash(payload)
        for record in data["records"]:
            if record["idempotency_key"] == key:
                if record["payload_hash"] != payload_hash:
                    raise PayloadMismatchError("Idempotency key was reused with different content")
                record["status"] = status
                record["completed_at"] = datetime.now(timezone.utc).isoformat()
                record["result"] = result
                self._write_json(self.idempotency_path, data)
                return record
        raise KeyError("Unknown idempotency key: " + key)


def recover_node_status(status):
    if status in ("running", "blocked", "reworking"):
        return "reworking"
    return status
