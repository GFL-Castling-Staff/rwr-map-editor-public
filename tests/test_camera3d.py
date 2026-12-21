import math

import pytest

from rwrmap.core.camera3d import (
    TopOrthoProjection,
    alignment_error,
    preview_projection,
    top_ortho_projection,
)

WORLD = (1024.0, 1024.0)


@pytest.mark.parametrize("proj", [
    top_ortho_projection(WORLD, (800, 600)),
    top_ortho_projection(WORLD, (1280, 720)),
    TopOrthoProjection(viewport=(900, 900), span=1100, center=(512, 512), yaw_deg=30),
    TopOrthoProjection(viewport=(1000, 700), span=2000, center=(1024, 1024), yaw_deg=-45),
])
@pytest.mark.parametrize("wx,wy", [(0, 0), (512, 300), (1024, 1024), (200, 900), (777, 111)])
def test_to_world是to_pixel的精确逆(proj, wx, wy):

    px, py = proj.to_pixel(wx, wy)
    rx, ry = proj.to_world(px, py)
    assert rx == pytest.approx(wx, abs=1e-9)
    assert ry == pytest.approx(wy, abs=1e-9)


def test_视口中心反投影到世界中心():
    p = top_ortho_projection(WORLD, (800, 600))
    assert p.to_world(400, 300) == pytest.approx(p.center)


def test_世界中心落在画布中心():
    p = top_ortho_projection(WORLD, (800, 600))
    x, y = p.to_pixel(512, 512)
    assert (x, y) == pytest.approx((400, 300))


def test_东在右南在下():

    p = top_ortho_projection(WORLD, (800, 800))
    cx, cy = p.to_pixel(512, 512)
    east_x, _ = p.to_pixel(612, 512)
    _, south_y = p.to_pixel(512, 612)
    assert east_x > cx
    assert south_y > cy


def test_倍率是视口像素除以视野米数():
    """QML 里那两行 magnification 的定义，写反成"米数除像素"会让图小到看不见。"""
    p = top_ortho_projection(WORLD, (1920, 1080), span_factor=1.0)
    assert p.magnification == pytest.approx((1920 / 1024, 1080 / 1024))


def test_顶视正交与2D预览逐点一致():

    three_d = top_ortho_projection(WORLD, (1024, 1024))
    two_d = preview_projection(WORLD, 1024)
    assert alignment_error(three_d, two_d, WORLD) < 1e-6


def test_不同视口下依然一致():
    """3D 视口通常不是正方形，2D 出图是正方形，比的是相对结构。"""
    three_d = top_ortho_projection(WORLD, (1600, 900))
    two_d = preview_projection(WORLD, 512)
    assert alignment_error(three_d, two_d, WORLD) < 1e-6


def test_非正方地图也一致():
    world = (1536.0, 1536.0)
    assert alignment_error(
        top_ortho_projection(world, (1024, 1024)),
        preview_projection(world, 1024),
        world,
    ) < 1e-6


def test_镜像会被指标抓出来():

    good = top_ortho_projection(WORLD, (1024, 1024))
    mirrored = type(good)(
        viewport=good.viewport, span=good.span, center=good.center, yaw_deg=180.0
    )
    two_d = preview_projection(WORLD, 1024)
    assert alignment_error(mirrored, two_d, WORLD) > 100  # 米量级的偏差


def test_旋转90度会被抓出来():
    good = top_ortho_projection(WORLD, (1024, 1024))
    rotated = type(good)(
        viewport=good.viewport, span=good.span, center=good.center, yaw_deg=90.0
    )
    assert alignment_error(rotated, preview_projection(WORLD, 1024), WORLD) > 100


def test_偏航旋转是绕画布中心的刚体变换():
    """转任意角度时，各点到中心的距离不变——这样才谈得上"只是转了个向"。"""
    p = top_ortho_projection(WORLD, (1024, 1024), yaw_deg=37.0)
    for world_x, world_y in [(0, 0), (1024, 0), (512, 900)]:
        x, y = p.to_pixel(world_x, world_y)
        got = math.hypot(x - 512, y - 512)
        want = math.hypot(world_x - 512, world_y - 512) * p.magnification[0]
        assert got == pytest.approx(want, rel=1e-9)


def test_QML里的倍率与数学一致(tmp_path):
    """把 QML **实际生效**的 magnification 读回来对账。

    QML 引擎在 offscreen 下照样建对象树、照样跑属性绑定，只是不出画面，
    所以这一条不需要显卡。
    """
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QUrl
    from PySide6.QtQuick import QQuickView
    from PySide6.QtWidgets import QApplication

    from rwrmap.ui.view3d import CAMERA_PRESETS, QML_FILE

    QApplication.instance() or QApplication([])
    view = QQuickView()
    # QQuickView 默认是 SizeViewToRootObject——根 Item 尺寸保持 0，
    # anchors.fill 撑不开，View3D.width 就一直是 0
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    view.rootContext().setContextProperty("bridge", None)
    view.setSource(QUrl.fromLocalFile(str(QML_FILE)))
    root = view.rootObject()
    if root is None:  # 没有 QtQuick3D 插件时跳过，别把缺环境当失败
        pytest.skip(f"QML 未能加载：{[e.toString() for e in view.errors()]}")

    top = CAMERA_PRESETS[0]
    assert top.pitch == -90.0 and top.yaw == 0.0 and top.orthographic

    width, height = 800, 600
    view.resize(width, height)
    # 必须 show + 走一轮事件循环，否则 View3D 的 anchors 还没生效、width 仍是 0，
    # QML 里的三目会退回兜底值 1，读到的倍率就不是真实值
    view.show()
    QApplication.processEvents()
    world = root.property("worldSize")
    root.applyPreset(top.pitch, top.yaw, world * top.distance_factor,
                     world * top.span_factor, top.lock_pitch)

    got = root.orthoMagnification()
    want = top_ortho_projection(
        (world, world), (width, height), span_factor=top.span_factor
    ).magnification
    assert (got.x(), got.y()) == pytest.approx(want, rel=1e-3)
