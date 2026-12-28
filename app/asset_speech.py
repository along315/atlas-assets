"""在无业务凭据的独立解释器中使用 Vosk 处理单声道原始采样。"""

import json
import sys
from importlib.metadata import version
from pathlib import Path


def main() -> None:
    """从标准输入读取 16 kHz 有符号小端采样。无函数参数、无返回，命令行提供权重目录，异常权重或协议抛 ValueError 或运行时异常。"""
    if version("vosk") != "0.3.45" or len(sys.argv) != 2:
        raise ValueError("语音引擎版本或模型配置错误")
    import vosk

    vosk.SetLogLevel(-1)
    path = Path(sys.argv[1]).resolve(strict=True)
    recognizer = vosk.KaldiRecognizer(vosk.Model(model_path=str(path)), 16000)
    recognizer.SetWords(True)
    segments = []
    while True:
        chunk = sys.stdin.buffer.read(8000)
        if chunk and not recognizer.AcceptWaveform(chunk):
            continue
        # 末段未必以停顿结束，必须排空尾部状态，避免漏掉视频最后一句。
        payload = json.loads(recognizer.Result() if chunk else recognizer.FinalResult())
        words = payload.get("result", [])
        if words:
            segments.append({"start": words[0]["start"], "end": words[-1]["end"], "text": payload["text"]})
        if not chunk:
            break
    print(json.dumps(segments, ensure_ascii=True, allow_nan=False))


if __name__ == "__main__":
    main()
