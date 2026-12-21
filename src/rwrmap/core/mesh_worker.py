"""隔离的 OGRE 转换进程。只读本机资源，缓存格式为 JSON，禁止在 UI 进程加载 OGRE。"""

import json
import math
import os
from pathlib import Path
import struct
import sys


def copy_buffer(buffer):
    length = buffer.getSizeInBytes()
    if not 0 < length <= 64 * 1024 * 1024:
        raise ValueError("网格缓冲长度不受支持")
    raw = bytearray(length)
    buffer.readData(0, length, raw)
    return raw


def convert(ogre, root, manager, path, key):
    mesh = manager.createManual(key, "General")
    try:
        stream = root.openFileStream(str(path))
        ogre.MeshSerializer().importMesh(stream, mesh.__deref__())
        parts = []
        for i in range(mesh.getNumSubMeshes()):
            sub = mesh.getSubMesh(i)
            if sub.operationType != ogre.RenderOperation.OT_TRIANGLE_LIST:
                raise ValueError("只支持三角形列表")
            vd = mesh.sharedVertexData if sub.useSharedVertices else sub.vertexData
            idx = sub.indexData
            if not (0 < vd.vertexCount <= 500000 and 0 < idx.indexCount <= 1500000):
                raise ValueError("顶点或索引数量异常")
            ib = idx.indexBuffer
            size = ib.getIndexSize()
            indices = struct.unpack_from(f"<{idx.indexCount}" + {2: "H", 4: "I"}[size],
                                         copy_buffer(ib), idx.indexStart * size)
            if max(indices) >= vd.vertexCount or len(indices) % 3:
                raise ValueError("三角形索引越界")
            streams = {}
            columns = []
            for semantic, count, default in (
                (ogre.VES_POSITION, 3, None), (ogre.VES_NORMAL, 3, (0., 1., 0.)),
                (ogre.VES_TEXTURE_COORDINATES, 2, (0., 0.)),
            ):
                el = vd.vertexDeclaration.findElementBySemantic(semantic, 0)
                if not el:
                    if default is None:
                        raise ValueError("缺少位置")
                    columns.append([default] * vd.vertexCount)
                    continue
                if el.getType() not in (ogre.VET_FLOAT2, ogre.VET_FLOAT3, ogre.VET_FLOAT4) or el.getSize() < count * 4:
                    raise ValueError("顶点属性格式不支持")
                channel = el.getSource()
                if channel not in streams:
                    vb = vd.vertexBufferBinding.getBuffer(channel)
                    streams[channel] = (copy_buffer(vb), vb.getVertexSize())
                raw, stride = streams[channel]
                fmt = struct.Struct(f"<{count}f")
                columns.append([fmt.unpack_from(raw, el.getOffset() + stride * (vd.vertexStart + j))
                                for j in range(vd.vertexCount)])
            vertices = [pos + norm + uv for pos, norm, uv in zip(*columns)]
            if not all(math.isfinite(x) and abs(x) < 1e6 for v in vertices for x in v):
                raise ValueError("无效顶点")
            parts.append((vertices, indices))
        if not parts:
            raise ValueError("空网格")
        return parts
    finally:
        manager.remove(key, "General")


def main():
    if os.name == "nt":
        import ctypes
        # 仅本工作进程，不阻塞桌面等待系统错误框。
        ctypes.windll.kernel32.SetErrorMode(3)
    import Ogre as ogre

    log = ogre.LogManager()
    log.createLog("rwrmap", True, False, True)
    root = ogre.Root("", "", "")
    buffers = ogre.DefaultHardwareBufferManager()
    manager = ogre.MeshManager.getSingleton()
    for line in sys.stdin.buffer:
        key, name = json.loads(line)
        if not (len(key) == 64 and all(c in "0123456789abcdef" for c in key)):
            raise ValueError("无效缓存键")
        try:
            source = Path(name)
            if source.suffix.lower() != ".mesh" or not source.is_absolute():
                raise ValueError("模型路径无效")
            parts = convert(ogre, root, manager, source, key)
            dest = Path(key + ".json")
            tmp = dest.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(parts, separators=(",", ":"), allow_nan=False), encoding="utf-8")
            tmp.replace(dest)
            print(key, "ok", flush=True)
        except Exception as error:
            print(key, str(error).splitlines()[0][:200], flush=True)
    # Python 退出时 SWIG 单例的析构顺序不受保证；缓存均已关闭并原子替换。
    os._exit(0)


def run():
    try:
        main()
    except BaseException:
        import traceback
        traceback.print_exc()
        sys.stderr.flush()
        os._exit(1)


if __name__ == "__main__":
    run()
