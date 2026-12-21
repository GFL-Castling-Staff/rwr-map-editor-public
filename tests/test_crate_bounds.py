import json

import pytest

from rwrmap.cli.main import main
from rwrmap.core.map_dir import MapDirectory
from rwrmap.core.rules import RULES_BY_ID, check_map


def make_map(tmp_path, x, y=200, *, marker='crate_test', label='', layer='layer1',
             transform='', desc='', size=1024):
    body = (f'<rect id="{marker}" inkscape:label="{label}" x="{x*2-2}" y="{y*2-2}" '
            f'width="4" height="4"><desc>{desc}</desc></rect>' if desc else
            f'<rect id="{marker}" inkscape:label="{label}" x="{x*2-2}" y="{y*2-2}" width="4" height="4"/>')
    xml = ('<svg xmlns="http://www.w3.org/2000/svg" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape">'
           f'<g inkscape:groupmode="layer" inkscape:label="{layer}"><g transform="{transform}">{body}</g></g></svg>')
    (tmp_path / 'objects.svg').write_text(xml, encoding='utf-8')
    if size is not None:
        (tmp_path / 'terrain.cfg').write_text(f'PageWorldX={size}\nPageWorldZ={size}\nMaxHeight=25\n')
    return MapDirectory.load(tmp_path, read_images=False)


def findings(m, **kwargs):
    return check_map(m, rules=[RULES_BY_ID['crate_out_of_world']], **kwargs).findings


@pytest.mark.parametrize('x,y,bad', [(200,200,False),(-2,200,True),(1026,200,True),
                                    (0,200,False),(1024,200,False),(200,1026,True)])
def test_箱子位置边界回归(tmp_path, x, y, bad):
    m = make_map(tmp_path, x, y)
    assert m.load_objects().objects == []  # 旧模型忽略的箱子也必须检查。
    before = m.objects_svg_path.read_bytes()
    fs = findings(m)
    assert bool(fs) == bad
    if bad:
        assert fs[0].element_id == 'crate_test' and fs[0].line and fs[0].fix
        assert fs[0].severity == 'error' and fs[0].layer_path == ('layer1',)
    assert m.objects_svg_path.read_bytes() == before


def test_label也识别且不靠crates图层猜类型(tmp_path):
    assert findings(make_map(tmp_path,-2,marker='plain',label='#crate'))
    assert not findings(make_map(tmp_path,-2,marker='plain',layer='layer1'))


@pytest.mark.parametrize('layer', ['materials','height','library'])
def test_非物件顶层不报(tmp_path,layer):
    assert not findings(make_map(tmp_path,-2,layer=layer))


@pytest.mark.parametrize('marker,desc', [('rockcrate',''),('grenadecrate',''),('buildingcrate',''),
                                       ('crate_test','material=BuildingDefault;'),('crate_test','type=vehicle;')])
def test_其他分派与歧义不猜(tmp_path,marker,desc):
    assert not findings(make_map(tmp_path,-2,marker=marker,desc=desc))


def test_父分组变换与未保存DOM增量(tmp_path):
    m = make_map(tmp_path,200,transform='translate(-404,0)')
    objects = m.load_objects()
    assert findings(m,objects=objects,scope_ids=['crate_test'])
    assert not findings(m,objects=objects,scope_ids=['other'])
    group = objects.document.root[0][0]
    group.set('transform','translate(0,0)')
    assert not findings(m,objects=objects,scope_ids=['crate_test'])


def test_没有世界尺寸不猜1024(tmp_path):
    assert not findings(make_map(tmp_path,-2,size=None))


def test_CLI真实入口输出错误位置(tmp_path,capsys):
    make_map(tmp_path,-2)
    assert main(['check',str(tmp_path),'--json']) == 1
    report = json.loads(capsys.readouterr().out)
    fs = [f for f in report['findings'] if f['rule']=='crate_out_of_world']
    assert len(fs)==1 and fs[0]['element_id']=='crate_test' and fs[0]['line']
