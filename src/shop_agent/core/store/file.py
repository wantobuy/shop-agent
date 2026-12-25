"""文件会话存储：每个会话一个 jsonl，适合本地开发与单机部署。"""
from __future__ import annotations

import json
from pathlib import Path

from .base import Message, SessionMeta, assert_owner


class FileStore:
    def __init__(self, root: str | Path, owner_check: bool = True) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.owner_check = owner_check

    def _path(self, session_id: str) -> Path:
        return self.root / f"{session_id}.jsonl"

    def _meta_path(self, session_id: str) -> Path:
        return self.root / f"{session_id}.meta.json"

    def _state_path(self, session_id: str) -> Path:
        return self.root / f"{session_id}.state.json"

    def _read_meta(self, session_id: str) -> dict:
        meta_file = self._meta_path(session_id)
        if not meta_file.exists():
            return {}
        try:
            return json.loads(meta_file.read_text(encoding="utf-8")) or {}
        except json.JSONDecodeError:
            return {}

    async def load(self, session_id: str, owner: str | None = None) -> list[Message]:
        path = self._path(session_id)
        assert_owner(
            session_id, self._read_meta(session_id).get("owner"), owner, self.owner_check
        )
        if not path.exists():
            return []
        out: list[Message] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(Message.from_dict(json.loads(line)))
            except json.JSONDecodeError:
                continue
        return out

    async def append(
        self,
        session_id: str,
        messages: list[Message],
        tenant: str | None = None,
        owner: str | None = None,
    ) -> None:
        meta = self._read_meta(session_id)
        assert_owner(session_id, meta.get("owner"), owner, self.owner_check)
        path = self._path(session_id)
        with path.open("a", encoding="utf-8") as f:
            for msg in messages:
                f.write(json.dumps(msg.to_dict(), ensure_ascii=False) + "\n")
        if tenant:
            meta["tenant"] = tenant
        if owner and not meta.get("owner"):
            meta["owner"] = owner
        if meta:
            self._meta_path(session_id).write_text(
                json.dumps(meta, ensure_ascii=False), encoding="utf-8"
            )

    async def list_sessions(
        self,
        tenant: str | None = None,
        owner: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[SessionMeta]:
        metas: list[SessionMeta] = []
        # 只看消息文件会漏掉「只写 state 不写消息」的会话（客服 / 免模型结算）
        stems: dict[str, float] = {}
        for pattern, suffix in (("*.jsonl", ".jsonl"), ("*.meta.json", ".meta.json"), ("*.state.json", ".state.json")):
            for path in self.root.glob(pattern):
                stem = path.name[: -len(suffix)]
                stems[stem] = max(stems.get(stem, 0.0), path.stat().st_mtime)
        for stem, updated_at in stems.items():
            meta = self._read_meta(stem)
            if tenant is not None and meta.get("tenant") != tenant:
                continue
            if owner is not None and meta.get("owner") != owner:
                continue
            title = meta.get("title") or self._first_line_title(self._path(stem))
            metas.append(SessionMeta(
                session_id=stem,
                title=title,
                tenant=meta.get("tenant"),
                owner=meta.get("owner"),
                updated_at=updated_at,
                session_type=meta.get("session_type") or "",
            ))
        metas.sort(key=lambda m: m.updated_at, reverse=True)
        return metas[max(0, offset): max(0, offset) + max(0, limit)]

    @staticmethod
    def _first_line_title(path: Path) -> str:
        if not path.exists():  # 只有 meta/state、没有消息文件的会话
            return ""
        try:
            first_line = path.read_text(encoding="utf-8").splitlines()[:1]
            if first_line:
                return (json.loads(first_line[0]).get("content") or "")[:30]
        except (json.JSONDecodeError, IndexError):
            pass
        return ""

    async def delete(self, session_id: str, owner: str | None = None) -> None:
        assert_owner(
            session_id, self._read_meta(session_id).get("owner"), owner, self.owner_check
        )
        self._path(session_id).unlink(missing_ok=True)
        self._meta_path(session_id).unlink(missing_ok=True)
        self._state_path(session_id).unlink(missing_ok=True)

    async def rename(self, session_id: str, title: str, owner: str | None = None) -> bool:
        if not self._path(session_id).exists():
            return False
        meta = self._read_meta(session_id)
        assert_owner(session_id, meta.get("owner"), owner, self.owner_check)
        meta["title"] = title
        self._meta_path(session_id).write_text(
            json.dumps(meta, ensure_ascii=False), encoding="utf-8"
        )
        return True

    # ---------- 执行态快照 ----------
    async def load_state(self, session_id: str) -> dict:
        path = self._state_path(session_id)
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8")) or {}
        except json.JSONDecodeError:
            return {}

    async def save_state(
        self,
        session_id: str,
        state: dict,
        tenant: str | None = None,
        owner: str | None = None,
    ) -> None:
        meta = self._read_meta(session_id)
        if tenant:
            meta["tenant"] = tenant
        if owner and not meta.get("owner"):
            meta["owner"] = owner
        # 与 SqlStore / MemoryStore 对齐：会话类型来自 state 快照
        if state.get("session_type"):
            meta["session_type"] = str(state["session_type"])
        self._state_path(session_id).write_text(
            json.dumps(state or {}, ensure_ascii=False), encoding="utf-8"
        )
        if meta:
            self._meta_path(session_id).write_text(
                json.dumps(meta, ensure_ascii=False), encoding="utf-8"
            )

    async def prune_tool_traces(self, session_id: str, keep_turns: int = 4) -> int:
        """与 SqlStore 相同语义：只保留最近 keep_turns 轮的工具痕迹。"""
        path = self._path(session_id)
        if not path.exists():
            return 0
        rows = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        parsed: list[dict] = []
        for line in rows:
            try:
                parsed.append(json.loads(line))
            except json.JSONDecodeError:
                parsed.append({})
        users = [i for i, msg in enumerate(parsed) if msg.get("role") == "user"]
        if len(users) <= keep_turns:
            return 0
        cut = users[-keep_turns]
        kept: list[str] = []
        removed = 0
        for idx, (raw, msg) in enumerate(zip(rows, parsed)):
            is_trace = msg.get("role") == "tool" or (
                msg.get("role") == "assistant" and msg.get("tool_calls")
            )
            if is_trace and idx < cut:
                removed += 1
                continue
            kept.append(raw)
        if removed:
            tmp = path.with_suffix(".jsonl.tmp")
            tmp.write_text("\n".join(kept) + "\n", encoding="utf-8")
            tmp.replace(path)  # 原子替换，避免写一半进程退出留下残文件
        return removed
