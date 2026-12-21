//
// Python 侧通过 context property `bridge` 提供地形几何、地表贴图与各类别的实例化表。
//
// 踩过的坑，别再犯：
//  * OrthographicCamera 的 magnification 是**放大倍率**，不是"视野米数"，而且
//    **必须 > 0**——构建瞬间 view.width 还是 0，直接除会算出 0，Qt 每帧刷
//    "magnification must be greater than zero"，正交视图就废了。
//  * 相机控制自己写：QtQuick3D.Helpers 的 OrbitCameraController 滚轮是**推拉相机**，
//    对正交相机毫无作用（正交要改倍率），所以正交下滚轮会"没反应"。
//  * 交给 QML 的 QObject 默认是 JavaScriptOwnership，会被 GC 回收；Python 侧已用
//    QQmlEngine.setObjectOwnership 钉成 CppOwnership（见 view3d._keep_alive）。
import QtQuick
import QtQuick3D

Item {
    id: root

    property real worldSize: bridge ? bridge.worldSize : 1024
    // 正交视野要装下的世界米数
    property real viewSpan: worldSize * 1.08
    property real orbitPitch: -90
    property real orbitYaw: 0
    property real orbitDistance: worldSize * 1.5
    // 轨道中心，中键拖动时平移
    property vector3d pivotCenter: Qt.vector3d(worldSize / 2, 0, worldSize / 2)
    // 游戏视角要锁死俯仰——RWR 本体就是固定俯角的摄像机，能转朝向但不能抬头低头。
    // 不锁的话「游戏视角」和「自由视角」操控完全一样，这个预设就没意义了。
    property bool pitchLocked: false
    property alias fps: fpsText.text

    View3D {
        id: view
        anchors.fill: parent
        camera: bridge && bridge.orthographic ? orthoCamera : perspCamera

        environment: SceneEnvironment {
            clearColor: "#8fb3d9"
            backgroundMode: SceneEnvironment.Color
            antialiasingMode: SceneEnvironment.MSAA
            antialiasingQuality: SceneEnvironment.Medium
        }

        Node {
            id: pivot
            position: root.pivotCenter
            eulerRotation: Qt.vector3d(root.orbitPitch, root.orbitYaw, 0)

            PerspectiveCamera {
                id: perspCamera
                position: Qt.vector3d(0, 0, root.orbitDistance)
                fieldOfView: 45
                clipNear: 1
                clipFar: root.worldSize * 8
            }
            OrthographicCamera {
                id: orthoCamera
                position: Qt.vector3d(0, 0, root.orbitDistance)
                clipNear: 1
                clipFar: root.worldSize * 8
                // 倍率 = 视口像素 ÷ 要装下的米数，并强制为正
                horizontalMagnification: Math.max(
                    view.width > 0 ? view.width / Math.max(root.viewSpan, 1) : 1, 0.001)
                verticalMagnification: Math.max(
                    view.height > 0 ? view.height / Math.max(root.viewSpan, 1) : 1, 0.001)
            }
        }

        DirectionalLight { eulerRotation: Qt.vector3d(-45, -45, 0); brightness: 1.0 }
        DirectionalLight { eulerRotation: Qt.vector3d(-15, 135, 0); brightness: 0.35 }

        Model {
            geometry: bridge ? bridge.terrainGeometry : null
            visible: bridge ? bridge.terrainVisible : true
            materials: PrincipledMaterial {
                baseColorMap: Texture { textureData: bridge ? bridge.terrainTexture : null }
                roughness: 0.95
                metalness: 0.0
            }
        }

        Repeater3D {
            model: bridge ? bridge.drawList : null
            Model {
                required property var batch
                visible: batch.shown
                geometry: batch.shape
                instancing: batch.instances
                materials: PrincipledMaterial {
                    baseColor: batch.texture ? "#ffffff" : "#c4beb2"
                    baseColorMap: batch.texture ? surface : null
                    lighting: batch.foliage ? PrincipledMaterial.NoLighting : PrincipledMaterial.FragmentLighting
                    alphaMode: batch.opaque ? PrincipledMaterial.Opaque : PrincipledMaterial.Mask
                    alphaCutoff: 0.45
                    cullMode: Material.NoCulling
                    roughness: 0.9
                    Texture {
                        id: surface
                        textureData: batch.texture || null
                    }
                }
            }
        }

        Repeater3D {
            model: bridge ? bridge.categories : []
            Model {
                required property var modelData
                source: "#Cube"
                instancing: modelData.instances
                visible: modelData.visible
                materials: PrincipledMaterial {
                    baseColor: "#ffffff"
                    opacity: modelData.opacity
                    alphaMode: modelData.blended
                        ? PrincipledMaterial.Blend
                        : PrincipledMaterial.Opaque
                    roughness: 0.85
                    metalness: 0.0
                }
            }
        }
    }

    // 地形笔迹保留世界坐标，平移或缩放后重新投影。
    property var terrainLine: []
    function appendTerrainPoint(x, y, z) {
        terrainLine.push(Qt.vector3d(x, y, z))
        pathOverlay.requestPaint()
    }
    onTerrainLineChanged: pathOverlay.requestPaint()
    Canvas {
        id: pathOverlay
        anchors.fill: parent
        property var cameraState: [root.orbitYaw, root.orbitPitch, root.pivotCenter,
                                   root.viewSpan, root.orbitDistance, width, height]
        onCameraStateChanged: if (root.terrainLine.length) requestPaint()
        onPaint: {
            const ctx = getContext("2d")
            ctx.clearRect(0, 0, width, height)
            ctx.strokeStyle = "#ff9f28"
            ctx.fillStyle = "#ff9f28"
            ctx.lineWidth = 3
            ctx.beginPath()
            for (let i = 0; i < root.terrainLine.length; ++i) {
                const p = view.mapFrom3DScene(root.terrainLine[i])
                if (i === 0) ctx.moveTo(p.x, p.y)
                else ctx.lineTo(p.x, p.y)
                ctx.fillRect(p.x-3, p.y-3, 6, 6)
            }
            ctx.stroke()
        }
    }

    // ---- 自己实现的相机控制 ----
    MouseArea {
        id: mouseArea
        anchors.fill: parent
        acceptedButtons: Qt.LeftButton | Qt.MiddleButton | Qt.RightButton
        property point last
        property point pressPos
        property point bandEnd
        property bool dragged: false
        // 按下的瞬间就要定下来，中途改主意会让物件和相机一起动。窗口那边判断：
        // 按在可选物件上 = 拖物件；顶视正交下按在空白处 = 框选；其余一律相机。
        property int dragMode: 0

        onPressed: (mouse) => {
            last = Qt.point(mouse.x, mouse.y)
            pressPos = Qt.point(mouse.x, mouse.y)
            bandEnd = Qt.point(mouse.x, mouse.y)
            dragged = false
            dragMode = (mouse.button === Qt.LeftButton && bridge)
                ? bridge.beginDrag(mouse.x, mouse.y, mouse.modifiers) : 0
        }
        onCanceled: {
            if (dragMode === 3 && bridge) bridge.strokeCanceled()
            dragMode = 0
        }
        onReleased: (mouse) => {
            if (dragMode === 0) {
                // 左键「点击」（几乎没移动）= 拾取选中；拖拽则交给相机、不选中
                if (mouse.button === Qt.LeftButton && !dragged && bridge)
                    bridge.requestPick(mouse.x, mouse.y, mouse.modifiers)
                return
            }
            var action = root.releaseAction(dragMode, dragged)
            bridge.endDrag(dragged)
            if (action === "endAndPick")
                bridge.requestPick(mouse.x, mouse.y, mouse.modifiers)
            dragMode = 0
        }
        onPositionChanged: (mouse) => {
            var dx = mouse.x - last.x
            var dy = mouse.y - last.y
            last = Qt.point(mouse.x, mouse.y)
            if (Math.abs(mouse.x - pressPos.x) > 4 || Math.abs(mouse.y - pressPos.y) > 4)
                dragged = true
            if (dragMode !== 0) {
                bandEnd = Qt.point(mouse.x, mouse.y)
                bridge.updateDrag(mouse.x, mouse.y)
                return  // 拖物件/框选时相机不动
            }
            if (mouse.buttons & Qt.LeftButton) {
                // 左右改偏航；上下改俯仰，但游戏视角下俯仰锁死
                root.orbitYaw -= dx * 0.3
                if (!root.pitchLocked)
                    root.orbitPitch = Math.max(-89.9, Math.min(-5, root.orbitPitch - dy * 0.3))
            } else {
                // 平移：按当前偏航把屏幕位移转到世界方向
                var scale = (bridge && bridge.orthographic)
                    ? root.viewSpan / Math.max(view.width, 1)
                    : root.orbitDistance / Math.max(view.width, 1) * 1.2
                var rad = root.orbitYaw * Math.PI / 180
                var ex = Math.cos(rad), ez = -Math.sin(rad)
                root.pivotCenter = Qt.vector3d(
                    root.pivotCenter.x - (dx * ex - dy * ez) * scale,
                    root.pivotCenter.y,
                    root.pivotCenter.z - (dx * ez + dy * ex) * scale)
            }
        }
        onWheel: (wheel) => {
            var factor = wheel.angleDelta.y > 0 ? 1 / 1.15 : 1.15
            if (bridge && bridge.orthographic) {
                // 正交相机推拉没用，缩放 = 改视野米数
                root.viewSpan = Math.max(20, Math.min(root.worldSize * 4, root.viewSpan * factor))
            } else {
                root.orbitDistance = Math.max(
                    20, Math.min(root.worldSize * 6, root.orbitDistance * factor))
            }
        }
    }

    // 框选矩形（顶视正交下的多选，与 2D 的橡皮筋一致）
    Rectangle {
        visible: mouseArea.dragMode === 2 && mouseArea.dragged
        x: Math.min(mouseArea.pressPos.x, mouseArea.bandEnd.x)
        y: Math.min(mouseArea.pressPos.y, mouseArea.bandEnd.y)
        width: Math.abs(mouseArea.bandEnd.x - mouseArea.pressPos.x)
        height: Math.abs(mouseArea.bandEnd.y - mouseArea.pressPos.y)
        color: "#3050c8ff"
        border.color: "#a0e0ff"
        border.width: 1
    }

    // 帧率显示，方便报问题时给数字
    Rectangle {
        anchors { top: parent.top; right: parent.right; margins: 8 }
        width: fpsText.implicitWidth + 16
        height: fpsText.implicitHeight + 8
        color: "#80000000"
        radius: 4
        Text {
            id: fpsText
            anchors.centerIn: parent
            color: "white"
            font.pixelSize: 12
            text: "-- fps"
        }
    }
    // 帧计数用 FrameAnimation：它每渲染一帧触发一次，不像
    // window.afterRendering 那样要等 window 就绪（Component.onCompleted 时
    // view.window 还是 null，信号连接建不起来，fps 就永远是 0）
    FrameAnimation {
        id: frameCounter
        running: true
        property int frames: 0
        onTriggered: frames += 1
    }
    Timer {
        interval: 500
        running: true
        repeat: true
        property real last: 0
        onTriggered: {
            var now = Date.now()
            if (last > 0 && now > last)
                fpsText.text = Math.round(frameCounter.frames * 1000 / (now - last)) + " fps"
            frameCounter.frames = 0
            last = now
        }
    }

    function orthoMagnification() {
        return Qt.point(orthoCamera.horizontalMagnification,
                        orthoCamera.verticalMagnification)
    }

    // 松手时该干什么。**单独提成函数是为了能被测试直接调**——QML 里的分支
    //   "end"        只收尾，不再做选择判定（拖物件：按下时已经选过了，
    //                 再补一次拾取会把刚加选的物件异或掉）
    //   "endAndPick" 收尾后按点击语义再判一次（框选：按下时什么都没选）
    function releaseAction(dragMode, dragged) {
        return (!dragged && dragMode === 2) ? "endAndPick" : "end"
    }

    // 不是我们在 core/camera3d.py、core/pick3d.py 里重写的那套数学）。
    // 返回 vector3d：x/y 是 View3D 内的像素，z 是深度。
    function projectToViewport(x, y, z) {
        return view.mapFrom3DScene(Qt.vector3d(x, y, z))
    }

    function applyPreset(pitch, yaw, distance, span, lockPitch) {
        root.orbitPitch = pitch
        root.orbitYaw = yaw
        root.orbitDistance = distance
        root.viewSpan = span
        root.pitchLocked = lockPitch === true
        root.pivotCenter = Qt.vector3d(root.worldSize / 2, 0, root.worldSize / 2)
    }
}
