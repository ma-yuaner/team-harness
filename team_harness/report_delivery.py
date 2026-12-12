"""Generate and verify an isolated OTA daily report patch from an accepted plan."""

from contextlib import closing
from datetime import date, datetime, timedelta
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from .report_investigation import git, lookup_one


PATH = "examples/report-investigation/daily_report.py"
BASELINE_SHA = "37a6bad2898de3464bbe2c18e5ae5c83a58965c69047d49d4f028bd5f5e725e6"
COLUMNS = (
    "search_request_count_all", "search_request_count", "search_request_success",
    "verify_request_count", "verify_request_success", "order_request_count", "order_request_success",
)
METRICS = ("OTA真实查询数", "查询总数", "查询成功数", "验价总数", "验价成功数", "生单总数", "生单成功数")
RATIOS = {
    "查询成功率": ("查询成功数", "查询总数"),
    "全量-查询成功率": ("查询成功数", "OTA真实查询数"),
    "验价成功率": ("验价成功数", "验价总数"),
    "生单成功率": ("生单成功数", "生单总数"),
    "查定比": ("查询总数", "生单总数"),
    "验定比": ("验价总数", "生单总数"),
}


def supported_plan(plan):
    return isinstance(plan, dict) and plan.get("scope") == PATH and isinstance(plan.get("platform"), dict)


def prepare_patch(source, code, name):
    if hashlib.sha256(source.encode()).hexdigest() != BASELINE_SHA:
        raise ValueError("报表脚本版本不在已验收范围，请重新核对计划并登记新基线。")
    if not re.fullmatch(r"[A-Z0-9_-]{1,64}", code) or not name or not re.fullmatch(r"[\w .·()-]{1,48}", name):
        raise ValueError("平台字典的名称或编码无法安全写入该脚本。")
    sql = re.search(r"\bota_code in \(([^)]*)\)", source)
    order = re.search(r"\bota_order = \[([^]]*)\]", source)
    codes = re.findall(r"'([^']+)'", sql[1])
    names = re.findall(r"'([^']+)'", order[1])
    if code in codes or name in names:
        raise ValueError("平台已经出现在筛选或排序中，请重新调查。")
    revised = source[:order.end(1)] + ", " + repr(name) + source[order.end(1):]
    revised = revised[:sql.end(1)] + ", " + repr(code) + revised[sql.end(1):]
    compile(revised, PATH, "exec")
    return revised, codes


def live_connection_file():
    path = os.getenv("HARNESS_REPORT_BID_FILE")
    return Path(path) if path else None


def live_available():
    path = live_connection_file()
    try:
        return bool(path and path.is_file() and stat.S_IMODE(path.stat().st_mode) == 0o600)
    except OSError:
        return False


def select_day(cursor, code):
    now = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    cursor.execute("""
        SELECT MAX(operator_date)
        FROM daily_platform_metrics
        WHERE data_source = 0 AND ota_code = %s AND operator_date >= %s AND operator_date < %s
    """, (code, (now - timedelta(days=30)).strftime("%Y%m%d"), now.strftime("%Y%m%d")))
    value = cursor.fetchone()[0]
    if value is None:
        raise ValueError("近 30 个完整业务日没有该平台的数据，请核对资料或配置预览日期。")
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.strptime(str(value), "%Y%m%d").date()


def load_daily(config, codes, day, code):
    import pymysql

    if not live_available():
        raise ValueError("请配置权限为 0600 的 demo_metrics 只读连接文件。")
    params = json.loads(config.read_text(encoding="utf-8"))
    allowed = {"host", "port", "user", "password", "database", "ssl_ca"}
    if set(params) - allowed or params.get("database") != "demo_metrics":
        raise ValueError("日报预览需要已获准的 demo_metrics 只读连接配置。")
    if params.get("ssl_ca"):
        params.update(ssl_verify_cert=True, ssl_verify_identity=True)
    columns = ", ".join(COLUMNS)
    placeholders = ", ".join(["%s"] * len(codes))
    try:
        with closing(pymysql.connect(**params, connect_timeout=5, read_timeout=12, write_timeout=5)) as conn:
            with conn.cursor() as cursor:
                cursor.execute("START TRANSACTION READ ONLY")
                day = day or select_day(cursor, code)
                cursor.execute(f"""
                    SELECT operator_date, ota_code, {columns}
                    FROM daily_platform_metrics
                    WHERE data_source = 0 AND operator_date >= %s AND operator_date < %s
                      AND ota_code IN ({placeholders}) LIMIT 10001
                """, (day.strftime("%Y%m%d"), (day + timedelta(days=1)).strftime("%Y%m%d"), *codes))
                rows = list(cursor.fetchall())
    except pymysql.MySQLError as error:
        raise ValueError("demo_metrics 真实数据查询未完成，请检查只读连接和预览日期。") from error
    if len(rows) > 10000:
        raise ValueError("指定日期的结果超过预览读取上限。")
    return day, rows


def preview_tables(original, changed, rows, mapping, codes, code, name):
    import numpy as np
    import pandas as pd

    def scope(source, selected):
        inputs = pd.DataFrame([row for row in rows if row[1] in selected],
                              columns=("日期", "ota_code", *COLUMNS))
        labels = pd.DataFrame(mapping, columns=("ota_code", "平台"))
        state = {"pd": pd, "np": np, "read_df": inputs, "read_ota": labels}
        start, end = source.index("merge_df ="), source.index("# ---------------------- 3.")
        exec(compile(source[start:end], PATH, "exec"), state)
        return state

    before, after = scope(original, codes), scope(changed, [*codes, code])
    old = before["final_df"].set_index("平台")
    new = after["final_df"].set_index("平台")
    if list(new.index).count(name) != 1:
        raise ValueError("预览日期没有唯一的新增平台行，请选择有数据的日期。")
    old_rows = old.drop(index="合计")
    new_rows = new.drop(index=["合计", name])
    pd.testing.assert_frame_equal(old_rows, new_rows)
    total = new.loc["合计"]
    expected = new.drop(index="合计")[list(METRICS)].sum()
    observed = total[list(METRICS)].astype(float)
    np.testing.assert_allclose(observed, expected.astype(float))
    actual_platform = [row[2:] for row in rows if row[1] == code]
    np.testing.assert_allclose(new.loc[name, list(METRICS)].astype(float),
                               pd.DataFrame(actual_platform).sum().to_numpy(dtype=float))
    for column, (num, denom) in RATIOS.items():
        expected_rate = total[num] / total[denom] if total[denom] else 0
        np.testing.assert_allclose(total[column], expected_rate)
    return after


def render_preview(source, state, directory, label, day):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager

    # The admitted baseline is byte-pinned. Execute only its formatting and drawing fragments.
    format_start = source.index("rate_config =")
    format_end = source.index("# %%", format_start)
    draw_start = source.index("save_prefix_path =")
    draw_end = source.index("# 发送企业微信", draw_start)
    draw = source[draw_start:draw_end]
    local_font = Path("/System/Library/Fonts/Hiragino Sans GB.ttc")
    if local_font.exists():
        font_manager.fontManager.addfont(str(local_font))
        draw = draw.replace("Microsoft YaHei", font_manager.FontProperties(fname=local_font).get_name())
    state.update(plt=plt, REPO_ROOT=directory, report_tag=label, display_date=day.strftime("%Y%m%d"))
    exec(compile(source[format_start:format_end], PATH, "exec"), state)
    exec(compile(draw, PATH, "exec"), state)
    return state["save_path"].read_bytes()


def report_diff(original, revised):
    return "".join(difflib.unified_diff(original.splitlines(keepends=True), revised.splitlines(keepends=True),
                                       fromfile="a/" + PATH, tofile="b/" + PATH, n=1))


def deliver_report(projects, plan, mode):
    if plan["scope"] != PATH:
        raise ValueError("当前开发适配器仅覆盖已登记的 OTA 日报。")
    project = next((item for item in projects if item["id"] == plan["project"]), None)
    platform = plan.get("platform")
    baseline = plan.get("baseline", "")
    if not project or not platform or not re.fullmatch(r"[0-9a-f]{40}", baseline):
        raise ValueError("调查计划缺少有效的提交或平台字典证据。")
    code, name = platform["code"], platform["name"]
    original = git(os.environ[project["repository_env"]], "show", f"{baseline}:{PATH}")
    revised, codes = prepare_patch(original, code, name)
    configured_day = os.getenv("HARNESS_REPORT_PREVIEW_DATE")
    day = date.fromisoformat(configured_day) if configured_day else None
    if mode == "fixture":
        day = day or date(2026, 12, 7)
        rows = [(day, codes[0], 100, 80, 60, 20, 10, 8, 4),
                (day, code, 40, 20, 10, 8, 6, 4, 3)]
        mapping = [(codes[0], "携程"), (code, name)]
        label = "日报 · 合成测试"
    else:
        actual_code, actual_name = lookup_one(project["lookup"], name)
        if (actual_code, actual_name) != (code, name):
            raise ValueError("平台字典与已接受的计划不一致，请重新调查。")
        day, rows = load_daily(live_connection_file(), [*codes, code], day, code)
        mapping = lookup_daily_labels(project["lookup"], [*codes, code])
        label = "日报 · 只读预览"
    with TemporaryDirectory(prefix="harness-report-development-") as folder:
        directory = Path(folder)
        patch_file = directory / Path(PATH).name
        patch_file.write_text(revised, encoding="utf-8")
        state = preview_tables(original, patch_file.read_text(encoding="utf-8"), rows, mapping, codes, code, name)
        png = render_preview(revised, state, directory, label, day)
    diff = report_diff(original, revised)
    return {
        "scope": PATH, "baseline": baseline, "data_mode": mode, "preview_date": str(day),
        "diff": diff, "checks": ["新增平台恰好一行，明细与预览源数据一致",
                                 "原平台数据与改动前一致", "合计计数和比率按原口径重算",
                                 "生成预览图并计算摘要"],
        "preview_sha256": hashlib.sha256(png).hexdigest(),
    }, png


def lookup_daily_labels(settings, codes):
    import pymysql

    config = json.loads(Path(os.environ[settings["connection_file_env"]]).read_text())
    if config.get("database") != "demo_catalog" or settings["table"] != "platform_dictionary":
        raise ValueError("该日报仅允许从登记的平台字典读取名称。")
    if config.get("ssl_ca"):
        config.update(ssl_verify_cert=True, ssl_verify_identity=True)
    slots = ", ".join(["%s"] * len(codes))
    try:
        with closing(pymysql.connect(**config, connect_timeout=5, read_timeout=8, write_timeout=5)) as conn:
            with conn.cursor() as cursor:
                cursor.execute("START TRANSACTION READ ONLY")
                cursor.execute(f"SELECT ota_code, ota_cname FROM platform_dictionary WHERE ota_code IN ({slots}) LIMIT 100",
                               tuple(codes))
                rows = list(cursor.fetchall())
    except pymysql.MySQLError as error:
        raise ValueError("无法读取预览需要的平台字典。") from error
    if len({row[0] for row in rows}) != len(rows):
        raise ValueError("平台字典出现重复编码，预览已暂停。")
    return rows
