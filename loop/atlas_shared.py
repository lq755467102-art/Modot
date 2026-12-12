"""The Modot view of the local Atlas shared project library."""

from collections import OrderedDict
from threading import Lock
import json
import os

from . import native_atlas_preview, project_workroom, projects, workbench as W

from atlas_core.shared_projects import SharedProjects


_overview_pages = OrderedDict()
_symbol_pages = OrderedDict()
_pages_lock = Lock()
_MAX_OVERVIEW_CACHE = 6
_MAX_SYMBOL_CACHE = 2


# project 是共享缓存里的条目，path 对应原检出。由用户确认打开时才进入 Modot 项目注册和会话资料绑定。
# sv 由工作间路由传入，复用现行会话创建和范围设置。
def _open(project, sv):
    if not project["available"]:
        raise W.Problem("resource_moved", "原检出目录已移动，当前只能预览保存的图谱。", 409)
    root = os.path.normcase(project["path"])
    owner = projects.open_folder(project["path"], True)
    threads = W.registry()["threads"].values()
    candidates = sorted(
        (row for row in threads if row.get("projectless") and row.get("projectId") == owner["id"]
         and not any(row.get(key) for key in ("archived", "readonlyEvidence", "subtaskOf", "scheduledRun", "deletionPending"))),
        key=lambda row: row.get("created", 0), reverse=True,
    )
    for row in candidates:
        context = project_workroom.context(row["id"])
        match = next((item for item in context["roots"] if os.path.normcase(item["path"]) == root), None)
        if match:
            return {"conversationId": row["id"], "resourceId": match["resourceId"],
                    "scopeRevision": context["scopeRevision"], "path": match["path"]}

    status, thread = W.conversation_route("POST", ["conversations", "threads"], {},
                                         {"projectId": owner["id"], "title": project["name"]}, sv)
    if status != 200:
        raise W.Problem("atlas_open_project", "无法为共享项目打开工作间。", status)
    context = project_workroom.context(thread["id"])
    match = next((item for item in context["roots"] if os.path.normcase(item["path"]) == root), None)
    if not match:
        resource = next(item for item in owner["resources"].values() if os.path.normcase(item["path"]) == root)
        projects.set_scope(thread["id"], {"projectId": owner["id"], "resourceIds": [resource["id"]]}, sv)
        context = project_workroom.context(thread["id"])
        match = next((item for item in context["roots"] if os.path.normcase(item["path"]) == root), None)
    if not match:
        raise W.Problem("resource_denied", "共享检出目录无法在 Modot 中打开。", 403)
    return {"conversationId": thread["id"], "resourceId": match["resourceId"],
            "scopeRevision": context["scopeRevision"], "path": match["path"]}


# 列表只读共享元数据。按 section 分开懒加载：读 overview 时直接走轻量快读侧文件、不触碰 20MB 级符号区，
# 只有真正钻取函数层时才读取并脱敏 symbols，兼顾打开速度和常驻内存上限。
def _preview(store, project, section):
    key = (store.cache_root, project["id"], project["revision"])
    cache = _overview_pages if section == "overview" else _symbol_pages
    limit = _MAX_OVERVIEW_CACHE if section == "overview" else _MAX_SYMBOL_CACHE
    with _pages_lock:
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
    if section == "overview":
        package = store.read_overview(project["id"])
        if not package or package["project"]["revision"] != project["revision"]:
            raise W.Problem("atlas_changed", "共享图谱已更新，请重新读取。", 409)
        graph = dict(package["graph"])
        graph.pop("symbols", None)
        impact = graph["overview"].get("impact", {})
        changed = impact.get("changedFileCount", 0)
        has_git = bool(graph.get("hasGit"))
        graph.update(
            revision=project["revision"], projectName=project["name"], activeScope="working",
            hasGit=has_git, canCompareMaster=False,
            timeline=dict(activeScope="working", hasGit=has_git, canCompareMaster=False,
                          workingChangedCount=changed, hasUnrecorded=bool(changed),
                          latestTurnId=None, batches=[]),
        )
        encoded = native_atlas_preview._redact_and_dump_json(graph)
    else:
        package = store.read(project["id"])
        if not package or package["project"]["revision"] != project["revision"]:
            raise W.Problem("atlas_changed", "共享图谱已更新，请重新读取。", 409)
        encoded = native_atlas_preview._redact_and_dump_json(package["graph"]["symbols"])
    with _pages_lock:
        cache[key] = encoded
        while len(cache) > limit:
            cache.popitem(last=False)
    return encoded


def route(method, parts, query, body, sv, *, page_chars):
    store = SharedProjects()
    if not parts and method == "GET":
        return 200, {"projects": store.list_projects(), "cachePath": str(store.cache_root)}
    if parts == ["prune"] and method == "POST":
        if body.get("confirm") is not True:
            raise W.Problem("confirmation", "请确认后再清理失效的共享图谱记录。")
        return 200, store.prune_unavailable()
    if not parts or len(parts) > 2:
        raise W.Problem("not_found", "没有这个共享图谱接口。", 404)
    project = store.metadata(parts[0])
    if not project:
        raise W.Problem("not_found", "共享项目图谱不存在。", 404)
    if parts[1:] == ["open"] and method == "POST":
        if body.get("confirm") is not True:
            raise W.Problem("confirmation", "请选择要打开的共享检出目录。")
        return 200, _open(project, sv)
    if len(parts) == 1 and method == "GET":
        args, offset = native_atlas_preview._page_arguments(query, {"section", "revision"})
        section = args["section"]
        if section not in {"overview", "symbols"}:
            raise W.Problem("atlas_arguments", "请选择图谱总览或符号。")
        if project["revision"] != args["revision"]:
            raise W.Problem("atlas_changed", "共享图谱已更新，请重新读取。", 409)
        return 200, native_atlas_preview._page(
            _preview(store, project, section), project["revision"], section, args, offset, page_chars,
        )
    raise W.Problem("not_found", "没有这个共享图谱接口。", 404)
