"""Read-only investigation of a request to add a platform to a configured report."""

import base64
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import unicodedata

from .data_sources import sql_identifier
from .demand_images import image_metadata


class Clarification(Exception):
    """An investigation cannot safely select one target."""


def compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def read_config(path):
    projects = json.loads(Path(path).read_text(encoding="utf-8"))["projects"]
    if not projects or len({item["id"] for item in projects}) != len(projects):
        raise ValueError("需要唯一的项目登记。")
    return projects


def load_knowledge(project):
    root = Path(os.environ[project["knowledge_root_env"]]).resolve(strict=True)
    if project["skill"] not in project["knowledge"]:
        raise ValueError("技能必须登记在项目知识入口中。")
    documents = []
    for name in project["knowledge"]:
        path = (root / name).resolve(strict=True)
        if not path.is_relative_to(root) or path.suffix.lower() != ".md" or path.stat().st_size > 32768:
            raise ValueError("知识入口必须是登记目录内的 Markdown。")
        content = path.read_bytes()
        documents.append({"path": path.relative_to(root).as_posix(),
                          "sha256": hashlib.sha256(content).hexdigest(),
                          "lines": content.decode("utf-8").splitlines()})
    return documents


def recognize(images):
    executable = os.environ["HARNESS_REPORT_OCR"]
    with TemporaryDirectory(prefix="harness-report-ocr-") as directory:
        output = []
        for index, image in enumerate(images):
            suffix = ".png" if image["media_type"] == "image/png" else ".jpg"
            path = Path(directory) / (str(index) + suffix)
            path.write_bytes(base64.b64decode(image["body"]))
            result = subprocess.run([executable, str(path)], capture_output=True, text=True,
                                    check=True, timeout=35)
            output.append(result.stdout[:32000])
        return "\n".join(output)


def git(repo, *args, accepted=(0,)):
    result = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=12)
    if result.returncode not in accepted:
        raise RuntimeError("登记的 Git 仓库或提交无法读取。")
    return result.stdout


def locate(projects, text):
    candidates = []
    for project in projects:
        # Pathspecs and anchors come from operator-owned configuration only.
        anchor = project["report_anchor"]
        tail = project["report_title_tail"]
        titles = [compact(line).split("(")[0] for line in text.splitlines() if tail in compact(line)]
        titles = [title for title in titles if title.endswith(tail)]
        if not titles and compact(anchor) not in compact(text):
            continue
        repo = os.environ[project["repository_env"]]
        commit = git(repo, "rev-parse", "HEAD").strip()
        paths = git(repo, "grep", "-l", "-F", "-e", anchor, commit, "--",
                    *project["search_paths"], accepted=(0, 1)).splitlines()
        if len(paths) > 30:
            raise Clarification("截图匹配的报表过多，请补充报表全名。")
        for item in paths:
            _, _, path = item.partition(":")
            if not path.endswith(".py"):
                continue
            source = git(repo, "show", f"{commit}:{path}")
            normalized = compact(source)
            matched = next((title for title in titles
                            if title.removesuffix(tail) in normalized and tail[-2:] in normalized), None)
            if titles and not matched:
                continue
            candidates.append((project, path, commit, source, matched or anchor))
    if len(candidates) != 1:
        raise Clarification("报表脚本未能唯一定位，请补充截图上的完整报表标题或项目名称。")
    return candidates[0]


def lookup_one(settings, name):
    import pymysql

    file = Path(os.environ[settings["connection_file_env"]])
    if file.stat().st_mode & 0o077:
        raise ValueError("连接文件只能由当前用户读取。")
    raw = json.loads(file.read_text(encoding="utf-8"))
    allowed = {"host", "port", "user", "password", "database", "ssl_ca"}
    if set(raw) - allowed or raw.get("database") != settings["database"]:
        raise ValueError("连接文件与项目的字典库不一致。")
    tls = {"ssl_verify_cert": True, "ssl_verify_identity": True} if raw.get("ssl_ca") else {}
    tbl, label, code = [sql_identifier(settings[key], "`") for key in ("table", "name_column", "code_column")]
    try:
        with closing(pymysql.connect(**raw, **tls, connect_timeout=5, read_timeout=5, write_timeout=5)) as conn:
            with conn.cursor() as cursor:
                cursor.execute("START TRANSACTION READ ONLY")
                cursor.execute(f"SELECT {code}, {label} FROM {tbl} WHERE {label} = %s LIMIT 2", (name,))
                rows = cursor.fetchall()
    except pymysql.MySQLError as error:
        raise RuntimeError("无法完成平台字典只读查询，请检查连接与读取权限。") from error
    if len(rows) != 1 or not isinstance(rows[0][0], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", rows[0][0]):
        raise Clarification(f"平台「{name}」没有唯一可用的编码，请提供字典中的准确名称或确认编码。")
    return rows[0]


def platform_name(text):
    patterns = (
        r"(?:把|将)\s*([^，。！？,\n]{1,48}?)\s*(?:[，,]\s*)?(?:也\s*)?(?:加进去|加到|加进|加入|加上|纳入)",
        r"(?:新增|添加|加入|加上|纳入)\s*([^，。！？,\n]{1,48})",
        r"平台(?:全称|名称)\s*[：:]\s*([^，。！？,\n]{1,48})",
    )
    for pattern in patterns:
        hits = re.findall(pattern, text)
        if hits:
            name = hits[0].strip("「」“”\"' ")
            if name and not re.search(r"、|以及|和.+一起", name):
                return name
            break
    raise Clarification("请补充要加入报表的平台完整中文名。")


def investigate(projects, task, *, ocr=recognize, lookup=lookup_one):
    images = task["images"]
    if not images:
        raise Clarification("请从需求系统补交原始报表截图。")
    answers = [item["answer"] for item in task["clarifications"]]
    request = "\n".join([*reversed(answers), task["request_text"]])
    picture = ocr(images)
    project, path, commit, source, match = locate(projects, picture + "\n" + request)
    docs = load_knowledge(project)
    skill = next(item for item in docs if item["path"] == project["skill"])
    acceptance = [line.partition("：")[2].strip() for line in skill["lines"] if line.startswith("- 验收：")]
    project_rules = [line[2:] for item in docs if item is not skill for line in item["lines"]
                     if line.startswith(("- 验证原则：", "- 发布规则："))]
    if not acceptance:
        raise ValueError("报表技能缺少验收规则。")
    settings = project["lookup"]
    allowlist = re.search(r"\b" + re.escape(settings["code_column"]) + r"\s+in\s*\(([^)]*)\)",
                          source, re.IGNORECASE)
    sorting = None
    category = re.search(r"pd\.Categorical\([^\n]+categories\s*=\s*(\w+)", source)
    if category:
        sorting = re.search(r"\b" + re.escape(category[1]) + r"\s*=\s*\[([^\]]*)\]", source)
    if not allowlist or not re.search(r"\bfrom\s+" + re.escape(settings["table"]) + r"\b", source, re.I):
        raise Clarification("脚本未确认采用登记的编码筛选与字典映射，请补充本报表的取数规则。")
    name = platform_name(request)
    code, display = lookup(settings, name)
    changes = []
    if code not in re.findall(r"['\"]([^'\"]+)['\"]", allowlist[1]):
        changes.append(f"把 {code} 加入 SQL 的 {settings['code_column']} 筛选名单。")
    sorting_done = sorting and display in re.findall(r"['\"]([^'\"]+)['\"]", sorting[1])
    if "pd.Categorical(" in source and not sorting:
        raise Clarification("脚本采用动态分类排序，请补充平台排序的维护位置。")
    if sorting and not sorting_done:
        changes.append(f"把「{display}」加入 {category[1]} 排序名单，避免分类转换时平台名变空。")
    return {
        "project": project["id"], "scope": path, "baseline": commit, "match": match,
        "knowledge": [{key: item[key] for key in ("path", "sha256")} for item in docs],
        "skill": project["skill"], "images": image_metadata(images),
        "platform": {"name": display, "code": code,
                     "source": settings["database"] + "." + settings["table"]},
        "changes": changes, "criteria": acceptance, "project_rules": project_rules,
        "review": "待核实实际开发分支、发布方式及真实测试日期。调查阶段仅执行只读工具。",
    }
