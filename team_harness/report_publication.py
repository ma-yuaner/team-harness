"""Production handoff and readback, using the registered project release adapter."""

import hashlib
import json
import os
from pathlib import Path
import subprocess

from .release_rehearsal import rehearse


def route(project):
    """Resolve an operator-owned, evidence-backed release route."""
    settings = project.get("publication")
    if not isinstance(settings, dict):
        return None
    if set(settings) != {"target", "procedure", "evidence", "adapter_env"}:
        raise ValueError("发布配置缺少真实调度和发布依据。")
    if not all(isinstance(value, str) and value.strip() for value in settings.values()):
        raise ValueError("发布配置不能为空。")
    value = os.getenv(settings["adapter_env"])
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError("发布适配器必须是已登记的本机可执行文件。")
    return settings, path, hashlib.sha256(path.read_bytes()).hexdigest()


def publication_candidate(project, rehearsal, rehearsal_revision):
    registered = route(project)
    if not registered or rehearsal.get("outcome") != "演练通过":
        return None
    settings, _, adapter_hash = registered
    result = {
        "target": settings["target"], "procedure": settings["procedure"], "evidence": settings["evidence"],
        "rehearsal_revision": rehearsal_revision, "baseline": rehearsal["baseline"],
        "patch_sha256": rehearsal["patch_sha256"], "result_sha256": rehearsal["result_sha256"],
        "adapter_sha256": adapter_hash,
    }
    result["id"] = hashlib.sha256(json.dumps(result, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return result


def call_adapter(path, action, payload):
    reply = subprocess.run([str(path), action], input=json.dumps(payload, ensure_ascii=False),
                           text=True, capture_output=True, timeout=45, check=True)
    value = json.loads(reply.stdout)
    if not isinstance(value, dict) or value.get("operation_id") != payload["operation_id"]:
        raise ValueError("发布回执与本次操作不匹配。")
    return value


def execute_publication(projects, task, preview, *, verify=False):
    project = next((item for item in projects if item["id"] == task["plan"]["project"]), None)
    approval = task["publication"]
    if not project:
        raise ValueError("找不到发布审批绑定的项目。")
    registered = route(project)
    current = publication_candidate(project, task["rehearsal"], approval["rehearsal_revision"])
    if not registered or current != approval:
        raise ValueError("发布路线、执行入口或待发布版本已变化。")
    _, adapter, _ = registered
    payload = {"operation_id": approval["id"], "target": approval["target"],
               "baseline": approval["baseline"], "result_sha256": approval["result_sha256"],
               "path": task["plan"]["scope"]}
    if verify:
        value = call_adapter(adapter, "verify", payload)
        status = value.get("status")
        if status == "verified" and (value.get("result_sha256") != approval["result_sha256"]
                                      or not value.get("report_reference") or value.get("platform_found") is not True):
            raise ValueError("核验缺少脚本摘要、正式报表位置或示例平台出现的证据。")
        if status not in ("verified", "pending", "unknown"):
            raise ValueError("无法识别上线核验结果。")
        return {**payload, "status": status,
                "report_reference": str(value.get("report_reference", ""))[:300] if status == "verified" else ""}
    old_approval = task["approved"]
    rebuilt = rehearse(projects, task["plan"], task["delivery"], old_approval, preview)
    if rebuilt["result_sha256"] != approval["result_sha256"]:
        raise ValueError("发布前校验发现待执行补丁与演练不一致。")
    value = call_adapter(adapter, "publish", {**payload, "patch": task["delivery"]["diff"]})
    if value.get("status") != "deployed" or value.get("result_sha256") != approval["result_sha256"]:
        raise ValueError("发布回执缺少匹配的运行脚本摘要，需要只读对账。")
    return {**payload, "status": "deployed", "receipt": str(value.get("receipt", ""))[:300]}
