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


def main() -> None:
    """识别标准输入的图片。无参数、无返回，向标准输出写 JSON 字符串，依赖、权重或推理失败抛对应异常。"""
    if version("rapidocr") != "3.10.1" or version("onnxruntime") != "1.23.2":
        raise RuntimeError("OCR 依赖版本不符合部署基线")
    params = checked_models()
    # 引擎的进度提示与业务协议分流，避免混入返回文本或暴露内部模型路径。
    with contextlib.redirect_stdout(sys.stderr):
        from rapidocr import RapidOCR

        result = RapidOCR(params=params)(sys.stdin.buffer.read())
        lines = [line for line, score in zip(result.txts or (), result.scores or ()) if score >= 0.75]
    if "--check" in sys.argv:
        if not lines:
            raise RuntimeError("合成图未识别到可信文本")
        print(json.dumps({"ready": True, "lines": len(lines)}))
    else:
        print(json.dumps("。".join(lines), ensure_ascii=True))


if __name__ == "__main__":
    main()
