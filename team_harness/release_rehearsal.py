"""Version-bound offline release rehearsal for the approved OTA report patch."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from .report_delivery import PATH, prepare_patch, report_diff
from .report_investigation import git


def candidate(delivery, revision):
    baseline = delivery.get("baseline", "")
    digest = delivery.get("preview_sha256", "")
    diff = delivery.get("diff", "")
    if (delivery.get("data_mode") != "live" or delivery.get("scope") != PATH
            or not re.fullmatch(r"[a-f0-9]{40}", baseline)
            or not re.fullmatch(r"[a-f0-9]{64}", digest) or not diff):
        return None
    fields = {
        "delivery_revision": revision, "baseline": baseline, "preview_sha256": digest,
        "patch_sha256": hashlib.sha256(diff.encode()).hexdigest(),
        "target": "本地隔离演练", "scope": PATH,
    }
    fields["id"] = hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return fields


def rehearse(projects, plan, delivery, approved, preview):
    expected = candidate(delivery, approved["delivery_revision"])
    if expected != approved or hashlib.sha256(preview).hexdigest() != approved["preview_sha256"]:
        raise ValueError("已批准的补丁或真实预览发生变化，请重新验收。")
    project = next((item for item in projects if item["id"] == plan.get("project")), None)
    if not project or not plan.get("platform"):
        raise ValueError("找不到已批准计划对应的仓库和平台。")
    repository = os.environ[project["repository_env"]]
    source = git(repository, "show", f"{approved['baseline']}:{PATH}")
    current = git(repository, "rev-parse", "HEAD").strip()
    if git(repository, "show", f"{current}:{PATH}") != source:
        raise ValueError("登记仓库里的报表脚本已变化，请重新调查和验收。")
    revised, _ = prepare_patch(source, plan["platform"]["code"], plan["platform"]["name"])
    if report_diff(source, revised) != delivery["diff"]:
        raise ValueError("补丁超出已经验收的文件和改动范围。")
    with TemporaryDirectory(prefix="harness-release-rehearsal-") as folder:
        root = Path(folder)
        output = root / PATH
        output.parent.mkdir(parents=True)
        output.write_text(source, encoding="utf-8")
        patch = root / "approved.patch"
        patch.write_text(delivery["diff"], encoding="utf-8")
        for args in (("--check",), ()):
            result = subprocess.run(["git", "apply", *args, str(patch)], cwd=root,
                                    env={**os.environ, "GIT_CEILING_DIRECTORIES": str(root.parent)},
                                    capture_output=True, timeout=10)
            if result.returncode:
                raise ValueError("已批准的补丁无法在隔离目录应用。")
        if output.read_text(encoding="utf-8") != revised:
            raise ValueError("补丁结果超出已验收的报表改动。")
        compile(revised, PATH, "exec")
    return {
        **approved, "outcome": "演练通过", "result_sha256": hashlib.sha256(revised.encode()).hexdigest(),
        "checks": ["真实预览哈希匹配", "已审批补丁在隔离目录应用成功", "脚本语法通过"],
        "production_status": "正式发布入口待核实",
    }
