"""MCP 工具函数单元测试。运行：.venv/Scripts/python.exe -m pytest -q"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mcp_server.server import analyze_log, generate_test_cases


def test_generate_count_and_schema():
    out = generate_test_cases("支持方言唤醒", count=4)
    assert out["generated_count"] == 4
    assert len(out["cases"]) == 4
    assert set(out["cases"][0]) >= {"id", "title", "steps", "expected", "priority"}


def test_generate_count_clamped():
    assert generate_test_cases("x", count=999)["generated_count"] == 20


def test_analyze_detects_findings():
    out = analyze_log("ERROR permission denied\ntimeout waiting\nfatal: aborted")
    cats = {f["category"] for f in out["findings"]}
    assert {"permission", "timeout", "crash"}.issubset(cats)
    assert out["total_lines"] == 3


def test_analyze_clean_log():
    out = analyze_log("[10:00:01] ok\n[10:00:02] done")
    assert out["findings"] == []
    assert "未命中" in out["summary"]


def test_analyze_one_category_per_line():
    out = analyze_log("fatal timeout permission denied")
    assert len([f for f in out["findings"] if f["line_no"] == 1]) == 1
