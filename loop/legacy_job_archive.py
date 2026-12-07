"""Read old task archives for the host and Workroom."""
import json
import re
from pathlib import Path

from . import runtime as RT


def _read_json(p, default=None):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def _read_text(p: Path, limit: int = 80000) -> str:
    try:
        s = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    # 截断必须说明：人看到"正文到一半没了"会以为模型没写完。
    if len(s) > limit:
        return s[:limit] + "\n\n…（正文过长，界面只显示前 %d 字符；全文在 %s）" % (limit, p)
    return s


def _checkout(metadata):
    return Path((metadata or {}).get("cwd") or "").resolve()


class LegacyJobArchive:
    def __init__(self, runs: Path, jobs: Path):
        self.runs = runs
        self.jobs = jobs

    def managed(self, directory, metadata=None):
        metadata = _read_json(directory / "job.json", {}) if metadata is None else metadata
        return bool((metadata or {}).get("managedConversation") or (directory / "delegation.json").exists())

    def index(self, *, workspace=None):
        # 索引提供缓存字段，磁盘上的任务记录覆盖它们。
        target = Path(workspace).resolve() if workspace is not None else None
        rows = {}
        idx = self.runs / "jobs-index.jsonl"
        if idx.exists():
            for line in idx.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(line)
                    if r.get("id"):
                        rows[r["id"]] = r
                except Exception:
                    pass
        cached_only = set(rows) if target is not None else None
        try:
            dirs = [d for d in self.jobs.iterdir() if d.is_dir()]
        except OSError:
            dirs = []
        for d in dirs:
            if cached_only is not None:
                cached_only.discard(d.name)
            meta = _read_json(d / "job.json", {}) or {}
            if self.managed(d, meta) or (target is not None and _checkout(meta) != target):
                rows.pop(d.name, None)
                continue
            summary = _read_json(d / "summary.json", {}) or {}
            task = ""
            try:
                task = (d / "task.md").read_text(encoding="utf-8").strip().splitlines()[0][:100]
            except OSError:
                pass
            r = dict(rows.get(d.name) or {})
            r.update({"id": d.name, "task": task or r.get("task") or d.name,
                      "crew": meta.get("crew") or summary.get("crew") or r.get("crew") or "",
                      "rounds": summary.get("n_rounds") or len(summary.get("rounds") or []),
                      "max_rounds": meta.get("max_rounds") or summary.get("max_rounds") or 0,
                      "phase": self._phase(d.name)})
            last = (summary.get("rounds") or [None])[-1]
            if isinstance(last, dict) and isinstance(last.get("contract"), dict):
                c = last["contract"]
                r["passed"] = c.get("passed") if c.get("passed") is not None else c.get("n_passed")
                r["total"] = c.get("total") if c.get("total") is not None else c.get("n_total")
            vd = _read_json(d / "verdict.json")
            if vd:
                r["verdict"] = vd.get("verdict") or ""
                r["reason"] = vd.get("reason") or ""
                r["verdict_at"] = vd.get("at") or ""
                r["stop"] = vd.get("stop") or ""
            else:
                r.pop("verdict", None)
            r["pending"] = not bool(r.get("verdict"))
            rows[d.name] = r
        if cached_only is not None:
            for ident in cached_only:
                directory = self.jobs / ident
                # 旧列表按磁盘元数据核对归属，缺记录时沿用进程目录的回退。
                meta = _read_json(directory / "job.json", {}) if directory.is_dir() else {}
                if _checkout(meta) != target:
                    rows.pop(ident, None)

        return {"jobs": sorted(rows.values(),
                               key=lambda r: r.get("verdict_at") or r.get("id") or "", reverse=True)}


    def _active_round(self, d: Path) -> int:
        """这个委托现在正在写哪一轮。0 = 没有在执行的轮次。

        ★ 不从 summary.json 猜：它只在**一轮结束后**重写，所以运行中的那一轮
          永远不在里面。这里看每轮自己的 session.json —— 它就是那一轮的实时状态。
        """
        best = 0
        for p in d.glob("r[0-9]*"):
            if not p.is_dir():
                continue
            try:
                n = int(re.sub(r"\D", "", p.name))
            except ValueError:
                continue
            s = _read_json(p / "session.json", {}) or {}
            if str(s.get("status") or "") == "running":
                best = max(best, n)
        return best


    def _watch(self, jid: str, limit: int = 5) -> list:
        """这个委托最近被观察哨记到的争用（只读 `runs/watch.jsonl` 的尾巴）。

        ★ 为什么读文件而不问哨兵：哨兵是旁路线程，重启就没了。
          而"谁和谁撞过"是**历史事实**，事实留在盘上比留在内存里可靠。
        """
        p = self.runs / "watch.jsonl"
        out = []
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()[-300:]
        except OSError:
            return out
        for ln in reversed(lines):
            try:
                r = json.loads(ln)
            except Exception:
                continue
            if jid in (r.get("jobs") or []):
                _jobs = r.get("jobs") or []
                out.append({"at": r.get("at"), "path": r.get("path"),
                            "jobs": _jobs,
                            # ★ 界面上"争用：自己 / 对方"读起来像在跟自己撞 ——
                            #   这里替它分好：`others` 才是人想看的那个名字。
                            "others": [x for x in _jobs if x != jid],
                            "delivered": r.get("delivered") or []})
            if len(out) >= limit:
                break
        return out


    # 把任务配置和已记录的轮次状态合为宿主概览。
    def overview(self, jid):
        d = self.jobs / jid
        if not d.is_dir():
            return {"error": "没有这个委托"}
        return {"id": jid,
                "job": _read_json(d / "job.json", {}),
                "summary": _read_json(d / "summary.json", {}),
                "phase": self._phase(jid),
                "active_round": self._active_round(d),
                "watch": self._watch(jid),
                "verdict": _read_json(d / "verdict.json")}


    def round_detail(self, jid, n):
        d = self.jobs / jid / ("r%d" % n)
        return {"memo": _read_json(d / "memo.json"),
                "tester": _read_json(d / "benni-record.json"),
                "changes": _read_json(d / "changes.json"),
                "summary": _read_json(d / "summary.json"),
                "session": _read_json(d / "session.json"),
                # ★ 正文和测试者全文（2026-11-01）：任务页以前只给「成功/失败 + 契约 n/m」，
                #   人看不到这一轮到底写了什么、测了什么。正文必须能从接口读到，
                #   前端才能把它按轮次放进主内容区，而不是让人去 runs/ 里翻文件。
                "out": _read_text(d / "out.md"),
                "tester_md": _read_text(d / "benni-model.md", 40000)}


    def round_events(self, jid, n, after=0, offset=0, limit=0, *, read_events):
        """一轮的实时事件（给「正文里逐轮展开」用，不是命令行的 stdout）。

        ★ 只做转述，不在这里解释：`line` 由 `fmt_event` 统一生成，
          前端用它做工具行；正文/思考仍读 `text` 原文。
        ★ `after` 是增量游标。一轮 events.jsonl 可以上千条，不能每秒整份重传。
        ★ `offset/limit` 是分页（2026-11-01 读协议）：`events` 就是 items，
          另给 `total` 和 `next_offset`（null = 没有了）。limit=0 保持旧行为：全给。
        """
        d = self.jobs / jid / ("r%d" % n)
        rows = read_events(d, max(0, int(after or 0)))
        # ★ 只给界面需要的字段：工具事件里带着完整 args/out，一轮能有几百 KB。
        #   正文流要的是「做了什么、成功没有」，不是把原始 JSON 再搬一遍。
        keep = ("seq", "t", "act", "kind", "role", "turn", "text", "tool",
                "summary", "ok", "reason", "status", "why", "note", "running",
                "changed", "added", "removed", "scanned", "count", "verdict")
        slim = []
        for r in rows:
            row = {k: r.get(k) for k in keep if k in r}
            if isinstance(row.get("text"), str):
                row["text"] = row["text"][:8000]
            slim.append(row)
        s = _read_json(d / "session.json", {}) or {}
        last = max([int(after or 0)] + [int(r.get("seq") or 0) for r in rows])
        total = len(slim)
        nxt = None
        if limit and int(limit) > 0:
            from loop.paged import page
            pg = page(slim, offset=offset, limit=limit, max_limit=200)
            slim = pg["items"]
            nxt = pg["next_offset"]
        return {"round": n, "events": slim, "after": last,
                "total": total, "offset": int(offset or 0), "next_offset": nxt,
                "status": s.get("status") or "", "turns": s.get("turns") or 0,
                "why": s.get("why") or ""}


    # 读回任务验收约定、锁定及判定结果，供旧管理面查看。
    def contract(self, jid):
        d = self.jobs / jid / "contract"

        def _mt(p):
            try:
                return p.stat().st_mtime
            except Exception:
                return 0
        # ★ 过期的检查比没有更坏（文档第 6 节）：契约 amend 之后，
        #   probe/crosscheck 说的是**旧题目**，要标"已过期"，别当有效。
        stale = _mt(d / "done.json") > max(_mt(d / "probe.json"),
                                           _mt(d / "crosscheck.json"))
        return {"done": _read_json(d / "done.json"),
                "lock": _read_json(d / "done.lock"),
                "probe": _read_json(d / "probe.json"),
                "crosscheck": _read_json(d / "crosscheck.json"),
                "stale": stale}


    def _phase(self, jid: str) -> str:
        d = self.jobs / jid
        recovered = RT.status(d)
        if recovered["active"]:
            return "recovering" if recovered["state"] == "unknown" else recovered.get("phase", "running")
        if recovered["state"] == "unknown":
            return "interrupted"
        if not (d / "contract" / "done.json").exists():
            return "draft_failed" if (d / "plan.log").exists() else "new"
        if not (d / "contract" / "done.lock").exists():
            return "awaiting_lock"
        if (d / "verdict.json").exists():
            return "judged"
        summary = _read_json(d / "summary.json", {}) or {}
        if summary.get("stop"):
            return "stopped"
        return "ready"
