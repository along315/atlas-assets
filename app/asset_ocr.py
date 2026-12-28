"""独立 RapidOCR 进程，只读预置权重和标准输入，不读取业务凭据。"""

import contextlib
import hashlib
import json
import os
import sys
from importlib.metadata import version
from pathlib import Path


def checked_models() -> dict[str, str]:
    """核对预置三组 ONNX 文件。无入参，返回 RapidOCR 参数映射，配置缺失、文件或摘要错误抛 KeyError、OSError 或 ValueError。"""
    root = Path(os.environ["ASSET_RAPIDOCR_MODELS"]).resolve(strict=True)
    expected = json.loads(os.environ["ASSET_RAPIDOCR_SHA256"])
    params = {}
    for stage in ("Det", "Cls", "Rec"):
        name = stage.lower()
        path = (root / f"{name}.onnx").resolve(strict=True)
        if path.parent != root or not path.is_file():
            raise ValueError("模型文件不在配置目录内")
        # 从受信部署配置读取期望摘要，不能由模型目录内的未受信文件自行声明。
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected[name]:
                raise ValueError("模型摘要不匹配")
        params[stage + ".model_path"] = str(path)
    return params


def bundled_lines(data: bytes) -> list[str]:
    """以 data（bytes 净化图片）运行带权重发行包，返回可信行 list[str]，版本或摘要错误抛 RuntimeError，读盘问题抛 OSError。"""
    if version("rapidocr-onnxruntime") != "1.4.4":
        raise RuntimeError("OCR 发行包版本不符")
    import rapidocr_onnxruntime as engine

    directory = Path(engine.__file__).resolve().parent / "models"
    expected = {
        "ch_ppocr_mobile_v2.0_cls_infer.onnx": "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
        "ch_PP-OCRv4_rec_infer.onnx": "48fc40f24f6d2a207a2b1091d3437eb3cc3eb6b676dc3ef9c37384005483683b",
        "ch_PP-OCRv4_det_infer.onnx": "d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9",
    }
    # 权重随固定版本分发。下载、解析未知包和自动更新均不得出现在请求路径。
    for name, digest in expected.items():
        with (directory / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise RuntimeError("OCR 随包权重摘要不符")
    detected, _ = engine.RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)(data)
    return [line for _, line, score in detected or () if score >= 0.75]


def main() -> None:
    """识别标准输入的图片。无参数、无返回，向标准输出写 JSON 字符串，依赖、权重或推理失败抛对应异常。"""
    if version("onnxruntime") != "1.23.2":
        raise RuntimeError("OCR 依赖版本不符合部署基线")
    selected = os.getenv("ASSET_RAPIDOCR_ENGINE", "custom")
    # 引擎的进度提示与业务协议分流，避免混入返回文本或暴露内部模型路径。
    with contextlib.redirect_stdout(sys.stderr):
        if selected == "bundled":
            lines = bundled_lines(sys.stdin.buffer.read())
        elif selected == "custom" and version("rapidocr") == "3.10.1":
            from rapidocr import RapidOCR

            result = RapidOCR(params=checked_models())(sys.stdin.buffer.read())
            lines = [line for line, score in zip(result.txts or (), result.scores or ()) if score >= 0.75]
        else:
            raise RuntimeError("未安装受支持的 OCR 引擎")
    if "--check" in sys.argv:
        if not lines:
            raise RuntimeError("合成图未识别到可信文本")
        print(json.dumps({"ready": True, "lines": len(lines)}))
    else:
        print(json.dumps("。".join(lines), ensure_ascii=True))


if __name__ == "__main__":
    main()
