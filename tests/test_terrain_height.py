import pytest

from rwrmap.core.terrain_mesh import interpolate_gray

# 2×2：左上 0、右上 0、左下 0、右下 4（行优先：第 0 行是"上"/北）
CELL = bytes([0, 0, 0, 4])


@pytest.mark.parametrize(
    ("col", "row", "expected"),
    [
        (0.25, 0.25, 0.0),   # 左上三角形：平面全是 0（双线性会给 0.25）
        (0.5, 0.5, 0.0),     # 正好在对角线上（双线性会给 1）
        (0.75, 0.75, 2.0),   # 右下三角形（双线性会给 2.25）
    ],
)
def test_RWR_OGRE报告里的算例(col, row, expected):
    assert interpolate_gray(CELL, 2, 2, col, row) == pytest.approx(expected)


def test_整点就是像素值():
    grid = bytes(range(9))  # 3×3
    for row in range(3):
        for col in range(3):
            assert interpolate_gray(grid, 3, 3, col, row) == row * 3 + col


def test_越界夹到图内_最右最下边缘退回一格():
    grid = bytes([10, 20, 30, 40])
    assert interpolate_gray(grid, 2, 2, -5, -5) == 10
    assert interpolate_gray(grid, 2, 2, 9, 9) == 40
    assert interpolate_gray(grid, 2, 2, 1.0, 0.0) == 20


def test_两个采样入口结果一致(tmp_path):
    """原先 make_height_sampler 向下取整、height_at 四舍五入，同一点能差一格。"""
    from PIL import Image

    from rwrmap.core.map_dir import MapDirectory
    from rwrmap.core.terrain_mesh import make_height_sampler
    from rwrmap.core.terrain_render import height_at

    d = tmp_path / "packages" / "p" / "maps" / "m"
    d.mkdir(parents=True)
    img = Image.new("L", (5, 5))
    img.putdata([(x * 37 + y * 11) % 256 for y in range(5) for x in range(5)])
    img.save(d / "terrain5_heightmap.png")
    (d / "terrain.cfg").write_text(
        "Heightmap.image=terrain5_heightmap.png\nMaxHeight=25\nPageWorldX=1024\nPageWorldZ=1024\n"
    )
    (d / "objects.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    m = MapDirectory.load(d)
    sample = make_height_sampler(m)
    for x, y in ((100.3, 700.9), (511.7, 512.2), (1023.0, 0.0)):
        assert sample(x, y) == pytest.approx(height_at(m, x, y))
