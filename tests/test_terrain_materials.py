from rwrmap.core.terrain_materials import (
    COMBINED_ALPHA_CHANNELS,
    TerrainLayer,
    alpha_layers,
    terrain_layers,
    unused_alpha_files,
)


def test_材质名与alpha材质名():
    layer = TerrainLayer(1, "grass.png", "terrain5_alpha_grass.png")
    assert layer.material == "grass"
    assert layer.alpha_material == "grass"
    assert TerrainLayer(0, "dirt.png").alpha_material is None


def test_基底层不占combined_alpha的通道():
    layers = [
        TerrainLayer(0, "dirt.png"),
        TerrainLayer(1, "grass.png", "terrain5_alpha_grass.png"),
    ]
    assert len(alpha_layers(layers)) == 1
    assert COMBINED_ALPHA_CHANNELS == 4


def test_未引用的alpha文件():
    """map11 磁盘上有 6 个 alpha，但只声明了 4 层——asphalt/sand 是死文件。"""
    layers = [
        TerrainLayer(0, "dirt.png"),
        TerrainLayer(1, "grass.png", "terrain5_alpha_grass.png"),
        TerrainLayer(2, "wheat.png", "terrain5_alpha_wheat.png"),
        TerrainLayer(3, "burned_ground.png", "terrain5_alpha_burned_ground.png"),
        TerrainLayer(4, "road.png", "terrain5_alpha_road.png"),
    ]
    on_disk = ["asphalt", "burned_ground", "grass", "road", "sand", "wheat"]
    assert unused_alpha_files(layers, on_disk) == ["asphalt", "sand"]


def test_从svg读出声明并按index排序(tmp_path):
    """故意把声明打乱顺序写，读出来必须按 index 升序。"""
    from rwrmap.core.objects_svg import ObjectsSvg

    path = tmp_path / "objects.svg"
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg"'
        ' xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"'
        ' width="2048" height="2048" id="s">'
        '<g inkscape:groupmode="layer" inkscape:label="materials" id="m">'
        '<rect id="a" x="3000" y="10" width="4" height="4">'
        '<desc>index = 2; texture = wheat.png; alpha = terrain5_alpha_wheat.png;</desc>'
        "</rect>"
        '<rect id="b" x="3000" y="20" width="4" height="4">'
        "<desc>index = 0; texture = dirt.png;</desc></rect>"
        '<rect id="c" x="3000" y="30" width="4" height="4">'
        '<desc>index = 1; texture = grass.png; alpha = terrain5_alpha_grass.png;</desc>'
        "</rect>"
        # materials 层里混着的别的定义，不能被当成地形层
        '<rect id="d" x="3000" y="40" width="4" height="4">'
        "<desc>name = BuildingWhite1; roof_scale = 4.0 4.0;</desc></rect>"
        "</g></svg>\n",
        encoding="utf-8",
    )
    layers = terrain_layers(ObjectsSvg.load(path))
    assert [layer.material for layer in layers] == ["dirt", "grass", "wheat"]
    assert [layer.index for layer in layers] == [0, 1, 2]
