"""Append-only, hash-chained local journal for decoded Binance user-stream events.

The journal is evidence for recovery, not authority to place or cancel orders.
Any malformed line, sequence gap, or hash mismatch fails closed.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Tuple


class JournalIntegrityError(RuntimeError):
    """Raised when the journal cannot be trusted or safely extended."""


class BinanceUserStreamJournal:
    VERSION = 1
    DEFAULT_MAX_BYTES = 64 * 1024 * 1024
    _lock = threading.RLock()

    def __init__(self, path: str | Path, max_bytes: int = DEFAULT_MAX_BYTES):
        self.path = Path(path)
        self.max_bytes = int(max_bytes)
        if self.max_bytes <= 0:
            raise ValueError("max_bytes must be positive")

    @staticmethod
    def _canonical(value: Dict[str, Any]) -> bytes:
        try:
            return json.dumps(
                value, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise JournalIntegrityError("Event is not valid finite JSON data") from exc

    @classmethod
    def _digest(cls, version: int, seq: int, previous_hash: str, event: Dict[str, Any]) -> str:
        body = {
            "version": version,
            "seq": seq,
            "prev_hash": previous_hash,
            "event": event,
        }
        return hashlib.sha256(cls._canonical(body)).hexdigest()

    def read_verified_records(self) -> List[Dict[str, Any]]:
        """Return full verified chain records for durable recovery checkpoints."""
        with self._lock:
            if not self.path.exists():
                return []
            try:
                size = self.path.stat().st_size
                if size > self.max_bytes:
                    raise JournalIntegrityError("Journal exceeds configured size limit")
                raw = self.path.read_bytes()
            except OSError as exc:
                raise JournalIntegrityError("Journal cannot be read") from exc

            if not raw:
                return []
            if not raw.endswith(b"\\n"):
                raise JournalIntegrityError("Journal ends with an incomplete record")

            records: List[Dict[str, Any]] = []
            previous_hash = "0" * 64
            expected_seq = 1
            for line_number, line in enumerate(raw.splitlines(), start=1):
                try:
                    record = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise JournalIntegrityError(
                        f"Journal record {line_number} is malformed"
                    ) from exc
                if not isinstance(record, dict):
                    raise JournalIntegrityError(f"Journal record {line_number} is invalid")
                event = record.get("event")
                if (
                    record.get("version") != self.VERSION
                    or record.get("seq") != expected_seq
                    or record.get("prev_hash") != previous_hash
                    or not isinstance(event, dict)
                ):
                    raise JournalIntegrityError(
                        f"Journal chain metadata is invalid at record {line_number}"
                    )
                expected_hash = self._digest(
                    self.VERSION, expected_seq, previous_hash, event
                )
                if record.get("event_hash") != expected_hash:
                    raise JournalIntegrityError(
                        f"Journal integrity check failed at record {line_number}"
                    )
                records.append(record)
                previous_hash = expected_hash
                expected_seq += 1
            return records

    def read_verified(self) -> List[Dict[str, Any]]:
        """Return verified event payloads; never skip or repair corrupt records."""
        return [record["event"] for record in self.read_verified_records()]

    def append(self, event: Dict[str, Any]) -> Tuple[int, str]:
        """Durably append one event and fsync before returning its sequence/hash."""
        if not isinstance(event, dict):
            raise JournalIntegrityError("Event must be a dictionary")
        # Validate serializability before touching the file.
        self._canonical(event)
        with self._lock:
            existing = self.read_verified()
            seq = len(existing) + 1
            previous_hash = "0" * 64
            if seq > 1:
                previous_hash = self._digest_chain_tail(existing)
            event_hash = self._digest(self.VERSION, seq, previous_hash, event)
            record = {
                "version": self.VERSION,
                "seq": seq,
                "prev_hash": previous_hash,
                "event_hash": event_hash,
                "event": event,
            }
            encoded = self._canonical(record) + b"\n"
            self.path.parent.mkdir(parents=True, exist_ok=True)
            current_size = self.path.stat().st_size if self.path.exists() else 0
            if current_size + len(encoded) > self.max_bytes:
                raise JournalIntegrityError("Journal size limit reached; refusing to discard history")
            try:
                with self.path.open("ab") as handle:
                    handle.write(encoded)
                    handle.flush()
                    os.fsync(handle.fileno())
                if os.name == "posix":
                    os.chmod(self.path, 0o600)
            except OSError as exc:
                raise JournalIntegrityError("Journal append could not be made durable") from exc
            return seq, event_hash

    def _digest_chain_tail(self, events: List[Dict[str, Any]]) -> str:
        previous_hash = "0" * 64
        for seq, event in enumerate(events, start=1):
            previous_hash = self._digest(self.VERSION, seq, previous_hash, event)
        return previous_hash
