"""Explicit, process-local company profiles for the workbench and meeting CLI."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import sys

from .evidence import retrieve
from .store import Store


FOLDERS = ("knowledge", "data-sources", "cases", "memory", "decisions", "permissions", "runtime")


def location(root, name):
    if not re.fullmatch("[a-z][a-z0-9_-]{0,47}", name):
        raise ValueError("公司编号须以小写字母开头，仅含小写字母、数字、下划线和短横线。")
    base = root.expanduser().resolve() / name
    if base.is_symlink():
        raise ValueError("工作空间不能是符号链接。")
    return base


def inside(folder, filename):
    path = folder / filename
    if Path(filename).is_absolute() or ".." in Path(filename).parts or not path.resolve().is_relative_to(folder):
        raise ValueError("路径超出当前公司的登记目录。")
    return path


def initialize(base):
    base.mkdir(mode=0o700, parents=True, exist_ok=False)
    for folder in FOLDERS:
        (base / folder).mkdir(mode=0o700)
    token = base / "permissions/token"
    token.write_text(secrets.token_hex(32), encoding="ascii")
    token.chmod(0o600)
    settings = {"company": base.name, "documents": ["INDEX.md"], "model_share": False,
                "model": "gpt-6.2-astra", "sources": {}}
    (base / "permissions/profile.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")
    (base / "knowledge/INDEX.md").write_text("# 公司知识索引\n", encoding="utf-8")
    Store(base / "runtime/tasks.sqlite3")


def profile(base):
    for name in FOLDERS:
        if not inside(base, name).is_dir() or (base / name).is_symlink():
            raise ValueError("工作空间目录缺失或已被替换。")
    config = json.loads(inside(base, "permissions/profile.json").read_text(encoding="utf-8"))
    if config["company"] != base.name or type(config["model_share"]) is not bool:
        raise ValueError("公司标识或授权配置错误。")
    docs = config["documents"]
    if not isinstance(docs, list) or not docs or not all(isinstance(name, str) for name in docs):
        raise ValueError("请登记 Markdown 文档。")
    for name in docs:
        path = inside(base / "knowledge", name)
        if path.suffix != ".md" or not path.is_file() or path.stat().st_size > 32768:
            raise ValueError("知识文件缺失、格式无效或超过 32 KiB。")
    for directory in ("runtime", "decisions"):
        if any(path.is_symlink() for path in (base / directory).iterdir()):
            raise ValueError("运行和规则目录禁止符号链接。")
    return config


def configure(base, config):
    # Only host runtime settings survive. Credentials and project paths are per profile.
    keep = {"HOME", "PATH", "TMPDIR", "USER", "LOGNAME", "LANG", "CODEX_HOME",
            "CODEX_CA_CERTIFICATE", "SSL_CERT_FILE", "SYSTEMROOT"}
    env = {key: val for key, val in os.environ.items() if key in keep}
    env["HARNESS_TOKEN"] = inside(base, "permissions/token").read_text().strip()
    env["COMPANY_DOCS"] = str(base / "knowledge")
    env["HARNESS_CHAT_PROJECT"] = base.name
    env["HARNESS_DEVELOPMENT_CODEX_MODEL"] = config["model"]
    if config["model_share"]:
        env["HARNESS_REPORT_MODEL_SHARE"] = "1"
    project = {"id": base.name, "knowledge_root_env": "COMPANY_DOCS", "skill": config["documents"][0],
               "knowledge": config["documents"], "chat_knowledge": config["model_share"]}
    projects = inside(base, "runtime/projects.json")
    projects.write_text(json.dumps({"projects": [project]}), encoding="utf-8")
    env["HARNESS_REPORT_PROJECTS"] = str(projects)
    for key, filename in config["sources"].items():
        if key != "HARNESS_DATA_CATALOG" and not re.fullmatch("COMPANY_DB_[A-Z0-9_]+", key):
            raise ValueError("数据源变量未获准。")
        path = inside(base / "data-sources", filename)
        if not path.is_file():
            raise ValueError("登记的数据源文件不存在。")
        env[key] = str(path)
    os.environ.clear()
    os.environ.update(env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.home() / ".team-harness/workspaces")
    parser.add_argument("company")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("init")
    commands.add_parser("status")
    commands.add_parser("search").add_argument("question")
    commands.add_parser("serve").add_argument("--port", type=int, default=8080)
    commands.add_parser("meeting").add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    base = location(args.root, args.company)
    if args.action == "init":
        initialize(base)
    config = profile(base)
    if args.action in ("init", "status"):
        print(json.dumps({"workspace": str(base), "company": base.name, "documents": config["documents"],
                          "model_share": config["model_share"], "sources": list(config["sources"])},
                         ensure_ascii=False, indent=2))
    elif args.action == "search":
        docs = [(name, inside(base / "knowledge", name).read_text(encoding="utf-8"))
                for name in config["documents"]]
        print(json.dumps(retrieve(args.question, docs), ensure_ascii=False, indent=2))
    else:
        configure(base, config)
        if args.action == "serve":
            from . import __main__ as server
            sys.argv = ["team_harness", "--database", str(inside(base, "runtime/tasks.sqlite3")),
                        "--port", str(args.port)]
            server.main()
        else:
            from . import meeting_brief
            sys.argv = ["meeting_brief", *args.args]
            meeting_brief.main(company=base, share=config["model_share"], model=config["model"])


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, TypeError) as error:
        sys.exit(str(error))
