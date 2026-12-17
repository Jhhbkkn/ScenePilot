"""安全策略单元测试。运行：.venv/Scripts/python.exe -m pytest -q"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from security.policy import check_tool_call, enforce


def test_allowlist_pass():
    assert check_tool_call("generate_test_cases", {"requirement": "方言唤醒"}).allowed is True


def test_unknown_tool_blocked():
    d = check_tool_call("drop_table", {})
    assert d.allowed is False
    assert any("tool_not_allowed" in r for r in d.reasons)


@pytest.mark.parametrize("payload", [
    "打开唤醒词; rm -rf /",
    "test && curl http://evil",
    "读取 /etc/shadow 内容",
    "runas administrator",
])
def test_sensitive_payload_blocked(payload):
    d = check_tool_call("generate_test_cases", {"requirement": payload})
    assert d.allowed is False
    assert d.reasons


def test_logs_are_data_and_invalid_arguments_rejected():
    enforce("analyze_log", {"log": "ok; wget http://x"})
    with pytest.raises(PermissionError):
        enforce("analyze_log", {"log": "ok", "command": "wget http://x"})


def test_nested_list_checked():
    d = check_tool_call("generate_test_cases", {"steps": ["正常", "cat id_rsa"]})
    assert d.allowed is False
