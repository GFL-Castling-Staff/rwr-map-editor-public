import json
from pathlib import Path

import pytest

from rwrmap.cli.main import main
from rwrmap.core.map_config import load_map_config
from rwrmap.core.map_dir import MapDirectory


@pytest.mark.parametrize('content,code,line', [
    (b'', 'map_config_xml_invalid', 1),
    (b'<map_config>\n<faction file="green.xml"', 'map_config_xml_invalid', 2),
    (b'<wrong/>', 'map_config_root_missing', 1),
    (b'<wrapper>\n<map_config/>\n</wrapper>', 'map_config_root_missing', 1),
    (b'<map_config>\n</wrong>', 'map_config_xml_invalid', 2),
    (b'<x:map_config xmlns:x="urn:test"/>', 'map_config_root_missing', 1),
])
def test_坏配置从加载到CLI均可诊断(tmp_path, capsys, content, code, line):
    path = tmp_path / 'map_config.xml'
    path.write_bytes(content)
    cfg = load_map_config(path)
    assert cfg.exists and cfg.error_code == code and cfg.error_line == line
    issues = [i for i in MapDirectory.load(tmp_path).scan() if i.code == code]
    assert len(issues) == 1 and issues[0].path == path and issues[0].line == line
    assert main(['check', str(tmp_path), '--json']) == 1
    report = json.loads(capsys.readouterr().out)
    findings = [f for f in report['findings'] if f['rule'] == code]
    assert len(findings) == 1
    assert findings[0]['line'] == line and findings[0]['fix']
    assert Path(findings[0]['file']) == path
    assert path.read_bytes() == content  # 检查不修写源文件。


def test_合法配置保留未知标签和注释(tmp_path):
    path = tmp_path / 'map_config.xml'
    raw = b'<?xml version="1.0"?><!-- ok --><map_config><custom value="1"/></map_config>'
    path.write_bytes(raw)
    cfg = load_map_config(path)
    assert cfg.error_code is None and cfg.entries == {'custom': [{'value': '1'}]}
    assert path.read_bytes() == raw


def test_缺文件仍由原有规则处理(tmp_path):
    cfg = load_map_config(tmp_path / 'map_config.xml')
    assert not cfg.exists and cfg.error_code is None
    issues = MapDirectory.load(tmp_path).scan()
    assert not any(i.code.startswith('map_config_') for i in issues)


def test_读取失败变成可理解的诊断(tmp_path, monkeypatch):
    from rwrmap.core import map_config
    path = tmp_path / 'map_config.xml'
    path.write_text('<map_config/>')
    def denied(*args, **kwargs):
        raise PermissionError('测试：拒绝访问')
    monkeypatch.setattr(map_config.etree, 'parse', denied)
    cfg = load_map_config(path)
    assert cfg.error_code == 'map_config_unreadable'
    assert '拒绝访问' in cfg.error_message
